"""115 存储 Provider：独占暂存目录、持久化清单、分享转存、电驴云下载与完整读回核验。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from typing import Any, NoReturn

from . import auth115
from .auth115 import AuthState, is_auth_failure
from .auth115.errors import (
    AUTH_ERRNOS,
    HTTP_UNAUTHORIZED,
    NO_COOKIE,
    AuthExpired,
    RiskRefused,
    http_status,
    is_auth_error,
    rejected,
    rejection,
)
from .auth115.writes import WriteTargetMissing
from ...core.contracts import (
    NeedsManual,
    PipelineContext,
    ShareUnavailable,
    StorageBusy,
    TransferRejected,
    TransferUncertain,
)
from ...core.io import cancelled, run_blocking, wait_cancel
from ...core.media import is_subtitle, is_video, match_subtitles_to_videos, pairs_text, summarize_pairs
from ...core.registry import register
from .cloud import CLOUD_DONE, CLOUD_EXISTS, cloud_drop, cloud_results, cloud_tasks
from .drive import (
    DirectoryMissing,
    P115Drive,
    P115Share,
    browse_dirs,
    list_dir,
    make_dir,
    share_check,
    share_problem,
)
from .selection import (
    ShareStorage,
    _select_video_items,
    describe_ed2k,
    describe_magnet,
    describe_share,
    ed2k_listing,
    file_record,
    file_resolution_rank,
    magnet_listing,
    share_root_facts,
    verified_files,
)

log = logging.getLogger('reelay.storage')

# 115 接受转存后在后台陆续落地文件（实测 23 集的分享 5 秒后一个都没到），期间目录列表可能不全或不稳定：
# 核验不通过时退避重查，最多等这么久，仍不通过交给只读核验与人工。
LANDING_WAIT = 180.0
CLOUD_WAIT = 60.0  # 电驴链接加进云下载后等多久看文件到没到（115 已有这个文件时几秒内就到）
# 同一 ed2k 已在 115 云下载（可能是别处/手动加的）时的退避：指数递增、封顶 30 分钟；累计超过 24h 交人工。
CLOUD_BUSY_BASE_SEC = 120
CLOUD_BUSY_MAX_SEC = 1800
CLOUD_BUSY_WINDOW_SEC = 86400
# 同一分享的只读文件清单在 worker 进程内缓存复用：存量拆包子任务（split_file 缺 size）回退列包时，
# 第一个列、其余命中缓存，不再每个子任务全量递归列同一分享（129 个子任务列 129 遍是风控残余风险）。
# 只缓存分享清单（视频/字幕记录），不缓存目标目录/暂存状态，转存落地核验照常实时读暂存目录。
# TTL 2 小时覆盖一整批子任务队列（任务间隔 10 秒、129 个光启动就 20 多分钟）；分享内容变化时，
# 已选文件在缓存清单里找不到会失效重列一次（见 prepare），分享被判不可用时也会失效（见 _verify_sync）。
SHARE_LISTING_CACHE_TTL = 2 * 3600.0
SHARE_LISTING_CACHE_MAX = 8  # 最多缓存几个分享的清单，超出淘汰最旧的（清单本身只有文件记录，内存可控）


class _ShareListing(tuple):
    """(videos, subtitles) 二元组，附带 cache_hit 标记供 prepare 判断是否要失效重列。"""

    cache_hit: bool

    def __new__(cls, videos: list[dict], subtitles: list[dict], cache_hit: bool = False):
        self = super().__new__(cls, (videos, subtitles))
        self.cache_hit = cache_hit
        return self


def _response_text(response: Any, limit: int = 300) -> str:
    """115 接口回应的原文（JSON，过长时截断），写进任务轨迹。"""
    text = json.dumps(response, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + '…'


def _auth_refusal(exc: BaseException) -> TransferRejected | None:
    """cookie 登录失效或没有配置导致的失败：115 不会替没有登录的请求转存或添加云下载，确定什么都没有发生。

    返回给任务的 TransferRejected（可以重发），消息带 is_auth_failure 认得的字样：Worker 据此暂停存储，
    重新登录后从发送前重来，不消耗重试次数。只认结构化的信号（AuthExpired、HTTP 401、115 回应里的登录失效），
    不在异常文字里猜——转存发出后误判会让任务重发。其余失败返回 None。
    """
    if isinstance(exc, AuthExpired) or NO_COOKIE in str(exc):
        return TransferRejected(str(exc))
    refused = rejection(exc)
    if refused is not None and is_auth_error(refused, AUTH_ERRNOS):
        return TransferRejected(str(AuthExpired(rejected(refused) or '')))
    if http_status(exc) == HTTP_UNAUTHORIZED:
        return TransferRejected(str(AuthExpired(f'HTTP {HTTP_UNAUTHORIZED}')))
    return None


# 115 明确拒绝了这次转存、却没来得及读回暂存目录确认为空时，清单里记下的拒绝（见 _verify_sync）。
# 只在 receiving 期间存在：读回有了结论（为空回到发送前，或已有文件落地）就清掉，回到发送前落库的清单里
# 一定没有它，下一次发送前落库的 receiving 快照也就不会带着上一次的拒绝。
_REFUSAL_KEYS = ('refused', 'refused_busy')


def _remember_refusal(manifest: dict, reason: str, *, busy: bool = False) -> None:
    manifest['refused'] = reason
    if busy:
        manifest['refused_busy'] = True  # 风控不算失败：确认没有转存后直接重发，不消耗重试次数
    else:
        manifest.pop('refused_busy', None)


def _forget_refusal(manifest: dict) -> None:
    for key in _REFUSAL_KEYS:
        manifest.pop(key, None)


# 蓝光原盘辅助目录（不含正片视频，扫描大包时直接跳过，避免消耗 115 列表配额）
_BDMV_SKIP_DIRS = frozenset({'certificate', 'playlist', 'clipinf', 'auxdata', 'backup', 'jar', 'meta'})


def _collect_bdmv_main(
    iterdir_fn,
    bdmv_cid: Any,
    *,
    hint_name: str,
    out_videos: list[dict],
) -> None:
    """蓝光原盘 BDMV 目录折叠：仅读取 STREAM 下体积最大的主正片 .m2ts，并附带父目录片名提示，避免几十个碎片文件淹没识别。"""
    try:
        children = list(iterdir_fn(bdmv_cid))
    except Exception:  # noqa: BLE001 - 单支 BDMV 读取异常不中断整包扫描
        return
    stream_dir = next(
        (c for c in children if (c.get('is_directory') or c.get('is_dir')) and str(c.get('name') or '').strip().lower() == 'stream'),
        None,
    )
    if not stream_dir:
        return
    try:
        stream_entries = list(iterdir_fn(stream_dir['id']))
    except Exception:  # noqa: BLE001
        return
    candidates = [
        item for item in stream_entries
        if not (item.get('is_directory') or item.get('is_dir')) and is_video(str(item.get('name') or ''))
    ]
    if not candidates:
        return
    main = max(candidates, key=lambda x: int(x.get('size') or 0))
    rec = file_record(main)
    if hint_name:
        rec['hint_name'] = hint_name
    out_videos.append(rec)


def _await_landing(verify, wait: float):
    """反复核验直到通过：115 后台落地期间核验不通过（TransferUncertain）时退避重查，最多等 wait 秒；
    任务被取消时立即停止。起步 5 秒、每次翻倍、封顶 30 秒：大包落地本就慢，密查只会放大请求量。"""
    deadline = time.monotonic() + wait
    delay = 5.0
    while True:
        try:
            return verify()
        except TransferUncertain:
            if cancelled() or time.monotonic() + delay > deadline or wait_cancel(delay):
                raise
            delay = min(delay * 2, 30.0)


def _split_identity(storage_ns: dict) -> dict[str, str] | None:
    """拆包子任务（或用户已单选文件）的身份：storage.split_file / split_file_id / selection_hints.movie_file。

    有身份的任务已经选定单个文件：失败时不能把整包候选写回任务（详情页会退化成父包拆分 UI），
    字幕也只能搬与本片匹配的，不能拖全包。返回 {'file_id', 'name'}（可能只有其一），无身份返回 None。"""
    split_file = storage_ns.get('split_file') if isinstance(storage_ns.get('split_file'), dict) else {}
    hints = storage_ns.get('selection_hints') if isinstance(storage_ns.get('selection_hints'), dict) else {}
    file_id = str(split_file.get('id') or storage_ns.get('split_file_id') or '').strip()
    name = str(split_file.get('name') or hints.get('movie_file') or '').strip()
    if not file_id and not name:
        return None
    return {'file_id': file_id, 'name': name}


def _identity_in_listing(identity: dict[str, str], listing: list[dict]) -> bool:
    """已选文件是否在清单里（id 与 name 都给了时须同一条记录同时对上，防分享换文件后误认）。"""
    for item in listing:
        if identity['file_id'] and str(item.get('id') or '') != identity['file_id']:
            continue
        if identity['name'] and str(item.get('name') or '') != identity['name']:
            continue
        return True
    return False


def _split_fastpath_record(storage_ns: dict) -> dict | None:
    """拆包子任务快速通道的文件记录：有它就能跳过全量递归列包、直接按 file_id 转存。

    receive 只需要 id，但落地核验（verified_files）要按 name+size（sha1 可选）对账，
    所以记录必须 id/name/size 齐全（size 为正整数）才走快速通道；缺 size 的存量任务回退列包。
    存量任务只有 split_file_id+movie_file 时，尝试从失败时写回的 manual_candidates 里补 size/sha1。
    选择上下文互相矛盾（用户改选了别的文件、keep_files/wanted 多选）时不走快速通道，交回列包筛选。"""
    hints = storage_ns.get('selection_hints') if isinstance(storage_ns.get('selection_hints'), dict) else {}
    if hints.get('keep_files') or hints.get('wanted_pairs') or hints.get('wanted_episodes'):
        return None
    split_file = storage_ns.get('split_file') if isinstance(storage_ns.get('split_file'), dict) else None
    record: dict[str, Any] = dict(split_file) if split_file else {}
    if not record:
        file_id = str(storage_ns.get('split_file_id') or '').strip()
        name = str(hints.get('movie_file') or '').strip()
        if not file_id or not name:
            return None
        record = {'id': file_id, 'name': name}
        for cand in storage_ns.get('manual_candidates') or []:
            if not isinstance(cand, dict):
                continue
            if str(cand.get('id') or '') == file_id or str(cand.get('name') or '') == name:
                if type(cand.get('size')) is int:
                    record['size'] = cand['size']
                if cand.get('sha1'):
                    record['sha1'] = cand['sha1']
                break
    file_id = str(record.get('id') or '').strip()
    name = str(record.get('name') or '').strip()
    size = record.get('size')
    if not file_id or not name or not is_video(name) or type(size) is not int or size <= 0:
        return None
    if str(storage_ns.get('split_file_id') or '').strip() not in ('', file_id):
        return None
    if str(hints.get('movie_file') or '').strip() not in ('', name):
        return None
    out: dict[str, Any] = {
        'id': file_id,
        'name': name,
        'size': size,
        'sha1': str(record['sha1']) if record.get('sha1') else None,
        'is_dir': False,
    }
    for key in ('hint_name', 'vdi'):
        if record.get(key) is not None:
            out[key] = record[key]
    return out


def _strict_subtitles(files: list[dict], subtitles: list[dict], title: str | None = None) -> list[dict]:
    """拆包子任务/单选文件的字幕：只搬与本片匹配的（同 stem、前后缀 stem，或字幕名含片名）。

    不能用 match_subtitles_to_videos 的单视频兜底——那会把全包字幕都绑到这一部上（实证单部搬 49 个）。"""
    if len(files) != 1 or not subtitles:
        return []
    video = files[0]
    vname = str(video.get('name') or '')
    vstem = vname.rsplit('.', 1)[0].strip().lower() if '.' in vname else vname.strip().lower()
    title_key = str(title or '').strip().lower()
    matched: list[dict] = []
    seen: set[str] = set()
    for sub in subtitles:
        sname = str(sub.get('name') or '')
        if not sname or not is_subtitle(sname):
            continue
        sid = str(sub.get('id') or sname)
        if sid in seen:
            continue
        sstem = sname.rsplit('.', 1)[0].strip().lower() if '.' in sname else sname.strip().lower()
        stem_hit = bool(vstem) and (
            sstem == vstem
            or (sstem.startswith(vstem) and len(sstem) > len(vstem) and sstem[len(vstem)] in '._- ')
            or (len(sstem) >= 4 and vstem.startswith(sstem) and len(vstem) > len(sstem)
                and vstem[len(sstem)] in '._- ')
        )
        if stem_hit or (len(title_key) >= 2 and title_key in sstem):
            seen.add(sid)
            matched.append({**sub, 'video_name': vname, 'video_id': video.get('id')})
    return matched


@register(kind='provider', ptype='storage')
class P115Storage(ShareStorage):
    name = 'p115'
    display_name = '115'
    root_dir_id = '0'
    cooldown_state_key = ('kernel', 'p115_cooldown')
    auth_alert_key = 'p115_auth'
    cooldown_alert_key = 'p115_cooldown'
    relogin_hint = '在管理台「设置 → 115 网盘」重新扫码登录'
    STAGING_ROOT_NAME = '.reelay-tmp'

    def __init__(self, auth=None) -> None:
        # 读写都经过凭证中心：分享枚举/转存只能走 cookie，建目录走混合鉴权。不传时用进程级单例。
        self._auth = auth if auth is not None else auth115.get_store()
        self._fs_lock = threading.Lock()
        self._stage_root_lock = threading.Lock()
        # 分享清单缓存：key 是分享码+提取码的哈希（不留明文），value=(到期 monotonic, videos, subtitles)
        self._share_listing_cache: dict[str, tuple[float, list[dict], list[dict]]] = {}
        self._share_listing_locks: dict[str, threading.Lock] = {}
        self._share_listing_guard = threading.Lock()
        self._fs: tuple[Any, Any] | None = None  # (cookie 客户端, 它的 P115FileSystem)

    @property
    def credentials(self):
        """这个存储使用的 115 凭证中心（管理台的登录、扫码接口也用它）。"""
        return self._auth

    def _filesystem(self, client):
        """client 对应的 SDK 文件系统对象（取属性、路径用）：按客户端缓存，凭证变了（客户端重建）时跟着换。"""
        with self._fs_lock:
            if self._fs is None or self._fs[0] is not client:
                from p115client import P115FileSystem
                self._fs = (client, P115FileSystem(client))
            return self._fs[1]

    def ready(self) -> bool:
        """转存与读取分享需要的 cookie 已配置。"""
        return self._auth.has_cookie

    @staticmethod
    def validate_dir_id(cid: str) -> str:
        text = str(cid)
        if not re.fullmatch(r'[0-9]+', text):
            raise ValueError('115 目录 CID 必须是十进制非负整数')
        return text

    def web_router(self, service):
        """管理台接口 /api/auth115/*（登录状态、扫码、探活）；管理服务启动时挂载。"""
        from .p115_routes import router
        return router(service, self)

    def connection_info(self, health: dict[str, Any]) -> dict[str, Any]:
        return {'configured': self.ready(), 'label': '115 网盘', 'health_key': 'p115_cookie'}

    def cooldown(self) -> tuple[float, str] | None:
        """当前风控冷却状态（结束时间, 原因），供 Worker 暂停转存/整理。"""
        return self._auth.cooldown()

    def sync_cooldown(self, saved: dict | None) -> None:
        """采用库里记下的风控冷却（另一个进程触发的，或重启前没结束的），见 core/cooldown.py。"""
        self._auth.sync_cooldown(saved)

    @staticmethod
    def task_interval(cfg: dict[str, Any]) -> float:
        """相邻两个任务开始转存/整理至少间隔的秒数（系统配置 p115.task_interval_sec，0 不限制）。"""
        return max(0.0, float((cfg.get('p115') or {}).get('task_interval_sec') or 0))

    @staticmethod
    def is_auth_failure(error: str | None) -> bool:
        """cookie 鉴权失效（见 auth115.is_auth_failure）：与 probe_auth 一样只认 cookie。"""
        return is_auth_failure(error)

    async def probe_auth(self) -> dict[str, Any]:
        """探活 115 cookie 与 OAuth，并按需主动续期 OAuth；返回给 Worker 的状态与告警判断。

        暂停与恢复只看 cookie，与 is_auth_failure 覆盖同一组凭证：读分享、转存、列目录都只能走 cookie，
        OAuth 失效时写请求自动改走 cookie，不会让任务以鉴权失效失败，所以 OAuth 只回报状态、不暂停。
        风控冷却期间不发探活请求：没探出结果的一方不回报心跳，也不恢复（resume 只认这一次探出的 ACTIVE），
        否则会拿暂停前的旧状态解除暂停、发出虚假的恢复通知。
        """
        auth = self._auth
        auth.reload_if_changed()
        try:
            await asyncio.to_thread(auth.refresh_oauth_if_due)
        except StorageBusy:
            log.info('115 风控冷却中，OAuth 冷却结束后再续期')
        except Exception as exc:  # noqa: BLE001
            log.warning('115 OAuth 主动续期失败：%s', exc)
        cookie_state, oauth_state = await asyncio.gather(
            asyncio.to_thread(auth.ping_cookie, True),
            asyncio.to_thread(auth.ping_oauth, True),
        )
        pause_reason = None
        if not auth.has_cookie:
            pause_reason = '未配置 115 cookie，转存与整理已暂停；请在管理台「设置 → 115 网盘」扫码登录'
        elif cookie_state == AuthState.EXPIRED:
            pause_reason = (f'115 cookie 已失效（{auth.cookie_error or "需要重新登录"}），转存与整理已暂停；'
                            '请在管理台「设置 → 115 网盘」重新扫码，恢复后自动继续')
        heartbeats = []
        if oauth_state != AuthState.UNKNOWN or not auth.has_oauth:
            heartbeats.append(('p115_oauth', {'status': oauth_state, 'error': auth.oauth_error,
                                              'configured': auth.has_oauth, 'with_interval': True}))
        if cookie_state != AuthState.UNKNOWN or not auth.has_cookie:
            heartbeats.append(('p115_cookie', {'status': cookie_state, 'error': auth.cookie_error,
                                               'with_interval': True}))
        return {'pause_reason': pause_reason, 'resume': cookie_state == AuthState.ACTIVE, 'heartbeats': heartbeats}

    def dir_path(self, cid: str) -> str | None:
        """目录在网盘中的完整路径（如 /测试/剧集），供管理台显示真实去向。每次都向 115 读最新的路径：
        文件系统对象按客户端缓存，用缓存会在目录改名、移动后一直显示旧路径。"""
        return self._filesystem(self._require_client()).get_path(int(cid), refresh=True)

    def library(self) -> P115Drive:
        """整理用的网盘接口；没有 cookie 时抛 RuntimeError（读核验需要 cookie，写操作可走 OAuth）。"""
        client = self._require_client()
        return P115Drive(client, self._auth, self._filesystem(client))

    def inspect_share(self, parsed, *, describe: bool, tmdb_ns: dict | None = None) -> dict[str, Any]:
        """只读查询分享：是否过期、取消或违规；describe 时再列出分享，按文件名得到季、集与大小（见 describe_share）。"""
        if not parsed.share_code and parsed.ed2k:
            return describe_ed2k(parsed, tmdb_ns=tmdb_ns) if tmdb_ns else describe_ed2k(parsed)
        if not parsed.share_code and parsed.magnet:
            return describe_magnet(parsed, tmdb_ns=tmdb_ns) if tmdb_ns else describe_magnet(parsed)
        client = self._require_client()
        problem, entries, complete = share_check(client, parsed.share_code, parsed.receive_code)
        if problem:
            return {'status': 'unavailable', 'note': f'分享无法访问：{problem}'}
        # 消息没写分辨率、片源、大小时，卡片按分享根目录里的视频补（同一次请求取到，不多调 115）
        extra = share_root_facts(entries, complete)
        if not describe:
            return {'status': 'available', **extra}
        share_fs = P115Share(client, parsed.share_code, parsed.receive_code)
        described = describe_share(share_fs, parsed, tmdb_ns=tmdb_ns) if tmdb_ns else describe_share(share_fs, parsed)
        merged = {**described, **extra}
        if described.get('external_subtitles'):
            merged['external_subtitles'] = described['external_subtitles']  # 全清单计数优先于根目录
        return merged

    def preview_share(self, share_code: str, receive_code: str | None = None) -> dict[str, Any]:
        """只读读取 115 分享的根目录与视频清单（最多下探 2 层子目录且带时间预算），供粘贴裸 115 链接时快速识别。"""
        client = self._require_client()
        deadline = time.monotonic() + 6.0
        problem, entries, _ = share_check(client, share_code, receive_code)
        if problem:
            return {'ok': False, 'unavailable': problem, 'root_names': [], 'files': [], 'total_size': 0}

        root_names = [str(e.get('name') or '') for e in entries if e.get('name')][:12]
        videos: list[dict[str, Any]] = []
        for e in entries:
            if not e.get('is_dir') and is_video(str(e.get('name') or '')):
                videos.append({'name': str(e['name']), 'size': e.get('size') if type(e.get('size')) is int else None})

        if not videos and any(e.get('is_dir') for e in entries) and time.monotonic() < deadline:
            try:
                share_fs = P115Share(client, share_code, receive_code)
                top_items = share_fs.iterdir(0)
                root_names = [str(x.get('name') or '') for x in top_items if x.get('name')][:12]
                dir_items = [
                    x for x in top_items
                    if x.get('is_dir') and str(x.get('name') or '').strip().lower() not in _BDMV_SKIP_DIRS
                ][:3]
                for d in dir_items:
                    if time.monotonic() >= deadline or len(videos) >= 24:
                        break
                    for sub in share_fs.iterdir(int(d['id'])):
                        if not sub.get('is_dir') and is_video(str(sub.get('name') or '')):
                            videos.append({
                                'name': str(sub['name']),
                                'size': sub.get('size') if type(sub.get('size')) is int else None,
                            })
                        elif (
                            sub.get('is_dir')
                            and len(videos) < 24
                            and time.monotonic() < deadline
                            and str(sub.get('name') or '').strip().lower() not in _BDMV_SKIP_DIRS
                        ):
                            try:
                                for leaf in share_fs.iterdir(int(sub['id'])):
                                    if not leaf.get('is_dir') and is_video(str(leaf.get('name') or '')):
                                        videos.append({
                                            'name': str(leaf['name']),
                                            'size': leaf.get('size') if type(leaf.get('size')) is int else None,
                                        })
                                    if len(videos) >= 24:
                                        break
                            except Exception:  # noqa: BLE001
                                pass
                        if len(videos) >= 24 or time.monotonic() >= deadline:
                            break
            except Exception as exc:  # noqa: BLE001 - 下探失败仍可用根目录名称做识别
                log.debug('预览 115 分享下探子目录失败（保留根目录名）：%s', exc)

        total_size = sum(int(v['size']) for v in videos if type(v.get('size')) is int and v['size'] > 0)
        return {
            'ok': True,
            'unavailable': None,
            'root_names': root_names,
            'files': videos[:24],
            'total_size': total_size,
        }

    def browse(self, cid: str, offset: int = 0, limit: int = 100, *, include_files: bool = False) -> dict[str, Any]:
        """管理台选目录或浏览网盘：列出 cid 下的子目录（可选附带文件）与面包屑。"""
        return browse_dirs(self._auth, cid, offset, limit, include_files=include_files)

    def trash_files(self, file_ids: list[str]) -> dict[str, Any]:
        """安全删除：把指定 115 文件/目录 ID 移入 115 回收站（绝不做永久删除，绝不删除根目录 0）。"""
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_id in file_ids:
            sid = str(raw_id or '').strip()
            if not sid or sid == '0' or not sid.isascii() or not sid.isdecimal():
                continue
            if sid not in seen:
                seen.add(sid)
                cleaned.append(sid)
        if not cleaned:
            return {'trashed': [], 'missing': []}
        if not self._auth.has_oauth and not self._auth.has_cookie:
            raise RuntimeError('尚未配置 115 凭证，请在「设置 → 115 网盘」扫码登录。')
        trashed: list[str] = []
        missing: list[str] = []
        chunk_size = 50
        for i in range(0, len(cleaned), chunk_size):
            batch = cleaned[i:i + chunk_size]
            try:
                self._auth.delete([int(x) for x in batch])
                trashed.extend(batch)
            except WriteTargetMissing:
                # 批量中有个别已被手动删掉：回退逐个执行，精确区分已删与成功移入回收站
                for fid in batch:
                    try:
                        self._auth.delete([int(fid)])
                        trashed.append(fid)
                    except WriteTargetMissing:
                        missing.append(fid)
        return {'trashed': trashed, 'missing': missing}

    _PROTECTED_PRUNE_NAMES = frozenset({
        '电影', '剧集', '动漫', '动漫剧集', '动漫电影', '其他', '综艺', '纪录片', 'TV', 'Movies', 'Media',
        '国产剧集', '欧美剧集', '日韩剧集', '港台剧集', '南亚剧集', '其他剧集',
        '国产电影', '欧美电影', '日韩电影', '港台电影', '动画电影',
        '国产动漫', '欧美动漫', '日本番剧', '其他动漫', '纪录影片', '综艺节目',
    })
    _SEASON_DIR_RE = re.compile(
        r'^(?:season\s*\d+|specials|s\d{1,2}|第[0-9一二三四五六七八九十百]+季)$',
        re.I,
    )

    def trash_files_and_prune(
        self,
        file_ids: list[str],
        *,
        stop_cids: set[str] | None = None,
        sample_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """将指定 115 视频文件移入回收站，并自底向上清理不再含视频文件的季目录与作品目录（绝不删保存根目录和分类目录）。"""
        stop_set = {'0'} | {str(c).strip() for c in (stop_cids or ()) if str(c).strip()}
        level1_cids: list[int] = []
        level2_cids: list[int] = []
        seen_l1: set[int] = set()
        seen_l2: set[int] = set()

        if self._auth.has_cookie:
            probe_pool = list(dict.fromkeys(
                str(x).strip() for x in (sample_ids or file_ids)
                if str(x).strip().isascii() and str(x).strip().isdecimal() and str(x).strip() != '0'
            ))[:20]
            if probe_pool:
                try:
                    drive = self.library()
                except Exception:  # noqa: BLE001
                    drive = None
                if drive is not None:
                    for fid in probe_pool:
                        try:
                            fattr = drive.get_attr(int(fid))
                            p1 = int(fattr.get('parent_id') or 0)
                            if p1 <= 0 or str(p1) in stop_set:
                                continue
                            p1_attr = drive.get_attr(p1)
                            p1_name = str(p1_attr.get('name') or '').strip()
                            if not p1_name or p1_name in self._PROTECTED_PRUNE_NAMES:
                                continue
                            if p1 not in seen_l1:
                                seen_l1.add(p1)
                                level1_cids.append(p1)
                            # 仅当直接父目录为季目录（如 Season 01）时才继续向上探一级到作品目录，
                            # 防止电影或扁平剧集误探到用户自定义的分类父目录
                            if not self._SEASON_DIR_RE.match(p1_name):
                                continue
                            p2 = int(p1_attr.get('parent_id') or 0)
                            if p2 <= 0 or str(p2) in stop_set:
                                continue
                            p2_attr = drive.get_attr(p2)
                            p2_name = str(p2_attr.get('name') or '').strip()
                            if not p2_name or p2_name in self._PROTECTED_PRUNE_NAMES:
                                continue
                            if p2 not in seen_l2:
                                seen_l2.add(p2)
                                level2_cids.append(p2)
                        except Exception:  # noqa: BLE001
                            continue

        result = self.trash_files(file_ids)
        pruned_dirs: list[str] = []
        if (level1_cids or level2_cids) and self._auth.has_cookie:
            try:
                client = self._require_client()
            except Exception:  # noqa: BLE001
                client = None
            if client is not None:
                for batch_cids in (level1_cids, level2_cids):
                    for cid in batch_cids:
                        if cid <= 0 or str(cid) in stop_set:
                            continue
                        try:
                            # 允许同步清理只剩 .nfo / 海报 / 字幕等非视频杂项的空壳目录；仍含任何视频时保守保留
                            if not self._dir_has_video(client, cid):
                                self._auth.delete([cid])
                                pruned_dirs.append(str(cid))
                        except FileNotFoundError:
                            continue
                        except Exception as exc:  # noqa: BLE001
                            log.warning('清理空作品目录 %s 失败（已忽略）：%s', cid, exc)

        return {**result, 'pruned_dirs': pruned_dirs}

    def rename_item(self, file_id: str, new_name: str) -> dict[str, Any]:
        """重命名指定的 115 文件或目录（不允许修改根目录 0 或包含路径分隔符）。"""
        sid = str(file_id or '').strip()
        if not sid or sid == '0' or not sid.isascii() or not sid.isdecimal():
            raise ValueError('无效的 115 文件或目录 ID')
        clean_name = str(new_name or '').strip()
        if not clean_name or len(clean_name) > 255:
            raise ValueError('新名称不能为空且不能超过 255 个字符')
        if any(ch in clean_name for ch in ('/', '\\')) or any(ord(ch) < 32 for ch in clean_name):
            raise ValueError('名称不能包含路径分隔符或控制字符')
        if not self._auth.has_oauth and not self._auth.has_cookie:
            raise RuntimeError('尚未配置 115 凭证，请在「设置 → 115 网盘」扫码登录。')
        self._auth.rename(int(sid), clean_name)
        return {'id': sid, 'name': clean_name}

    def _require_client(self):
        """cookie 客户端；没有 cookie 时抛 RuntimeError（Worker 据 NO_COOKIE 判为鉴权问题并暂停）。"""
        client = self._auth.cookie_client()
        if client is None:
            raise RuntimeError(f'115 客户端不可用：读分享、转存与读回核验{NO_COOKIE}（写操作可走 OAuth）')
        return client

    async def prepare(self, ctx: PipelineContext) -> dict[str, Any]:
        self._require_client()
        if ctx.parsed.share_code:
            storage_ns = ctx.ns('storage')
            identity = _split_identity(storage_ns)
            fastpath = _split_fastpath_record(storage_ns)
            if fastpath is not None:
                # 拆包子任务快速通道：拆分时已选定单文件并持久化完整记录，直接按它转存，
                # 不再全量递归列整个分享（243 个子任务列 243 遍是风控主因）。字幕无从得知，不拖全包字幕。
                if not isinstance(storage_ns.get('split_file'), dict):
                    # 存量任务靠 manual_candidates 补齐的记录回填，下次重试直接走快速通道
                    storage_ns['split_file'] = {
                        key: fastpath.get(key) for key in ('id', 'name', 'size', 'sha1')
                    }
                storage_ns.pop('manual_candidates', None)
                storage_ns.pop('manual_selection_needed', None)
                selection = {'files': [fastpath], 'episodes': [], 'season': None, 'pairs': []}
                return await run_blocking(self._stage_sync, ctx, selection)
            listing_result = await run_blocking(self._list_share_media_sync, ctx)
            while True:
                listing, share_subs = listing_result
                try:
                    selection = await self.select(ctx, listing)
                    break
                except NeedsManual as exc:
                    if (identity is not None and getattr(listing_result, 'cache_hit', False)
                            and not _identity_in_listing(identity, listing)):
                        # 缓存清单里没有已选文件：分享内容可能已变化（文件被替换/新增），
                        # 失效后真列一次再判，不能拿旧清单把子任务误判成校验失败。
                        self._invalidate_share_listing(ctx.parsed.share_code, ctx.parsed.receive_code)
                        listing_result = await run_blocking(
                            lambda: self._list_share_media_sync(ctx, force_refresh=True))
                        continue
                    if identity is not None:
                        # 已选单文件的子任务校验失败：不写整包候选（详情页不能退化成父包拆分 UI），
                        # 错误文案只写这一个文件的原因，重试仍按原选择走。
                        storage_ns.pop('manual_candidates', None)
                        storage_ns.pop('manual_selection_needed', None)
                        chosen = identity['name'] or identity['file_id']
                        raise NeedsManual(f'已选文件「{chosen}」转存前校验未通过：{exc}') from None
                    storage_ns['manual_candidates'] = [
                        {
                            **({'id': str(v['id'])} if v.get('id') is not None else {}),
                            'name': str(v.get('name') or ''),
                            'size': v.get('size') if type(v.get('size')) is int else None,
                        }
                        for v in listing[:50]
                        if v.get('name')
                    ]
                    storage_ns['manual_selection_needed'] = True
                    raise
            if identity is not None and len(selection['files']) == 1:
                # 存量子任务这次（多半靠缓存清单）选定了单文件：把完整记录回填持久化，
                # 之后重试直接走快速通道，不再列包。校验没通过时不会走到这里，不会绕过校验。
                chosen_file = selection['files'][0]
                if (str(chosen_file.get('id') or '') == identity['file_id'] or not identity['file_id']) \
                        and type(chosen_file.get('size')) is int and chosen_file['size'] > 0:
                    storage_ns['split_file'] = {
                        'id': str(chosen_file['id']),
                        'name': str(chosen_file.get('name') or identity['name']),
                        'size': chosen_file['size'],
                        'sha1': str(chosen_file['sha1']) if chosen_file.get('sha1') else None,
                    }
                    storage_ns['split_file_id'] = str(chosen_file['id'])
            storage_ns.pop('manual_candidates', None)
            storage_ns.pop('manual_selection_needed', None)
            matched_subs = (
                _strict_subtitles(selection['files'], share_subs, ctx.parsed.title)
                if identity is not None
                else match_subtitles_to_videos(selection['files'], share_subs)
            )
            if matched_subs:
                used_names = {f['name'] for f in selection['files']}
                dedup_subs: list[dict] = []
                for sub in matched_subs:
                    if sub['name'] not in used_names:
                        used_names.add(sub['name'])
                        dedup_subs.append(sub)
                if dedup_subs:
                    selection['subtitles'] = dedup_subs
        elif ctx.parsed.ed2k:  # 电驴链接：文件名与大小就写在链接里
            listing = ed2k_listing(ctx.parsed)
            if not listing:
                raise NeedsManual('电驴链接里没有视频文件')
            selection = await self.select(ctx, listing)
        elif ctx.parsed.magnet:  # 磁力链接：下载完成后再从暂存目录递归筛选视频与季集
            listing = magnet_listing(ctx.parsed)
            if not listing:
                raise NeedsManual('消息里没有有效的磁力链接')
            pairs = [[ctx.parsed.season if ctx.parsed.season is not None else 1, ep]
                     for ep in ctx.parsed.episodes] if ctx.parsed.episodes else []
            selection = {'files': listing, 'cloud_tasks': list(listing), 'cloud_kind': 'magnet',
                         'episodes': list(ctx.parsed.episodes), 'season': ctx.parsed.season, 'pairs': pairs}
        else:
            raise NeedsManual('缺少可转存的分享、电驴或磁力链接')
        return await run_blocking(self._stage_sync, ctx, selection)

    async def discard(self, ctx: PipelineContext) -> None:
        """去重跳过或转存拒绝时删除尚未使用的空暂存目录；非空绝不删除。"""
        manifest = ctx.ns('storage').get('manifest') or {}
        stage = manifest.get('staging_cid')
        if not isinstance(stage, int):
            return
        parent_stage = manifest.get('staging_parent_cid')
        await run_blocking(self._discard_sync, stage, parent_stage if isinstance(parent_stage, int) else None)

    def _discard_sync(self, stage: int, parent_stage: int | None = None) -> None:
        client = self._require_client()
        try:
            if list_dir(client, stage):
                return
            self._auth.delete([stage])
        except FileNotFoundError:
            pass  # 已经不在了（列目录时 DirectoryMissing，删除时 WriteTargetMissing）
        if parent_stage is not None:
            try:
                if not list_dir(client, parent_stage):
                    self._auth.delete([parent_stage])
            except Exception:  # noqa: BLE001
                pass

    async def reconcile_partial(self, ctx: PipelineContext) -> dict[str, Any]:
        """人工选了「按已到的文件继续」：只读核验，暂存目录里的文件都与清单对得上就按这些文件出回执，
        回执的 missing 是没到的文件名。不发任何写请求，没到的文件不会补转存。"""
        manifest = ctx.ns('storage')['manifest']
        return self._partial_receipt(manifest, await run_blocking(self._staged, manifest))

    def _staged(self, manifest: dict) -> list[dict]:
        """暂存目录里现在的文件（与清单同样的记录结构）。"""
        return [file_record(x) for x in list_dir(self._require_client(), manifest['staging_cid'])]

    async def abandon(self, ctx: PipelineContext) -> None:
        """人工选了「放弃这次转存」：把独占暂存目录（连同已到的文件）移进 115 回收站，并读回确认已不在。
        删除可以重复执行：结果不明时再点一次即可。"""
        manifest = ctx.ns('storage')['manifest']
        if not ctx.parsed.share_code:
            await run_blocking(self._cloud_cancel_sync, manifest)
        parent_stage = manifest.get('staging_parent_cid')
        parent_cid = int(parent_stage or manifest['to_cid'])
        await run_blocking(
            self._abandon_sync,
            int(manifest['staging_cid']),
            parent_cid,
            bool(parent_stage),
        )

    def _cloud_cancel_sync(self, manifest: dict) -> None:
        """放弃电驴或磁力链接的转存：删掉还在云下载里的任务（已下到暂存目录的文件随目录一起删）。"""
        client = self._require_client()
        tasks = manifest.get('cloud_tasks') or manifest['files']
        cloud_drop(client, sorted(cloud_tasks(client, {f['id'] for f in tasks})))

    async def list_staged_videos(self, ctx: PipelineContext, *, on_progress=None) -> list[dict[str, Any]]:
        """递归读取任务暂存目录里的全部视频文件（含真实 115 文件 ID、大小与 sha1），供合集拆分使用。"""
        manifest = ctx.ns('storage').get('manifest') or {}
        stage = manifest.get('staging_cid')
        if stage is None or stage == '':
            return []
        return await run_blocking(lambda: self._list_staged_videos_sync(int(stage), on_progress=on_progress))

    def _list_staged_videos_sync(self, stage: int, *, on_progress=None) -> list[dict[str, Any]]:
        client = self._require_client()
        return self._collect_staged_videos(client, stage, on_progress=on_progress)

    async def list_share_videos(self, ctx: PipelineContext, *, on_progress=None) -> list[dict[str, Any]]:
        """只读列出 115 分享内的全部视频文件（含分享内文件 ID 与体积），供 115 分享合集拆分预览与执行。"""
        if not ctx.parsed or not ctx.parsed.share_code:
            return []
        return await run_blocking(lambda: self._list_share_sync(ctx, lenient=True, on_progress=on_progress))

    async def drop_cloud_records(self, ctx: PipelineContext) -> None:
        """仅清理云下载任务记录（绝不删除暂存目录里的已下载视频），供合集拆分成子电影任务后收尾。"""
        manifest = ctx.ns('storage').get('manifest') or {}
        if ctx.parsed and ctx.parsed.share_code:
            return
        tasks = manifest.get('cloud_tasks') or manifest.get('files') or []
        if not tasks:
            return
        try:
            await run_blocking(self._cloud_cancel_sync, manifest)
        except Exception as exc:  # noqa: BLE001 - 记录删不掉不影响已拆分的子任务入库
            log.warning('合集拆分后清理云下载任务记录失败（已忽略）：%s', exc)

    def _abandon_sync(self, stage: int, parent: int, cleanup_parent: bool = False) -> None:
        client = self._require_client()
        try:
            siblings = list_dir(client, parent)
        except FileNotFoundError:
            # 父暂存目录（如 .reelay-tmp）已不存在；兜底直查 stage 本身，也不存在即视为已清理完成
            try:
                list_dir(client, stage)
            except FileNotFoundError:
                return
            try:
                self._auth.delete([stage])
            except FileNotFoundError:
                return
            return
        if not any(x['id'] == stage for x in siblings):
            return  # 上次已删除
        try:
            self._auth.delete([stage])
        except WriteTargetMissing:
            pass  # 列出之后被别处删掉了：下面读回确认
        try:
            after = list_dir(client, parent)
        except FileNotFoundError:
            return  # 删后父目录已不在，说明暂存目录已清理
        if any(x['id'] == stage for x in after):
            raise RuntimeError('删除暂存目录后读回仍在，请稍后再试')
        if cleanup_parent:
            try:
                if not after:
                    self._auth.delete([parent])
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _dir_has_video(client, dir_id: int, *, max_depth: int = 5, max_entries: int = 200) -> bool:
        """递归检查目录内是否仍包含视频文件；层级过深或条目过多时保守返回 True，绝不误删。"""
        seen = 0

        def walk(cid: int, depth: int) -> bool:
            nonlocal seen
            if depth > max_depth:
                return True
            for item in list_dir(client, cid):
                seen += 1
                if seen > max_entries:
                    return True
                if item.get('is_dir') or item.get('is_directory'):
                    if walk(int(item['id']), depth + 1):
                        return True
                elif is_video(item.get('name', '')):
                    return True
            return False

        return walk(int(dir_id), 0)

    @staticmethod
    def _dir_has_any_file(client, dir_id: int, *, max_depth: int = 4, max_entries: int = 200) -> bool:
        """递归检查目录内是否存在任意文件（含视频/字幕/NFO/图片）；层级过深或条目过多时保守返回 True，绝不误删。"""
        seen = 0

        def walk(cid: int, depth: int) -> bool:
            nonlocal seen
            if depth > max_depth:
                return True
            for item in list_dir(client, cid):
                seen += 1
                if seen > max_entries:
                    return True
                if item.get('is_dir') or item.get('is_directory'):
                    if walk(int(item['id']), depth + 1):
                        return True
                else:
                    return True
            return False

        return walk(int(dir_id), 0)

    def _cleanup_leftover_sync(self, save_dirs: dict[str, str], active_task_ids: set[str]) -> dict[str, Any]:
        """扫描已配置保存目录下的历史残留 .reelay-* 暂存目录，以及 Reelay 风格纯空作品/季目录骨架，移入 115 回收站。"""
        client = self._require_client()
        cleaned = 0
        cleaned_empty_dirs = 0
        skipped_active = 0
        skipped_with_videos = 0
        errors: list[str] = []
        seen_roots: set[int] = set()
        work_or_season_re = re.compile(r'(?:\[tmdbid=\d+\]|\((?:19|20)\d{2}\)|^Season\s+\d+$)', re.I)

        def _try_trash_stage(item: dict[str, Any]) -> None:
            nonlocal cleaned, skipped_active, skipped_with_videos
            name = str(item.get('name') or '')
            if not name.startswith('.reelay-'):
                return
            tid = name[len('.reelay-'):]
            if tid in active_task_ids:
                skipped_active += 1
                return
            dir_id = int(item['id'])
            try:
                if self._dir_has_video(client, dir_id):
                    skipped_with_videos += 1
                    return
                self._auth.delete([dir_id])
                cleaned += 1
            except FileNotFoundError:
                pass
            except Exception as exc:  # noqa: BLE001
                errors.append(f'{name}: {exc}')

        def _prune_empty_work_dirs(entries: list[dict[str, Any]], depth: int) -> None:
            nonlocal cleaned_empty_dirs
            if depth > 3:
                return
            for entry in entries:
                if not (entry.get('is_dir') or entry.get('is_directory')):
                    continue
                ename = str(entry.get('name') or '').strip()
                if not ename or ename == self.STAGING_ROOT_NAME or ename.startswith('.reelay-'):
                    continue
                dir_id = int(entry['id'])
                if work_or_season_re.search(ename):
                    try:
                        if not self._dir_has_any_file(client, dir_id):
                            self._auth.delete([dir_id])
                            cleaned_empty_dirs += 1
                            continue
                    except FileNotFoundError:
                        continue
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f'{ename}: {exc}')
                        continue
                # 下探分类目录（如 电影/国产电影、动漫/国产动漫）或非空作品目录（检查内部空 Season 目录）
                if depth < 3:
                    try:
                        sub = list_dir(client, dir_id)
                    except FileNotFoundError:
                        continue
                    except Exception:  # noqa: BLE001
                        continue
                    _prune_empty_work_dirs(sub, depth + 1)

        for raw_cid in (save_dirs or {}).values():
            try:
                root_cid = int(str(raw_cid).strip())
            except (TypeError, ValueError):
                continue
            if root_cid in seen_roots:
                continue
            seen_roots.add(root_cid)
            try:
                children = list_dir(client, root_cid)
            except FileNotFoundError:
                continue
            for entry in children:
                if not (entry.get('is_dir') or entry.get('is_directory')):
                    continue
                ename = str(entry.get('name') or '')
                if ename == self.STAGING_ROOT_NAME:
                    tmp_cid = int(entry['id'])
                    try:
                        sub_entries = list_dir(client, tmp_cid)
                    except FileNotFoundError:
                        continue
                    for sub in sub_entries:
                        if sub.get('is_dir') or sub.get('is_directory'):
                            _try_trash_stage(sub)
                    try:
                        if not list_dir(client, tmp_cid):
                            self._auth.delete([tmp_cid])
                    except Exception:  # noqa: BLE001
                        pass
                elif ename.startswith('.reelay-'):
                    _try_trash_stage(entry)
            _prune_empty_work_dirs(children, 0)

        return {
            'cleaned': cleaned,
            'cleaned_empty_dirs': cleaned_empty_dirs,
            'skipped_active': skipped_active,
            'skipped_with_videos': skipped_with_videos,
            'errors': errors[:5],
        }

    async def cleanup_leftover_staging(self, save_dirs: dict[str, str], active_task_ids: set[str]) -> dict[str, Any]:
        return await run_blocking(self._cleanup_leftover_sync, save_dirs, active_task_ids)

    async def save(self, ctx: PipelineContext) -> dict[str, Any]:
        return await run_blocking(self._receive_sync, ctx)

    async def reconcile(self, ctx: PipelineContext) -> dict[str, Any]:
        return await run_blocking(self._verify_sync, ctx)

    def _verify_sync(self, ctx: PipelineContext) -> dict[str, Any]:
        """只读核验。暂存目录为空且 115 明确说分享已不可用时，转存确定没有发生、以后也不会发生，按失败处理；
        登录失效、风控等查不清分享状态的情况照常抛出（见 share_check），不按失败处理。"""
        manifest, p = ctx.ns('storage')['manifest'], ctx.parsed
        if not p.share_code:
            return self._cloud_verify_sync(ctx, manifest)
        client = self._require_client()
        if list_dir(client, manifest['staging_cid']):
            _forget_refusal(manifest)  # 已有文件落地：之前的拒绝不再说明什么，只按清单核验
            return self._reconcile_sync(manifest)
        refused, busy = manifest.get('refused'), bool(manifest.get('refused_busy'))
        try:
            problem = share_problem(client, p.share_code, p.receive_code)
        except (StorageBusy, AuthExpired):
            raise  # 冷却结束、重新登录后再核验（拒绝记录留着）
        except Exception:
            if not refused:
                raise
            problem = None  # 查不清分享状态，但 115 已明确拒绝过：按可以重发处理
        if problem:
            _forget_refusal(manifest)
            self._invalidate_share_listing(p.share_code, p.receive_code)
            raise TransferRejected(problem, permanent=True)
        if refused:
            # 115 明确拒绝了上次转存（发送时没来得及读回暂存目录），现在暂存目录仍为空：确定没有转存，回到发送前重发。
            # 先清掉拒绝记录：回到发送前落库的清单里不能有它（见 _REFUSAL_KEYS）
            _forget_refusal(manifest)
            raise TransferRejected(refused, busy=busy)
        return self._reconcile_sync(manifest)

    @staticmethod
    def _share_listing_cache_key(share_code: str, receive_code: str | None, lenient: bool) -> str:
        # lenient 清单可能跳过过深目录，与完整清单分开缓存，绝不拿 lenient 的当完整用（反之完整可不冒充 lenient 的进度语义）
        raw = f"{share_code}\0{receive_code or ''}\0{'lenient' if lenient else 'full'}"
        return hashlib.sha256(raw.encode()).hexdigest()

    def _invalidate_share_listing(self, share_code: str | None, receive_code: str | None = None) -> None:
        """分享内容已变化或被判不可用时清掉它的缓存清单（完整与 lenient 都清）。"""
        if not share_code:
            return
        with self._share_listing_guard:
            for lenient in (False, True):
                self._share_listing_cache.pop(
                    self._share_listing_cache_key(share_code, receive_code, lenient), None)

    def _list_share_media_sync(
        self,
        ctx: PipelineContext,
        *,
        lenient: bool = False,
        on_progress=None,
        force_refresh: bool = False,
    ) -> _ShareListing:
        """列分享清单；拆包子任务（已选定单文件）在 TTL 内复用进程内缓存，单飞防并发重复列。

        只有拆包子任务复用：它们要找的文件已选定，清单新旧只影响找不找得到（找不到会失效重列）。
        普通任务与拆分预览永远真列——同一分享可能已更新新集，拿旧清单会把新集误判成已入库跳过；
        它们列到的新清单顺带刷新缓存，供后续子任务命中。
        缓存只存只读的分享文件清单；目标目录、暂存目录、落地核验都不走缓存。
        列包失败（分享不可用/风控/目录过深）不缓存，下次照常真列。force_refresh 跳过缓存真列并刷新缓存。
        """
        p = ctx.parsed
        key = self._share_listing_cache_key(p.share_code, p.receive_code, lenient)
        with self._share_listing_guard:
            lock = self._share_listing_locks.setdefault(key, threading.Lock())
            # 锁表防无限增长：太多时清掉没缓存、没人持有的锁（持锁的正在列，不能动）
            if len(self._share_listing_locks) > 64:
                for stale_key in [k for k, v in self._share_listing_locks.items()
                                  if k != key and k not in self._share_listing_cache and not v.locked()]:
                    del self._share_listing_locks[stale_key]
        with lock:
            reuse = not lenient and _split_identity(ctx.ns('storage')) is not None
            if reuse and not force_refresh:
                with self._share_listing_guard:
                    cached = self._share_listing_cache.get(key)
                if cached is not None and cached[0] > time.monotonic():
                    videos = [dict(v) for v in cached[1]]
                    subtitles = [dict(v) for v in cached[2]]
                    if on_progress is not None:
                        try:
                            on_progress(0, len(videos))
                        except Exception:  # noqa: BLE001
                            pass
                    return _ShareListing(videos, subtitles, cache_hit=True)
            client = self._require_client()
            problem = share_problem(client, p.share_code, p.receive_code)
            if problem:
                self._invalidate_share_listing(p.share_code, p.receive_code)
                raise ShareUnavailable(problem)
            videos, subtitles = self._collect_share_media(
                P115Share(client, p.share_code, p.receive_code),
                lenient=lenient,
                on_progress=on_progress,
            )
            with self._share_listing_guard:
                self._share_listing_cache[key] = (
                    time.monotonic() + SHARE_LISTING_CACHE_TTL,
                    [dict(v) for v in videos],
                    [dict(v) for v in subtitles],
                )
                while len(self._share_listing_cache) > SHARE_LISTING_CACHE_MAX:
                    oldest = min(self._share_listing_cache, key=lambda k: self._share_listing_cache[k][0])
                    del self._share_listing_cache[oldest]
            return _ShareListing(videos, subtitles, cache_hit=False)

    def _list_share_sync(
        self,
        ctx: PipelineContext,
        *,
        lenient: bool = False,
        on_progress=None,
    ) -> list[dict]:
        videos, _ = self._list_share_media_sync(ctx, lenient=lenient, on_progress=on_progress)
        return videos

    def _ensure_staging_root(self, client, parent: int) -> int:
        """在保存目录下统一复用单个隐藏目录 .reelay-tmp 存放各任务暂存目录，避免散落污染媒体库根目录。"""
        with self._stage_root_lock:
            matches = [x for x in list_dir(client, parent) if x['name'] == self.STAGING_ROOT_NAME]
            if len(matches) > 1 or (matches and not matches[0]['is_dir']):
                raise RuntimeError(f'暂存根目录 {self.STAGING_ROOT_NAME} 名称冲突，需人工处理')
            if matches:
                return int(matches[0]['id'])
            return int(make_dir(self._auth, client, parent, self.STAGING_ROOT_NAME))

    def _stage_sync(self, ctx: PipelineContext, selection: dict) -> dict[str, Any]:
        files = selection['files']
        if len({x['name'] for x in files}) != len(files):
            raise NeedsManual('分享内视频文件重名，需人工选择后再转存')
        parent = int(ctx.save_dir_cid)
        name = f'.reelay-{ctx.task_id}'
        client = self._require_client()
        staging_root = self._ensure_staging_root(client, parent)
        matches = [x for x in list_dir(client, staging_root) if x['name'] == name]
        if len(matches) > 1 or (matches and not matches[0]['is_dir']):
            raise RuntimeError('暂存目录名称冲突，需人工处理')
        stage = matches[0]['id'] if matches else make_dir(self._auth, client, staging_root, name)
        return {'to_cid': parent, 'staging_cid': int(stage), 'staging_parent_cid': int(staging_root), **selection}

    def _receive_sync(self, ctx: PipelineContext) -> dict[str, Any]:
        """发出一次转存（或云下载）。契约（见 TransferRejected / TransferUncertain / StorageBusy）：
        只有确定请求没有发出时才抛 StorageBusy；115 明确拒绝且读回暂存目录为空时抛 TransferRejected；
        发出后读不回、结果说不清时抛 TransferUncertain 或原样抛出，由内核只读核验，绝不重发。"""
        manifest = ctx.ns('storage')['manifest']
        p = ctx.parsed
        try:  # 发出转存之前：还没有发出任何写请求
            client = self._require_client()
            staged = list_dir(client, manifest['staging_cid'])
        except StorageBusy:
            raise  # 冷却期间被挡下：什么都没发出，到点再来
        except Exception as exc:
            expired = _auth_refusal(exc)
            if expired is not None:
                raise expired from None
            if isinstance(exc, DirectoryMissing):
                # 暂存目录在网盘里被删了：清单指着一个不存在的目录，原地重试只会一直失败。转存还没发出，
                # 让内核丢掉这份清单、下次从准备开始（重新建暂存目录，新清单先落库再发送），不在这里新建目录
                raise TransferRejected(f'暂存目录已不在网盘里（{str(exc)[:80]}），下次重新准备转存',
                                       restage=True) from exc
            # 读不了暂存目录，转存还没发出：确定没有转存，按可重试的拒绝退避后再来（计入重试次数）。
            # 不能当成结果不明转人工：那样会一直复查一个什么都不会出现的空目录
            raise TransferRejected(f'发送前读不了暂存目录：{str(exc)[:120]}') from exc
        if not p.share_code:
            return self._cloud_receive_sync(ctx, client, manifest, staged, ctx.ns('storage'))
        # 独占目录非空时只能核验，绝不追加一份转存。
        if staged:
            return self._reconcile_sync(manifest)
        # check_response 检查业务状态；异常结果交给 reconcile，不能自动重发。
        receive_ids = [x['id'] for x in manifest['files']] + [
            s['id'] for s in (manifest.get('subtitles') or []) if s.get('id') is not None
        ]
        try:
            recv = P115Share(client, p.share_code, p.receive_code).receive(
                receive_ids, manifest['staging_cid'])
        except RiskRefused as risk:
            # 请求到了 115、被风控拒绝，冷却已经开始：读不回暂存目录，确认不了什么都没转存。冷却结束后只读核验，
            # 暂存目录仍为空时据这条拒绝记录重发（见 _verify_sync）
            reason = f'115 以风控拒绝了转存（{risk.reason[:80]}）'
            _remember_refusal(manifest, reason, busy=True)
            raise TransferUncertain(f'{reason}，冷却结束后读回暂存目录再决定是否重发') from None
        except StorageBusy:
            raise  # 冷却期间被请求治理挡下：请求没有发出
        except Exception as exc:
            self._raise_refusal(client, ctx, manifest, exc)
        try:
            receipt = _await_landing(lambda: self._reconcile_sync(manifest), LANDING_WAIT)
        except StorageBusy as busy:
            # 转存请求已经发出，只是核验被风控冷却挡住了：结果不明，之后只读核验
            uncertain = TransferUncertain(f'转存请求已发出，核验时 {busy}')
            uncertain.response = _response_text(recv)
            raise uncertain from None
        except TransferUncertain as uncertain:
            # 115 接受了请求，文件却迟迟没到：记下 115 当时的回应，供排查
            uncertain.response = _response_text(recv)
            raise
        receipt['received'] = recv
        return receipt

    def _raise_refusal(self, client, ctx: PipelineContext, manifest: dict, exc: Exception) -> NoReturn:
        """转存请求抛出异常后据此决定怎么报（总是抛出）。登录失效：没登录的请求不会转存，抛 TransferRejected（Worker
        暂停存储）。115 明确拒绝：读回暂存目录仍为空时抛 TransferRejected（分享不可用时 permanent），已有文件落地时
        原样抛出；读回暂存目录失败（冷却、登录失效、超时、列不全等），或查分享状态被风控冷却、登录失效挡下时，记下拒绝
        并抛 TransferUncertain，保持 receiving，之后由 _verify_sync 读回再决定是否重发（已有文件落地时它清掉拒绝记录）。
        转存请求本身结果不明（超时、连接中断）时原样抛出，交给只读核验。"""
        p = ctx.parsed
        expired = _auth_refusal(exc)
        if expired is not None:
            raise expired from None
        refused = rejection(exc)
        if refused is None:
            raise exc
        reason = rejected(refused) or '115 拒绝了转存'
        try:
            landed = list_dir(client, manifest['staging_cid'])
        except Exception as error:
            # 115 已经明确拒绝，只是这次读不回暂存目录：记下拒绝，之后读回为空时据它重发，不会卡在待人工。
            # 登录失效时内核紧接着只读核验，同样读不了暂存目录，按鉴权失效暂停存储，重新登录后再核验
            _remember_refusal(manifest, reason)
            raise TransferUncertain(f'115 拒绝了转存（{reason}），读回暂存目录时失败：'
                                    f'{type(error).__name__}: {str(error)[:120]}') from None
        if landed:
            raise exc
        try:
            problem = share_problem(client, p.share_code, p.receive_code)
        except (StorageBusy, AuthExpired) as error:
            # 查不了分享状态，说不清是可以重试还是分享已不可用：不在这里猜，冷却结束或重新登录后读回再决定
            _remember_refusal(manifest, reason)
            raise TransferUncertain(f'115 拒绝了转存（{reason}），查询分享状态时 {error}') from None
        except Exception as error:  # noqa: BLE001 - 查不清分享状态：按可以重试的拒绝处理，不当作结果不明
            log.warning('转存被拒后查询分享状态失败，按可以重试处理：%s', error)
            problem = None
        if problem:
            self._invalidate_share_listing(p.share_code, p.receive_code)
        raise TransferRejected(problem or reason, permanent=bool(problem)) from None

    def _cloud_receive_sync(
        self, ctx: PipelineContext, client, manifest: dict, staged: list[dict], ns: dict,
    ) -> dict[str, Any]:
        """把电驴或磁力链接交给 115 云下载，下到独占暂存目录。115 已有资源时几秒内就到；
        没到时结果不明，交给 reconcile 只读核验（之后后台按云下载的进度复查）。"""
        if staged:
            return self._cloud_verify_sync(ctx, manifest)  # 独占目录非空：已经发过，只核验
        cloud_files = manifest.get('cloud_tasks') or manifest['files']
        resp = self._cloud_add(client, cloud_files, manifest['staging_cid'], ns)
        try:
            receipt = _await_landing(lambda: self._cloud_verify_sync(ctx, manifest, just_added=True), CLOUD_WAIT)
        except StorageBusy as busy:
            uncertain = TransferUncertain(f'云下载任务已添加，核验时 {busy}')
            uncertain.response = _response_text(resp)
            raise uncertain from None
        except TransferUncertain as uncertain:
            uncertain.response = _response_text(resp)
            raise
        receipt['received'] = resp
        return receipt

    def _cloud_add(self, client, files: list[dict], stage: int, ns: dict) -> dict:
        """批量添加云下载任务。同一个链接已有任务时（115 不会再下一份），已完成或失败的旧记录删掉再添加；
        还在下载的不动，按指数退避稍后重试（不消耗任务重试次数），累计超过 24h 转人工。
        一个都没加上时抛 TransferRejected（没有发生下载，可以安全地重新发送）。

        第一次添加已有链接被接受时，后面处理已有任务（查询、删除旧记录、重新添加）的任何失败都抛 TransferUncertain：
        已经有文件在往暂存目录下载，不能当作什么都没发生而回到发送前（StorageBusy、TransferRejected）。
        """
        def add(items):
            payload = {f'url[{i}]': f['url'] for i, f in enumerate(items)}
            return client.clouddownload_task_add_urls({**payload, 'wp_path_id': stage})

        try:
            # 被风控拒绝（RiskRefused）时同样原样抛出：一个都没加上，115 对同一链接不会再下一份，到点重发是安全的
            resp = add(files)
            results = cloud_results(resp, files)
        except Exception as exc:
            expired = _auth_refusal(exc)
            if expired is None:
                raise
            raise expired from None
        accepted = [f['name'] for f in files if results[f['id']].get('state')]
        existing = [f for f in files if int(results[f['id']].get('errcode') or 0) == CLOUD_EXISTS]
        if existing:
            try:
                tasks = cloud_tasks(client, {f['id'] for f in existing})
                busy = [f['name'] for f in existing
                        if f['id'] in tasks and 0 <= int(tasks[f['id']].get('status') or 0) < CLOUD_DONE]
                if busy:
                    if accepted:
                        # 另有链接本次已成功加入、下载已经发生：保留原语义转 TransferUncertain 走只读核验
                        raise TransferRejected(f'「{busy[0]}」已在 115 云下载里下载中，等它下完后自动重试')
                    self._raise_cloud_busy(ns, busy[0])  # 必定抛出 StorageBusy 或超窗的 permanent TransferRejected
                # 旧任务已完成/失败：脱离“别处下载中”状态，删掉记录再添加，并清掉退避计数
                ns.pop('cloud_busy', None)
                cloud_drop(client, [f['id'] for f in existing])
                retried = cloud_results(add(existing), existing)
            except Exception as exc:
                if accepted:
                    uncertain = TransferUncertain(
                        f'已有 {len(accepted)} 个链接加进云下载，处理其余已有任务时失败（{type(exc).__name__}: {exc}）')
                    uncertain.response = _response_text(resp)
                    raise uncertain from exc
                expired = _auth_refusal(exc)
                if expired is None:
                    raise
                raise expired from None
            results.update(retried)
            resp = {'first': resp, 'retried': retried}
        failed = {f['name']: results[f['id']] for f in files if not results[f['id']].get('state')}
        if len(failed) == len(files):
            first = next(iter(failed.values()))
            reason = rejected({**first, 'state': False}) or '115 没有接受云下载任务'
            raise TransferRejected(f'115 云下载没有接受：{reason}')
        ns.pop('cloud_busy', None)  # 本次已成功加入，退避状态不再需要
        return resp

    @staticmethod
    def _raise_cloud_busy(ns: dict, name: str) -> NoReturn:
        """同一链接在别处下载中：记录首次时间与连续次数，按 2/4/8…分钟（封顶 30 分钟）退避；超过 24h 转人工。

        抛 StorageBusy 时请求确定没有被本任务发出，Worker 延迟到点重领且不消耗重试次数；
        超窗抛 permanent TransferRejected，内核不再自动重试，留给用户在 115 确认后手动处理。
        """
        now = time.time()
        record = ns.get('cloud_busy') or {}
        since = float(record.get('since') or now)
        count = int(record.get('count') or 0) + 1
        if now - since > CLOUD_BUSY_WINDOW_SEC:
            ns.pop('cloud_busy', None)
            raise TransferRejected(
                f'「{name}」已在 115 云下载中超过 24 小时仍未完成，请到 115 确认后重试', permanent=True)
        ns['cloud_busy'] = {'since': since, 'count': count}
        delay = min(CLOUD_BUSY_BASE_SEC * 2 ** (count - 1), CLOUD_BUSY_MAX_SEC)
        raise StorageBusy(f'「{name}」已在 115 云下载里下载中，{int(delay)} 秒后自动重试', now + delay)

    def _cloud_verify_sync(self, ctx: PipelineContext, manifest: dict, *, just_added: bool = False) -> dict[str, Any]:
        """只读核验电驴或磁力链接的云下载转存。"""
        if manifest.get('cloud_kind') == 'magnet':
            return self._magnet_verify_sync(ctx, manifest, just_added=just_added)
        client = self._require_client()
        actual = self._staged(manifest)
        expected = manifest['files']
        try:
            landed = verified_files(expected, actual)
        except TransferUncertain as uncertain:
            # 只有空目录或严格匹配的部分文件才能按下载进度等待；名称、大小等不符时
            # 保留原始核验原因，不能误报成「还在下载」，更不能据任务消失判定可以重发。
            if actual and not getattr(uncertain, 'partial', None):
                raise
            names = {x['name'] for x in actual}
            missing = [f for f in expected if f['name'] not in names]
            if not missing:
                raise
            tasks = cloud_tasks(client, {f['id'] for f in missing})
            failed = [f['name'] for f in missing if f['id'] in tasks and int(tasks[f['id']].get('status') or 0) < 0]
            absent = [f['name'] for f in missing if f['id'] not in tasks]
            arrived = len(expected) - len(missing)
            if failed and not arrived:
                raise TransferRejected(f'115 云下载失败：{"、".join(failed[:2])}{" 等" if len(failed) > 2 else ""}',
                                       permanent=True) from None
            if absent and not arrived and not just_added:
                raise TransferRejected('115 云下载里没有这次的任务（没加上或已被删除）') from None
            completed = [t for t in tasks.values() if int(t.get('status') or 0) == CLOUD_DONE]
            pending = [t for t in tasks.values() if int(t.get('status') or 0) >= 0
                       and int(t.get('status') or 0) != CLOUD_DONE]
            settling = [t for t in pending if float(t.get('percentDone') or 0) >= 100]
            downloading = [t for t in pending if float(t.get('percentDone') or 0) < 100]
            waiting = [t for t in downloading if t.get('display_status') == 'waiting']
            running = [t for t in downloading if t.get('display_status') != 'waiting']
            parts = [f'已到 {arrived}/{len(expected)} 个文件']
            if completed:
                parts.append(f'{len(completed)} 个已完成，等待暂存目录文件核验')
            if settling:
                parts.append(f'{len(settling)} 个进度已到 100%，等待 115 确认完成')
            for group, label in ((waiting, '在 115 等待下载'), (running, '还在下载')):
                if group:
                    progress = sum(float(t.get('percentDone') or 0) for t in group) / len(group)
                    parts.append(f'{len(group)} 个{label}，进度 {int(progress)}%')
            if failed:
                parts.append(f'{len(failed)} 个下载失败：{"、".join(failed[:2])}')
            if absent:
                parts.append(f'{len(absent)} 个在云下载里找不到')
            status = '等待文件核验' if completed or settling else '还没完成'
            error = TransferUncertain(f'115 云下载{status}：{"，".join(parts)}')
            error.partial = getattr(uncertain, 'partial', None)
            raise error from None
        try:
            cloud_drop(client, [f['id'] for f in expected])
        except Exception as exc:  # noqa: BLE001 - 记录删不掉不影响已入库的文件
            log.warning('删除云下载任务记录失败：%s', exc)
        return self._receipt(manifest, landed, via='cloud_download')

    def _magnet_verify_sync(self, ctx: PipelineContext, manifest: dict, *, just_added: bool = False) -> dict[str, Any]:
        """只读核验磁力链接的云下载：必须先确认全部磁力任务已达到 CLOUD_DONE，再递归扫描暂存目录、
        复用同一套视频筛选规则确定正片与季集，最后清理云下载记录（不删文件）。"""
        client = self._require_client()
        magnet_tasks = manifest.get('cloud_tasks') or manifest['files']
        tasks = cloud_tasks(client, {t['id'] for t in magnet_tasks})
        staged_top = list_dir(client, manifest['staging_cid'])
        done = [t for t in magnet_tasks if t['id'] in tasks and int(tasks[t['id']].get('status') or 0) == CLOUD_DONE]
        failed = [t['name'] for t in magnet_tasks if t['id'] in tasks and int(tasks[t['id']].get('status') or 0) < 0]
        absent = [t['name'] for t in magnet_tasks if t['id'] not in tasks]
        pending = [tasks[t['id']] for t in magnet_tasks
                   if t['id'] in tasks and 0 <= int(tasks[t['id']].get('status') or 0) < CLOUD_DONE]
        if failed and not done and not staged_top:
            raise TransferRejected(f'115 云下载失败：{"、".join(failed[:2])}{" 等" if len(failed) > 2 else ""}',
                                   permanent=True)
        if absent and not done and not pending and not staged_top and not just_added:
            raise TransferRejected('115 云下载里没有这次的任务（没加上或已被删除）')
        if len(done) < len(magnet_tasks):
            settling = [t for t in pending if float(t.get('percentDone') or 0) >= 100]
            downloading = [t for t in pending if float(t.get('percentDone') or 0) < 100]
            waiting = [t for t in downloading if t.get('display_status') == 'waiting']
            running = [t for t in downloading if t.get('display_status') != 'waiting']
            parts = [f'已完成 {len(done)}/{len(magnet_tasks)} 个磁力任务']
            if settling:
                parts.append(f'{len(settling)} 个进度已到 100%，等待 115 确认完成')
            for group, label in ((waiting, '在 115 等待下载'), (running, '还在下载')):
                if group:
                    progress = sum(float(t.get('percentDone') or 0) for t in group) / len(group)
                    parts.append(f'{len(group)} 个{label}，进度 {int(progress)}%')
            if failed:
                parts.append(f'{len(failed)} 个下载失败：{"、".join(failed[:2])}')
            if absent:
                parts.append(f'{len(absent)} 个在云下载里找不到')
            status = '等待文件核验' if (done or settling) and not downloading else '还没完成'
            raise TransferUncertain(f'115 云下载{status}：{"，".join(parts)}')
        if not staged_top:
            raise TransferUncertain(f'115 云下载等待文件核验：{len(done)} 个已完成，等待暂存目录文件核验')
        videos, staged_subs = self._collect_staged_media(client, manifest['staging_cid'], top=staged_top)
        if not videos:
            raise TransferUncertain('115 云下载已完成，但暂存目录内未找到视频文件，请核验')
        storage_ns = ctx.ns('storage')
        user_hints = storage_ns.get('selection_hints') if isinstance(storage_ns.get('selection_hints'), dict) else None
        try:
            selection = _select_video_items(
                videos,
                ctx.parsed,
                scope=ctx.source_rule.get('episodes_from', 'share'),
                tmdb_ns=ctx.meta.get('tmdb'),
                hints=user_hints,
            )
        except NeedsManual as exc:
            identity = _split_identity(storage_ns)
            if identity is not None:
                # 已选单文件的子任务：不写整包候选，详情页不退化成父包拆分 UI
                storage_ns.pop('manual_candidates', None)
                storage_ns.pop('manual_selection_needed', None)
                chosen = identity['name'] or identity['file_id']
                raise TransferUncertain(
                    f'115 云下载已完成，但已选文件「{chosen}」校验未通过：{exc}') from None
            storage_ns['manual_candidates'] = [
                {
                    **({'id': str(v['id'])} if v.get('id') is not None else {}),
                    'name': str(v.get('name') or ''),
                    'size': v.get('size') if type(v.get('size')) is int else None,
                }
                for v in videos[:50]
                if v.get('name')
            ]
            storage_ns['manual_selection_needed'] = True
            raise TransferUncertain(f'115 云下载已完成，但无法自动筛选视频：{exc}') from None
        storage_ns.pop('manual_candidates', None)
        storage_ns.pop('manual_selection_needed', None)
        # 多集磁力包（如 21-24 补 E24）：若同时含「已入库集」与「缺集」，自动只保留缺集（以及更高清晰度洗版集）进入整理，
        # 多余的已入库集记入 skipped_duplicate_ids 供整理收尾安全移入回收站，避免刷冲突；若全部集都已在库（如人工洗 DV），保持原样交整理确认。
        stored_eps_raw = storage_ns.get('stored_episodes') or []
        upgrade_baselines = storage_ns.get('upgrade_check') or {}
        if not user_hints and stored_eps_raw and selection.get('pairs') and len(selection.get('files') or []) > 1:
            stored_set = {(int(s), int(ep)) for s, ep in stored_eps_raw}
            kept_files: list[dict] = []
            skipped_files: list[dict] = []
            skipped_pairs: list[tuple[int, int]] = []
            kept_pairs: list[tuple[int, int]] = []
            for f in selection['files']:
                fs, fep = f.get('season'), f.get('episode')
                if type(fs) is int and type(fep) is int:
                    pair = (fs, fep)
                    base_r = int(upgrade_baselines.get(f'{fs}:{fep}') or 0)
                    is_upgrade = base_r > 0 and file_resolution_rank(f) > base_r
                    if pair in stored_set and not is_upgrade:
                        skipped_files.append(f)
                        skipped_pairs.append(pair)
                        continue
                    kept_pairs.append(pair)
                kept_files.append(f)
            if kept_files and skipped_files:
                kept_pairs = sorted(set(kept_pairs))
                new_season, new_episodes = summarize_pairs(kept_pairs)
                selection = {
                    'files': kept_files,
                    'episodes': new_episodes,
                    'season': new_season,
                    'pairs': [list(p) for p in kept_pairs],
                }
                manifest['skipped_duplicate_ids'] = [
                    str(f['id']) for f in skipped_files if f.get('id') is not None
                ]
                ctx.log(
                    f'磁力多集包自动跳过已入库集 {pairs_text(sorted(set(skipped_pairs)), with_season=True)}，'
                    f'仅整理缺集 {pairs_text(kept_pairs, with_season=True)}'
                )
        manifest['files'] = selection['files']
        manifest['episodes'] = selection['episodes']
        manifest['season'] = selection['season']
        manifest['pairs'] = selection['pairs']
        matched_subs = (
            _strict_subtitles(selection['files'], staged_subs, ctx.parsed.title)
            if _split_identity(storage_ns) is not None
            else match_subtitles_to_videos(selection['files'], staged_subs)
        )
        try:
            cloud_drop(client, [t['id'] for t in magnet_tasks])
        except Exception as exc:  # noqa: BLE001 - 记录删不掉不影响已入库的文件
            log.warning('删除云下载任务记录失败：%s', exc)
        receipt = self._receipt(manifest, selection['files'], via='cloud_download')
        if matched_subs:
            receipt['subtitles'] = matched_subs
        return receipt

    @staticmethod
    def _collect_staged_media(
        client, root: int, *, top: list[dict] | None = None, max_depth: int = 6, on_progress=None,
    ) -> tuple[list[dict], list[dict]]:
        """递归收集暂存目录里的视频与外挂字幕文件（兼容深层合集与蓝光原盘 BDMV/STREAM 折叠）。"""
        videos: list[dict] = []
        subtitles: list[dict] = []
        scanned_dirs = 0

        def _notify() -> None:
            if on_progress is not None:
                try:
                    on_progress(scanned_dirs, len(videos))
                except Exception:  # noqa: BLE001
                    pass

        def walk(entries: list[dict], depth: int, parent_name: str = '') -> None:
            nonlocal scanned_dirs
            scanned_dirs += 1
            _notify()
            for item in entries:
                if item.get('is_directory') or item.get('is_dir'):
                    dname = str(item.get('name') or '').strip()
                    dlow = dname.lower()
                    if dlow in _BDMV_SKIP_DIRS:
                        continue
                    if dlow == 'bdmv':
                        before = len(videos)
                        _collect_bdmv_main(
                            lambda cid: list_dir(client, int(cid)),
                            int(item['id']),
                            hint_name=parent_name,
                            out_videos=videos,
                        )
                        if len(videos) != before:
                            _notify()
                        continue
                    if depth >= max_depth:
                        raise TransferUncertain('磁力下载目录层级过深，无法自动核验视频清单，请核验')
                    walk(list_dir(client, int(item['id'])), depth + 1, dname or parent_name)
                else:
                    name = item.get('name', '')
                    if is_video(name):
                        rec = file_record(item)
                        if parent_name:
                            rec['hint_name'] = parent_name
                        videos.append(rec)
                        _notify()
                    elif is_subtitle(name):
                        subtitles.append(file_record(item))

        walk(top if top is not None else list_dir(client, root), 0)
        return videos, subtitles

    @classmethod
    def _collect_staged_videos(
        cls,
        client,
        root: int,
        *,
        top: list[dict] | None = None,
        max_depth: int = 6,
        on_progress=None,
    ) -> list[dict]:
        """兼容入口：只返回暂存目录里的视频文件列表。"""
        videos, _ = cls._collect_staged_media(client, root, top=top, max_depth=max_depth, on_progress=on_progress)
        return videos

    def _reconcile_sync(self, manifest: dict) -> dict[str, Any]:
        staged = self._staged(manifest)
        expected_subs = manifest.get('subtitles') or []
        if not expected_subs:
            return self._full_receipt(manifest, staged)
        expected_sub_names = {str(s.get('name') or '') for s in expected_subs if s.get('name')}
        staged_subs: list[dict] = []
        staged_rest: list[dict] = []
        for item in staged:
            if not item.get('is_dir') and item.get('name') in expected_sub_names and is_subtitle(item.get('name', '')):
                staged_subs.append(item)
            else:
                staged_rest.append(item)
        receipt = self._full_receipt(manifest, staged_rest)
        if staged_subs:
            matched = match_subtitles_to_videos(receipt['landed'], staged_subs)
            if matched:
                receipt['subtitles'] = matched
        return receipt

    @staticmethod
    def _collect_share_media(
        share_fs,
        root: int = 0,
        max_depth: int = 6,
        *,
        lenient: bool = False,
        on_progress=None,
    ) -> tuple[list[dict], list[dict]]:
        videos: list[dict] = []
        subtitles: list[dict] = []
        scanned_dirs = 0

        def _notify() -> None:
            if on_progress is not None:
                try:
                    on_progress(scanned_dirs, len(videos))
                except Exception:  # noqa: BLE001
                    pass

        def walk(cid, depth, parent_name: str = ''):
            nonlocal scanned_dirs
            scanned_dirs += 1
            _notify()
            for item in share_fs.iterdir(cid):
                if item.get('is_directory') or item.get('is_dir'):
                    dname = str(item.get('name') or '').strip()
                    dlow = dname.lower()
                    if dlow in _BDMV_SKIP_DIRS:
                        continue
                    if dlow == 'bdmv':
                        before = len(videos)
                        _collect_bdmv_main(
                            share_fs.iterdir,
                            item['id'],
                            hint_name=parent_name,
                            out_videos=videos,
                        )
                        if len(videos) != before:
                            _notify()
                        continue
                    if depth >= max_depth:
                        if lenient:
                            continue
                        raise NeedsManual('分享目录过深，不能完整核验视频清单')
                    walk(item['id'], depth + 1, dname or parent_name)
                else:
                    name = item.get('name', '')
                    if is_video(name):
                        rec = file_record(item)
                        if parent_name:
                            rec['hint_name'] = parent_name
                        videos.append(rec)
                        _notify()
                    elif is_subtitle(name):
                        subtitles.append(file_record(item))

        walk(root, 0)
        return videos, subtitles

    @classmethod
    def _collect_share_videos(
        cls,
        share_fs,
        root: int = 0,
        max_depth: int = 6,
        *,
        lenient: bool = False,
        on_progress=None,
    ) -> list[dict]:
        videos, _ = cls._collect_share_media(
            share_fs,
            root=root,
            max_depth=max_depth,
            lenient=lenient,
            on_progress=on_progress,
        )
        return videos
