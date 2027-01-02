"""分享视频筛选、只读描述、电驴清单与落地文件核验（选集与核验规则与具体网盘无关）。"""
from __future__ import annotations

import re
from typing import Any

from ...core import ai, assist, release, runtime
from ...core.contracts import AlreadyStored, NeedsManual, PipelineContext, TransferUncertain, UpgradeReview
from ...core.media import (
    episode_of,
    file_resolution_rank,
    is_episodic,
    is_extra,
    is_subtitle,
    is_video,
    pairs_text,
    parse_episodes_in_filename,
    resolution_label,
    resolution_rank,
    summarize_pairs,
)

# 电影分享中小于最大文件该比例的视频视为花絮/样片。
MOVIE_EXTRA_RATIO = 0.15
# 预告、样片、花絮不会有这么大：电影分享按文件名全像花絮时，至少这么大的仍当作正片候选。
MOVIE_MIN_SIZE = 1 << 30
# 分段电影（CD1/CD2、上下部）：只能整体转存，不能只选一段。
_MULTIPART_RE = re.compile(r'(?i)(?<![a-z])(?:cd|disc|disk|part|pt)[ ._\-]*\d|[上下]部|[上下]集')

# 只读描述分享时最多列出的目录数：逐集一个目录的大合集要几百次请求，容易触发 115 风控。
DESCRIBE_MAX_DIRS = 20
# 115 表示分享本身不可用（而非临时网络错误、登录失效）的提示语。
SHARE_GONE = ('访问码', '提取码', '取消', '不存在', '过期', '失效', '删除', '违规', '禁止')

# 115 识别的视频清晰度（分享列表的 vdi）：只认核对过的两档（对照文件名里写明 2160p、1080p 的分享）
VDI_RESOLUTION = {5: '2160p', 4: '1080p'}


def _movie_choice_problem(videos: list[dict], chosen: str, parsed) -> str | None:
    if any(_MULTIPART_RE.search(x.get('name', '')) for x in videos):
        return '电影分享疑似分段（CD1/CD2、上下部），不能只选一个文件'
    rank = resolution_rank(chosen)
    if rank < max(resolution_rank(x.get('name', '')) for x in videos) and rank != resolution_rank(parsed.resolution):
        return f'方案选择的「{chosen}」不是清晰度最高的版本，也不是消息所写的清晰度'
    return None


_CONTAINER_PRIORITY = {'.mkv': 4, '.mp4': 3, '.mov': 2, '.ts': 1, '.m2ts': 1}


def _pick_same_stem_container(videos: list[dict]) -> dict | None:
    """若所有电影候选去掉后缀名完全相同（如同名 .mp4 + .mkv 双封装），自动优先选 .mkv。"""
    if len(videos) < 2:
        return None
    stems: set[str] = set()
    for item in videos:
        name = str(item.get('name') or '').strip()
        if '.' not in name:
            return None
        stem, _ = name.rsplit('.', 1)
        stems.add(stem.lower())
    if len(stems) != 1:
        return None
    return max(
        videos,
        key=lambda x: (
            _CONTAINER_PRIORITY.get('.' + str(x.get('name') or '').rsplit('.', 1)[-1].lower(), 0),
            int(x.get('size') or 0) if type(x.get('size')) is int else 0,
        ),
    )


def _wanted_hint_pairs(hints: dict) -> set[tuple[int, int]] | None:
    """hints.wanted_pairs（[[季, 集], ...]）→ {(季, 集)}；没给时为 None，给了但解析不出任何一对时转人工，
    不能静默退化成整包全选。"""
    raw = hints.get('wanted_pairs')
    if raw is None:
        return None
    pairs: set[tuple[int, int]] = set()
    if isinstance(raw, (list, tuple)):
        for entry in raw:
            if isinstance(entry, (list, tuple)) and len(entry) == 2 \
                    and all(type(v) is int and v > 0 for v in entry):
                pairs.add((entry[0], entry[1]))
    if not pairs:
        raise NeedsManual('指定的 wanted_pairs 无效，需人工确认要补的集数')
    return pairs


def _wanted_hint_episodes(hints: dict) -> list[int] | None:
    """hints.wanted_episodes（[集, ...]，季号另行确定）；没给时为 None，给了但无效时转人工。"""
    raw = hints.get('wanted_episodes')
    if raw is None:
        return None
    episodes = [v for v in raw if type(v) is int and v > 0] if isinstance(raw, (list, tuple)) else []
    if not episodes:
        raise NeedsManual('指定的 wanted_episodes 无效，需人工确认要补的集数')
    return episodes


def _select_video_items(video_items: list[dict], parsed, *, stored=(), scope: str = 'share',
                        hints: dict | None = None, tmdb_ns: dict | None = None,
                        upgrade_check: dict[str, int] | None = None) -> dict:
    """确定本次转存的文件。分享清单是集数的事实来源，消息/LLM 给出的集数只作提示。

    返回 ``{'files', 'episodes', 'season', 'pairs'}``：每个文件带自己的季与集，``pairs`` 为
    本次转存的 ``[季, 集]``。消息指定了季时只取该季；没指定而分享跨多季时按文件名中的季号逐季
    转存，此时 ``season`` 为 None、``episodes`` 为各季集号的并集。无法确定时抛 NeedsManual（转存前
    停止），内容全部已入库时抛 AlreadyStored。``stored`` 为已入库的 ``[季, 集]``。
    电影不带季集，``season`` 为 None，``episodes`` 与 ``pairs`` 均为空列表。

    ``hints`` 是 AI 在转人工前给出的方案（见 ``core/assist.py``）或网页端用户显式选定的文件
    （``user_selected=True``）；AI 方案按同一套规则校验，用户显式选定则直接采纳。
    """
    hints = hints or {}
    episodic = is_episodic(parsed, tmdb_ns)
    user_selected = bool(hints.get('user_selected'))
    raw_keep = hints.get('keep_files') if user_selected and isinstance(hints.get('keep_files'), list) else None
    if raw_keep:
        keep_set = {str(n).strip() for n in raw_keep if str(n or '').strip()}
        videos = [x for x in video_items if x.get('name', '') in keep_set]
        if not videos:
            raise NeedsManual('所选保留文件在当前目录中不存在')
    else:
        videos = [x for x in video_items if not is_extra(x.get('name', ''))]
        # 用户显式选定的电影文件即使文件名像花絮也直接采纳（AI 方案仍按花絮规则拒绝）
        chosen_name = hints.get('movie_file')
        if user_selected and chosen_name and not episodic \
                and all(x.get('name', '') != chosen_name for x in videos):
            videos += [x for x in video_items if x.get('name', '') == chosen_name]
        if not videos and not episodic:
            # 原盘、合集的文件名常列出附带内容（如「花絮中字」）：分享里总有正片，按文件名全像花絮时改按大小判断
            videos = [x for x in video_items if type(x.get('size')) is int and x['size'] >= MOVIE_MIN_SIZE]
        if not videos:
            raise NeedsManual('分享内未找到正片视频文件')
    names = {x.get('name', '') for x in videos}
    for name in [*hints.get('episodes', {}), *hints.get('drop', []), *filter(None, [hints.get('movie_file')])]:
        if name not in names:
            raise NeedsManual(f'方案引用了分享里没有的正片文件：{name}')
    if not episodic:
        chosen = hints.get('movie_file') or None
        # 用户显式选定（movie_file / keep_files）绕过大小过滤：合集里选定的正片可能远小于
        # 最大文件（如整蛊专家 2-3GB 对 30GB 最大文件），按比例过滤会把选定的片误杀成花絮，
        # 甚至只剩最大文件时静默选错片。AI 方案（非 user_selected）保持原过滤与校验。
        if not (user_selected and (chosen or raw_keep)):
            sizes = [x.get('size') for x in videos]
            if all(type(size) is int and size > 0 for size in sizes):
                largest = max(sizes)
                videos = [x for x in videos if x['size'] >= largest * MOVIE_EXTRA_RATIO]
        if chosen:
            # 有 chosen 时最终选中的必须就是 chosen：被大小过滤掉、或过滤后只剩别的片，
            # 都明确转人工，绝不静默返回另一部片。
            picked = [x for x in videos if x.get('name') == chosen]
            if not picked:
                raise NeedsManual(f'方案选择的「{chosen}」不是正片候选（可能已被大小过滤），需人工确认')
            if not user_selected:
                problem = _movie_choice_problem(videos, chosen, parsed)
                if problem:
                    raise NeedsManual(problem)
            videos = picked
        elif raw_keep:
            pass  # 用户显式保留的文件原样保留（含小文件），不再按候选数转人工
        elif len(videos) > 1:
            same_stem_best = _pick_same_stem_container(videos)
            if same_stem_best is not None:
                videos = [same_stem_best]
            else:
                names = '、'.join(x.get('name', '') for x in videos[:5])
                raise NeedsManual(f'电影分享包含 {len(videos)} 个正片候选，需人工选择：{names}')
        return {'files': videos, 'episodes': [], 'season': None, 'pairs': []}

    detected: list[tuple[dict, list[tuple[int | None, int]], bool]] = []
    for x in videos:
        name = x.get('name', '')
        multi, has_unparsed = parse_episodes_in_filename(name)
        if has_unparsed:
            raise NeedsManual(f'文件名包含未能完整解析的季集标记「{name}」，需人工确认')
        if len(multi) > 1:
            detected.append((x, multi, True))
            continue
        file_season, ep = episode_of(name)
        if name in hints.get('episodes', {}):
            hint_season, hint_ep = hints['episodes'][name]
            if ep is not None and ep != hint_ep:
                raise NeedsManual(f'方案的集号与文件名不一致：{name}')
            if None not in (file_season, hint_season) and file_season != hint_season:
                raise NeedsManual(f'方案的季号与文件名不一致：{name}')
            file_season = file_season if file_season is not None else hint_season
            ep = hint_ep
        detected.append((x, [(file_season, ep)] if ep is not None else [], False))
    unknown = [x.get('name', '') for x, ps, _ in detected if not ps]
    if unknown:
        raise NeedsManual(f'无法从文件名识别集号：{"、".join(unknown[:5])}')
    marked = {s for _, ps, _ in detected for s, _ in ps if s is not None}
    chosen = hints.get('season') if hints.get('season') in marked else None
    # 补集指定集数：wanted_pairs 优先，wanted_episodes 配 parsed.season / 分享唯一季（见下方解析）
    wanted_hint = _wanted_hint_pairs(hints)
    wanted_episodes = None if wanted_hint is not None else _wanted_hint_episodes(hints)
    wanted_seasons = {s for s, _ in wanted_hint} if wanted_hint else set()
    # 季号错位自动校正：消息标的季在分享里一集都没有、实际文件季号明确时，以文件为准
    # （发布名标 S01 实际装 S03 这类整包错位）；指定补集 wanted 时不校正，缺集仍转人工。
    declared_season = parsed.season
    season_corrected = None
    if (declared_season is not None and marked and declared_season not in marked
            and not wanted_hint and not wanted_episodes and chosen is None):
        season_corrected = {'from': declared_season, 'to': sorted(marked)}
        declared_season = next(iter(marked)) if len(marked) == 1 else None
    # wanted_pairs 跨季、或与消息季号不一致时按多季分组，否则仍走单季（wanted 唯一季也可定季）
    cross_season_wanted = bool(wanted_hint) and (
        len(wanted_seasons) > 1
        or (declared_season is not None and wanted_seasons != {declared_season}))
    groups: dict[tuple[int, int], list[dict]] = {}
    multi_items: list[tuple[dict, list[tuple[int, int]]]] = []
    if not cross_season_wanted and (declared_season is not None or len(marked) <= 1 or chosen is not None
                                    or len(wanted_seasons) == 1):
        # 单季：消息指定的季、分享里唯一的季、AI 按消息选出的那一季，或 wanted 指定的唯一季；
        # 文件名不带季号的视为该季
        season = declared_season if declared_season is not None else (
            chosen if chosen is not None else (
                next(iter(wanted_seasons)) if len(wanted_seasons) == 1
                else (next(iter(marked)) if marked else 1)))
        for item, ps, is_multi in detected:
            matched_ps = [(season, ep) for s, ep in ps if s in (None, season)]
            if not matched_ps:
                continue
            if is_multi:
                multi_items.append((item, matched_ps))
            else:
                groups.setdefault(matched_ps[0], []).append(item)
    else:
        # 跨多季的合集：按文件名中的季号逐季转存；不带季号的文件无法判断属于哪一季
        # （wanted_pairs / 消息已给出唯一季时，不带季号的按该季算）
        bare_season = declared_season if declared_season is not None else (
            next(iter(wanted_seasons)) if len(wanted_seasons) == 1 else None)
        bare = [item.get('name', '') for item, ps, _ in detected if any(s is None for s, _ in ps)]
        if bare and bare_season is None:
            raise NeedsManual(f'分享包含多季 {sorted(marked)}，但有文件名不带季号：{"、".join(bare[:5])}')
        if scope == 'message' and parsed.episodes and not wanted_hint:
            raise NeedsManual(f'分享包含多季 {sorted(marked)}，消息只写了集数，需先指定季号')
        season = None
        for item, ps, is_multi in detected:
            resolved_ps = [(int(s) if s is not None else bare_season, ep) for s, ep in ps]
            if is_multi:
                multi_items.append((item, resolved_ps))
            else:
                groups.setdefault(resolved_ps[0], []).append(item)
    all_pairs = set(groups) | {pair for _, ps in multi_items for pair in ps}
    if not all_pairs:
        raise NeedsManual(f'分享内没有第 {season} 季的视频')
    if wanted_episodes is not None:
        # wanted_episodes 的季号：消息指定的季、单季分组的季，或分享里唯一的季；定不下来转人工
        wanted_season = declared_season if declared_season is not None else (
            season if season is not None else (next(iter(marked)) if len(marked) == 1 else None))
        if wanted_season is None:
            raise NeedsManual(f'分享包含多季 {sorted(marked)}，wanted_episodes 未指定季号，需人工确认')
        wanted_hint = {(wanted_season, ep) for ep in wanted_episodes}
    if wanted_hint:
        missing_wanted = sorted(wanted_hint - all_pairs)
        if missing_wanted:
            raise NeedsManual('分享内未找到要补的集数：'
                              + '、'.join(f'第 {s} 季第 {ep} 集' for s, ep in missing_wanted))
    target_pairs: set[tuple[int, int]] | None = None
    if scope == 'message' and parsed.episodes:
        if season is not None:
            target_pairs = {(season, ep) for ep in parsed.episodes}
        else:  # 跨季时消息集数按 wanted 涉及的季展开，与 wanted 取交集
            target_pairs = {(s, ep) for s in wanted_seasons for ep in parsed.episodes}
        missing = set(parsed.episodes) - {ep for _, ep in all_pairs}
        if missing:
            raise NeedsManual(f'分享内未找到消息声明的集数 {sorted(missing)}')
    # 本次选择范围：wanted 与消息范围（target_pairs）共存时取交集；只有其一时用其一
    scope_pairs = wanted_hint
    if target_pairs is not None:
        scope_pairs = target_pairs if scope_pairs is None else scope_pairs & target_pairs
        if wanted_hint and not scope_pairs:
            raise NeedsManual('要补的集数与消息声明的集数没有交集，需人工确认')
    if scope_pairs is not None:
        groups = {pair: items for pair, items in groups.items() if pair in scope_pairs}
        multi_items = [(item, ps) for item, ps in multi_items if set(ps) & scope_pairs]
    # 单文件多集（S01E01-E02 合并文件）：季集明确、同季连续、不与单集文件重叠时自动接收，
    # 整理命名写 S01E01-E02，Jellyfin 按多集识别；部分已入库或洗版合并文件仍转人工，
    # 避免覆盖已入库集或把合并文件当单集洗版。
    stored_set = {(int(s), int(ep)) for s, ep in stored}
    accepted_multi: list[tuple[dict, list[tuple[int, int]]]] = []
    for item, ps in multi_items:
        relevant = [p for p in ps if scope_pairs is None or p in scope_pairs]
        if not relevant:
            continue
        if relevant != ps:
            # 选择范围只覆盖合并文件的一部分集：整文件接收会藏掉范围外集数，转人工
            span = pairs_text(ps, with_season=True)
            raise NeedsManual(f'单文件多集「{item.get("name", "")}」（覆盖 {span}）超出本次选择范围，需人工确认')
        seasons_in = {s for s, _ in relevant}
        eps_in = sorted(ep for _, ep in relevant)
        contiguous = eps_in == list(range(eps_in[0], eps_in[-1] + 1))
        if len(seasons_in) != 1 or not contiguous or set(relevant) & set(groups):
            span = pairs_text(ps, with_season=True)
            raise NeedsManual(f'分享内存在单文件多集「{item.get("name", "")}」（覆盖 {span}），需人工确认')
        already = [p for p in relevant if p in stored_set]
        if already and len(already) < len(relevant) and not (user_selected and wanted_hint):
            span = pairs_text(ps, with_season=True)
            raise NeedsManual(f'单文件多集「{item.get("name", "")}」（覆盖 {span}）部分集已入库，需人工确认')
        if already and upgrade_check and not (user_selected and wanted_hint):
            upgradable = [
                p for p in relevant
                if (base_r := int(upgrade_check.get(f'{p[0]}:{p[1]}') or 0)) > 0
                and file_resolution_rank(item) > base_r
            ]
            if upgradable:
                span = pairs_text(ps, with_season=True)
                raise NeedsManual(f'单文件多集「{item.get("name", "")}」（覆盖 {span}）疑似洗版，需人工确认')
        accepted_multi.append((item, relevant))
    # 开启剧集洗版时，先对已入库的重叠集按实际文件清晰度检查是否可升级，再执行普通去重；
    # 用户已显式指定补集（user_selected + wanted）即已确认洗版，不再拦下复核
    if upgrade_check and not (user_selected and wanted_hint):
        upgrade_hits: list[tuple[int, int]] = []
        up_file_ranks: dict[str, int] = {}
        for pair in sorted(set(groups) & stored_set):
            base_r = int(upgrade_check.get(f'{pair[0]}:{pair[1]}') or 0)
            if base_r <= 0:
                continue
            best_r = max((file_resolution_rank(x) for x in groups[pair]), default=0)
            if best_r > base_r:
                upgrade_hits.append(pair)
                up_file_ranks[f'{pair[0]}:{pair[1]}'] = best_r
        if upgrade_hits:
            all_single = sorted(groups)
            share_pair_ranks = {
                f'{s}:{e}': max((file_resolution_rank(x) for x in groups[(s, e)]), default=0)
                for s, e in all_single
            }
            missing_after_stored = sorted(set(groups) - stored_set)
            raise UpgradeReview(
                '准备阶段发现已入库集存在更高画质文件，需人工确认洗版',
                upgrade_pairs=upgrade_hits,
                file_ranks=up_file_ranks,
                share_pairs=[[s, e] for s, e in all_single],
                share_pair_ranks=share_pair_ranks,
                missing_pairs=missing_after_stored,
            )
    # wanted 指定时只选 wanted 集：user_selected 时已入库不拦截（洗版），否则仍减已入库
    multi_pairs = {p for _, ps in accepted_multi for p in ps}
    if wanted_hint and user_selected:
        wanted = sorted(set(groups) | multi_pairs)
    else:
        wanted = sorted((set(groups) | multi_pairs) - stored_set)
    if not wanted:
        covered = set(groups) | multi_pairs
        raise AlreadyStored(f'分享内第 {season} 季的 {len(covered)} 集均已入库' if season is not None
                            else f'分享内 {len({s for s, _ in covered})} 季共 {len(covered)} 集均已入库')
    dropped = set(hints.get('drop', []))
    by_pair: dict[tuple[int, int], dict] = {}
    for s, ep in [pair for pair in wanted if pair in groups]:
        items = groups[(s, ep)]
        label = f'第 {ep} 集' if season is not None else f'第 {s} 季第 {ep} 集'
        kept = [x for x in items if x.get('name') not in dropped]
        if not kept:
            raise NeedsManual(f'方案丢弃了{label}的全部文件')
        if len(kept) > 1:
            raise NeedsManual(f'分享内{label}有多个文件，需人工选择')
        rank = resolution_rank(kept[0].get('name'))
        if any(resolution_rank(x.get('name')) > rank for x in items if x is not kept[0]):
            raise NeedsManual(f'方案保留的{label}版本清晰度低于被丢弃的版本')
        by_pair[(s, ep)] = kept[0]
    files = [{**by_pair[pair], 'season': pair[0], 'episode': pair[1]}
             for pair in wanted if pair in by_pair]
    wanted_set = set(wanted)
    for item, ps in accepted_multi:
        kept_ps = [pair for pair in ps if pair in wanted_set]
        if kept_ps:
            files.append({**item, 'season': kept_ps[0][0], 'episode': kept_ps[0][1],
                          'episodes': [ep for _, ep in kept_ps]})
    files.sort(key=lambda f: (f.get('season') or 0, f.get('episode') or 0))
    season, episodes = summarize_pairs(wanted)
    result = {'files': files, 'episodes': episodes, 'season': season,
              'pairs': [list(pair) for pair in wanted]}
    if season_corrected:
        result['season_corrected'] = season_corrected
    return result


def file_record(item: dict) -> dict:
    rec = {'id': str(item['id']), 'name': item.get('name', ''),
           'size': item.get('size'), 'sha1': item.get('sha1') or None,
           'is_dir': bool(item.get('is_directory') or item.get('is_dir'))}
    if item.get('vdi') is not None:
        rec['vdi'] = item['vdi']
    return rec


def describe_share(share_fs, parsed, *, max_dirs: int = DESCRIBE_MAX_DIRS,
                   tmdb_ns: dict | None = None) -> dict[str, Any]:
    """只读描述分享内容，供待审批展示：视频数、总大小、季与集，以及转存时会转人工的原因。

    status：``ok`` 已确定季与集；``issue`` 能读取但转存时需人工（note 为原因）；``unavailable``
    分享失效或访问码错误；``incomplete`` 目录太多未读完。临时错误直接抛出，由调用方稍后重试。
    与转存使用同一套选集规则，但不改识别结果：转存时仍以那时的分享清单为准。
    """
    videos: list[dict] = []
    subtitle_names: list[str] = []
    queue, listed = [(0, 0)], 0
    while queue:
        cid, depth = queue.pop(0)
        if listed >= max_dirs:
            return {'status': 'incomplete', 'videos': len(videos),
                    'note': f'分享内容较多，只读取了前 {max_dirs} 个目录'}
        try:
            entries = list(share_fs.iterdir(cid))
        except Exception as exc:
            detail = next((a.get('error') or a.get('message') for a in getattr(exc, 'args', ())
                           if isinstance(a, dict)), None) or str(exc)
            if listed == 0 and any(word in detail for word in SHARE_GONE):
                return {'status': 'unavailable', 'note': f'分享无法访问：{detail[:60]}'}
            raise
        listed += 1
        for item in entries:
            if item.get('is_directory') or item.get('is_dir'):
                if depth >= 3:
                    return {'status': 'issue', 'videos': len(videos), 'note': '分享目录过深，不能完整核验视频清单'}
                queue.append((item['id'], depth + 1))
            elif is_video(item.get('name', '')):
                videos.append(file_record(item))
            elif is_subtitle(item.get('name', '')):
                subtitle_names.append(item.get('name', ''))
    described = _describe_videos(videos, parsed, tmdb_ns=tmdb_ns)
    if subtitle_names:
        # 分享里带外挂字幕文件是实测证据：审片卡据此标字幕状态，不靠发布名猜
        described['external_subtitles'] = {
            'count': len(subtitle_names),
            'langs': release.external_subtitle_langs(subtitle_names),
        }
    return described


def _describe_videos(videos: list[dict], parsed, *, tmdb_ns: dict | None = None) -> dict[str, Any]:
    """视频清单 → 视频数、总大小、季与集及逐集清晰度（与转存同一套选集规则），选不出时 status 为 issue。"""
    result: dict[str, Any] = {'status': 'ok', 'videos': len(videos),
                              'size': sum(x['size'] for x in videos if type(x.get('size')) is int)}
    try:
        selection = _select_video_items(videos, parsed, scope='share', tmdb_ns=tmdb_ns)
        result.update(season=selection['season'], episodes=selection['episodes'], pairs=selection['pairs'])
        if selection['pairs']:
            result['pair_ranks'] = {
                f"{f['season']}:{ep}": file_resolution_rank(f)
                for f in selection['files'] if type(f.get('season')) is int
                for ep in (f.get('episodes') or [f.get('episode')])
                if type(ep) is int
            }
            if selection.get('season_corrected'):
                result['season_corrected'] = selection['season_corrected']
    except NeedsManual as exc:
        result.update(status='issue', note=str(exc))
    return result


def share_root_facts(entries: list[dict], complete: bool) -> dict[str, Any]:
    """消息没写版本信息时卡片按分享根目录里的视频补：分辨率（文件名，没写时用 115 识别的清晰度）、
    片源等（文件名），以及根目录列全时这些视频的个数与总大小（与这次要转存的对得上时卡片才用）。
    - 根目录只有预告/花絮而没有正片时，不提取预告片清晰度/版本，避免预告污染正片去重；
    - 根目录包含子目录时标记 ``has_dirs=True``，表明根目录视频数不代表整份分享的全部视频。"""
    has_dirs = any(
        e.get('is_dir') or e.get('is_directory')
        or (e.get('size') is None and not is_video(e.get('name', '')) and '.' not in (e.get('name') or ''))
        for e in entries
    )
    videos = [
        entry for entry in entries
        if not entry.get('is_dir') and not entry.get('is_directory') and is_video(entry['name'])
    ]
    if not videos:
        return {}
    main_videos = [v for v in videos if not is_extra(v['name'])]
    if not main_videos:
        return {}
    out: dict[str, Any] = {}
    resolution = next(filter(None, (resolution_label(v['name']) for v in main_videos)), None) or next(
        filter(None, (VDI_RESOLUTION.get(v['vdi']) for v in main_videos)), None)
    if resolution:
        out['resolution'] = resolution
    merged = release.merge(*(release.from_text(v['name']) for v in main_videos))
    info = {key: value for key, value in merged.items() if value}
    if info:
        out['release'] = info
    subtitle_names = [e['name'] for e in entries
                      if not e.get('is_dir') and not e.get('is_directory') and is_subtitle(e.get('name', ''))]
    if subtitle_names:
        out['external_subtitles'] = {'count': len(subtitle_names),
                                     'langs': release.external_subtitle_langs(subtitle_names)}
    if complete and all(v['size'] is not None for v in videos):
        root_info: dict[str, Any] = {'videos': len(videos), 'size': sum(v['size'] for v in videos)}
        if has_dirs:
            root_info['has_dirs'] = True
        out['root'] = root_info
    return out


def ed2k_listing(parsed) -> list[dict]:
    """电驴链接 → 与分享清单同样的文件记录（id 是链接的哈希，url 是链接本身），只留视频。"""
    return [{'id': item['hash'], 'name': item['name'], 'size': item['size'], 'sha1': None, 'is_dir': False,
             'url': item['url']} for item in parsed.ed2k if is_video(item['name'])]


def describe_ed2k(parsed, *, tmdb_ns: dict | None = None) -> dict[str, Any]:
    """电驴链接的文件名与大小就写在链接里：不访问 115，按与分享同样的规则得出季、集、大小与版本信息。"""
    videos = ed2k_listing(parsed)
    if not videos:
        return {'status': 'issue', 'videos': 0, 'note': '电驴链接里没有视频文件', 'kind': 'ed2k'}
    entries = [{'name': v['name'], 'size': v['size'], 'vdi': None} for v in videos]
    return {**_describe_videos(videos, parsed, tmdb_ns=tmdb_ns), **share_root_facts(entries, True), 'kind': 'ed2k'}


def magnet_listing(parsed) -> list[dict]:
    """磁力链接 → 云下载任务记录（id 是 40 位小写 BTIH，url 是规范化磁力链接），确保名称非空且不重名。"""
    seen: set[str] = set()
    items: list[dict] = []
    for item in parsed.magnet:
        digest = item['hash']
        base = (item.get('name') or '').strip() or f'magnet-{digest[:12]}'
        name = base
        if name in seen:
            name = f'{base} ({digest[:8]})'
        seen.add(name)
        items.append({'id': digest, 'name': name, 'size': item.get('size'), 'sha1': None,
                      'is_dir': False, 'url': item['url']})
    return items


def describe_magnet(parsed, *, tmdb_ns: dict | None = None) -> dict[str, Any]:
    """磁力链接在 115 下载前不含文件列表：不访问 115，尽可能从 dn/xl 补出清晰度、片源与大小提示。"""
    if not parsed.magnet:
        return {'status': 'issue', 'videos': 0, 'note': '消息里没有有效的磁力链接', 'kind': 'magnet'}
    names = [item['name'] for item in parsed.magnet if item.get('name')]
    out: dict[str, Any] = {'status': 'available', 'videos': len(parsed.magnet), 'kind': 'magnet'}
    resolution = next(filter(None, (resolution_label(name) for name in names)), None)
    if resolution:
        out['resolution'] = resolution
    if names:
        info = {key: value for key, value in release.merge(*(release.from_text(n) for n in names)).items() if value}
        if info:
            out['release'] = info
    sizes = [item.get('size') for item in parsed.magnet]
    if sizes and all(type(size) is int and size > 0 for size in sizes):
        out['size'] = sum(sizes)
    return out


def _landing_progress(expected: list[dict], actual: list[dict]) -> dict | None:
    """暂存目录里的文件都能和清单对上（名称、大小、可用 SHA1），只是少了几个时，返回
    ``{"landed": 已到的文件（按清单顺序）, "missing": 缺少的文件名}``；有对不上的文件或目录时返回 None。"""
    by_name = {x['name']: x for x in expected}
    if not actual or len(by_name) != len(expected) or any(x['is_dir'] for x in actual) \
            or len({x['name'] for x in actual}) != len(actual):
        return None
    for landed in actual:
        source = by_name.get(landed['name'])
        if not source or source['size'] != landed['size'] or (
                source.get('sha1') and source['sha1'].upper() != (landed.get('sha1') or '').upper()):
            return None
    arrived = {x['name']: x for x in actual}
    return {'landed': [arrived[x['name']] for x in expected if x['name'] in arrived],
            'missing': [x['name'] for x in expected if x['name'] not in arrived]}


def verified_files(expected: list[dict], actual: list[dict]) -> list[dict]:
    """独占目录中必须恰好出现清单全部文件，数量、名称、大小和可用 SHA1 一致。

    只到了一部分（到的都对得上）时，异常带上 ``partial``（已到几个、缺哪些），管理台据此提供
    「按已到的文件继续」。
    """
    progress = _landing_progress(expected, actual) if len(actual) < len(expected) else None
    if progress and progress['missing']:
        missing = progress['missing']
        error = TransferUncertain(f'暂存目录已到 {len(actual)}/{len(expected)} 个文件，还差 {len(missing)} 个：'
                                  f'{"、".join(missing[:2])}{" 等" if len(missing) > 2 else ""}，请核验')
        error.partial = {'landed': len(actual), 'expected': len(expected), 'missing': missing}
        raise error
    if not expected or len(expected) != len(actual) or any(x['is_dir'] for x in actual):
        dirs = sum(x['is_dir'] for x in actual)
        raise TransferUncertain(f'暂存目录有 {len(actual)} 项{f"（含 {dirs} 个目录）" if dirs else ""}，'
                                f'与转存清单的 {len(expected)} 个文件不一致，请核验')
    if len({x['name'] for x in expected}) != len(expected):
        raise TransferUncertain('转存清单存在重名文件，无法确定对应关系')
    by_name = {x['name']: x for x in actual}
    if len(by_name) != len(actual):
        raise TransferUncertain('暂存目录存在重名文件，请核验')
    for source in expected:
        landed = by_name.get(source['name'])
        if not landed or landed['size'] != source['size']:
            raise TransferUncertain('落地文件名称或大小与清单不一致，请核验')
        if source.get('sha1') and source['sha1'].upper() != (landed.get('sha1') or '').upper():
            raise TransferUncertain('落地文件 SHA1 与清单不一致，请核验')
    return [by_name[x['name']] for x in expected]


class ShareStorage(ai.UsesAI):  # 转人工前的 AI 兜底
    """按分享清单选定转存文件（与具体网盘无关）：规则无法确定时先让 AI 给方案，方案经同一套规则校验。"""

    @staticmethod
    def _select(ctx: PipelineContext, listing: list[dict], hints: dict | None = None) -> dict:
        return _select_video_items(listing, ctx.parsed,
                                   stored=ctx.ns('storage').get('stored_episodes') or [],
                                   scope=ctx.source_rule.get('episodes_from', 'share'),
                                   hints=hints, tmdb_ns=ctx.meta.get('tmdb'),
                                   upgrade_check=ctx.ns('storage').get('upgrade_check'))

    async def select(self, ctx: PipelineContext, listing: list[dict]) -> dict:
        """按规则确定转存文件；有用户显式 selection_hints 时直接按用户选择校验，否则规则无法确定时再由 AI 辅助。"""
        user_hints = ctx.ns('storage').get('selection_hints')
        if isinstance(user_hints, dict) and user_hints:
            return self._select(ctx, listing, user_hints)
        try:
            return self._select(ctx, listing)
        except NeedsManual as exc:
            if self._client is None or not runtime.get('ai.assist', True):
                raise
            problem = str(exc)
        record = ctx.ns('assist')
        record.clear()
        record['problem'] = problem
        try:
            proposal = await assist.propose_selection(self._client, self._model, ctx, listing, problem)
        except ai.AIError as err:
            record['error'] = err.category
            ctx.log(f'AI 未能给出转存方案（{err.category}），转人工')
            raise NeedsManual(problem) from None
        record['proposal'] = assist.describe(proposal)
        try:
            selection = self._select(ctx, listing, proposal)
        except NeedsManual as again:
            record.update(accepted=False, rejected=str(again))
            ctx.log(f'AI 方案未通过规则校验：{again}')
            raise NeedsManual(f'{problem}（AI 方案未通过校验：{again}）') from None
        record['accepted'] = True
        ctx.log(f'规则无法确定转存文件（{problem}），AI 方案已通过校验：{proposal["reason"]}')
        return selection

    @staticmethod
    def _receipt(manifest: dict, landed: list[dict], **extra) -> dict[str, Any]:
        return {'to_cid': manifest['to_cid'], 'staging_cid': manifest['staging_cid'],
                'requested': len(manifest['files']), 'landed': landed,
                'saved_files': [x['name'] for x in landed], 'verified': True,
                'storage_verified': True, **extra}

    def _full_receipt(self, manifest: dict, staged: list[dict]) -> dict[str, Any]:
        """暂存目录里的文件（file_record 结构）恰好是清单的全部文件时出回执，否则抛 TransferUncertain。"""
        return self._receipt(manifest, verified_files(manifest['files'], staged))

    def _partial_receipt(self, manifest: dict, staged: list[dict]) -> dict[str, Any]:
        """人工选了「按已到的文件继续」：暂存目录里的文件都与清单对得上就按这些文件出回执，
        回执的 missing 是没到的文件名（都到了时为空）；有对不上的文件或目录时抛 TransferUncertain。"""
        progress = _landing_progress(manifest['files'], staged)
        if not progress:
            raise TransferUncertain('暂存目录里的文件与转存清单对不上，不能按已到的文件继续，请核验')
        return {**self._receipt(manifest, progress['landed']), 'missing': progress['missing']}


def drive_entry(item: dict) -> dict[str, Any]:
    """网盘目录项 → 整理用的统一结构：id（int）、name、is_dir、size、sha1、parent_id。"""
    return {'id': int(item['id']), 'name': item.get('name', ''),
            'is_dir': bool(item.get('is_directory') or item.get('is_dir')), 'size': item.get('size'),
            'sha1': item.get('sha1') or None, 'parent_id': int(item.get('parent_id') or 0)}
