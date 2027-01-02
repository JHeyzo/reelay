"""确定性的规则识别：通用规则、来源自己的识别规则、115 链接提取与预过滤。

规则识别（RegexParser）、AI 识别的参考结果（rule_hint）、AI 不可用时的兜底、管理台的识别规则试跑都用这里。

每个来源可在 ``sources[].parse_rules`` 里为下列字段各写一条正则（多行模式，``^``/``$`` 匹配每行首尾），
没写或在某条消息上没匹配到的字段沿用通用规则（``regex_fields``）：

- title / year / season / resolution / size：取第一处匹配的第一个捕获组，没有捕获组时取整个匹配；
- episodes：在正文里逐处匹配并合并。这处匹配用上了命名组 ``end`` 时是区间（有 ``start`` 时从 start 起，
  没有时从 1 起，如「更新至 10 集」表示前 10 集都在），否则取第一个匹配到的捕获组为单集；
  可以用 ``|`` 写几种写法，如 ``S\\d+E(\\d+)|第(?P<start>\\d+)-(?P<end>\\d+)集``。

配置示例::

    sources:
      - bot: "@resource_bot"
        parser: regex
        parse_rules:
          title: '^名称：(.+?)\\s*(?:\\(\\d{4}\\))?$'
          episodes: 'S\\d+E(\\d+)'
"""
from __future__ import annotations

import base64
import functools
import html
import re
import urllib.parse
from typing import Any

from . import link_text
from .media import CN_NUMBER, RESOLUTION_TOKEN, resolution_name, season_of, seasons_of

FIELDS = ("title", "year", "season", "episodes", "resolution", "size")
LABELS = {"title": "片名", "year": "年份", "season": "季", "episodes": "集", "resolution": "分辨率", "size": "大小"}
PATTERN_LIMIT = 500
MAX_EPISODE = 2000


def validate(rules: Any, label: str = "parse_rules") -> None:
    if not isinstance(rules, dict):
        raise ValueError(f"{label} 必须是对象")
    for field, pattern in rules.items():
        if field not in FIELDS:
            raise ValueError(f"{label} 只能包含 {'、'.join(FIELDS)}")
        if type(pattern) is not str or not pattern.strip() or len(pattern) > PATTERN_LIMIT:
            raise ValueError(f"{label}.{field} 必须是不超过 {PATTERN_LIMIT} 字的非空正则")
        try:
            compiled = re.compile(pattern, re.M)
        except re.error as exc:
            raise ValueError(f"{label}.{field}（{LABELS[field]}）不是有效的正则：{exc}") from None
        if field == "episodes" and not compiled.groups:
            raise ValueError(f"{label}.episodes 需要捕获组：单集用一个捕获组，区间用命名组 start 与 end")
        if field == "episodes" and "start" in compiled.groupindex and "end" not in compiled.groupindex:
            raise ValueError(f"{label}.episodes 有命名组 start 时也要有 end")


@functools.lru_cache(maxsize=256)
def _compile(pattern: str) -> re.Pattern:
    return re.compile(pattern, re.M)


def _overlaps(match: re.Match, group: str | int, spans: list[tuple[int, int]]) -> bool:
    start, end = match.span(group)
    return any(start < right and left < end for left, right in spans)


def _number(value: str) -> int | None:
    digits = re.sub(r"\D", "", value or "")
    return int(digits) if digits and len(digits) <= 6 else None


def _episodes(pattern: re.Pattern, text: str, spans: list[tuple[int, int]]) -> list[int]:
    found: set[int] = set()
    named = pattern.groupindex
    for match in pattern.finditer(text):
        if any(_overlaps(match, index, spans) for index in range(1, pattern.groups + 1)):
            continue
        end = _number(match.group("end") or "") if "end" in named else None
        if end:
            if "start" in named:  # 有 start 组却没取到（区间写法只出现了一个数字）时只算这一集
                start = _number(match.group("start") or "") or end
            else:
                start = 1
            if start <= end <= MAX_EPISODE:
                found.update(range(start, end + 1))
            continue
        # 几种写法用 | 连起来时，这处匹配用的是哪个分支，就取那个分支里的捕获组
        ep = next((_number(value) for value in match.groups() if value), None)
        if ep and ep <= MAX_EPISODE:
            found.add(ep)
    return sorted(found)


def extract(rules: dict | None, text: str) -> dict[str, Any]:
    """按来源规则从正文提取字段；只返回匹配到的字段（值已转成 ParsedResource 的类型）。"""
    out: dict[str, Any] = {}
    if not rules:
        return out
    spans = link_text.sensitive_spans(text)
    codes = link_text.credentials(text) if spans else ()
    for field in FIELDS:
        pattern = rules.get(field)
        if not pattern:
            continue
        try:
            compiled = _compile(pattern)
        except re.error:
            continue  # 配置校验会拦下，这里只防手改文件
        if field == "episodes":
            episodes = _episodes(compiled, text, spans)
            if episodes:
                out[field] = episodes
            continue
        group = 1 if compiled.groups else 0
        for match in compiled.finditer(text):
            if _overlaps(match, group, spans):
                continue
            value = " ".join((match[group] or "").split()).strip(" -·•|:：（(")
            if link_text.mask_credentials(value, codes) != value:
                continue
            if field in ("year", "season"):
                number = _number(value)
                if number is not None and (field == "season" or 1900 <= number <= 2100):
                    out[field] = number
            elif value:
                out[field] = value[:200]
            break
    return out


# --------------------------------------------------------------------------- #
# 115 链接解析（确定性代码：AI 抽候选，这里较真）
# --------------------------------------------------------------------------- #
def parse_115_url(text: str, urls: list[str]) -> tuple[str | None, str | None, str | None]:
    """从超链接与正文取第一条 115 分享；只从同分享的 URL 或独立文本取访问码。"""
    matches = (item for content in (*urls, text) for item in link_text.shares(content))
    first = next(matches, None)
    if first is None:
        return None, None, None
    url, share, password = first
    if not password:
        password = next((code for _, other, code in matches if other == share and code), None)
    return url, share, password or link_text.access_code(text)


# 电驴链接：ed2k://|file|文件名|字节数|MD4 哈希|（后面可带 h=、来源等，忽略）
_ED2K_RE = re.compile(r"ed2k://\|file\|([^|\r\n]+)\|(\d{1,15})\|([0-9A-Fa-f]{32})\|")
ED2K_LIMIT = 200  # 一条消息最多认多少个电驴链接


def parse_ed2k(text: str, urls: list[str]) -> list[dict[str, Any]]:
    """从正文、超链接与按钮里提取电驴链接：``{name, size, hash, url}``，按哈希去重，顺序与消息里一致。

    文件名、大小与哈希都写在链接里，不用访问网络就能据此选集、核对落地的文件。
    """
    found: dict[str, dict[str, Any]] = {}
    for content in [text, *urls]:
        for m in _ED2K_RE.finditer(content or ""):
            digest = m.group(3).lower()
            if digest not in found and len(found) < ED2K_LIMIT:
                name = urllib.parse.unquote(m.group(1)).strip()
                found[digest] = {"name": name, "size": int(m.group(2)), "hash": digest,
                                 "url": f"ed2k://|file|{m.group(1)}|{m.group(2)}|{digest}|/"}
    return [item for item in found.values() if item["name"]]


# 磁力链接：magnet:?xt=urn:btih:<40 位十六进制或 32 位 Base32 哈希>（支持 dn/xl/tr 参数，参数顺序不限）
_MAGNET_RE = re.compile(r"magnet:\?[^\s\"'<>，。；！？、】》）]+", re.I)
_BTIH_HEX_RE = re.compile(r"^[0-9A-Fa-f]{40}$")
_BTIH_B32_RE = re.compile(r"^[A-Za-z2-7]{32}$")
MAGNET_LIMIT = 200  # 一条消息最多认多少个磁力链接
_MAGNET_URL_LIMIT = 2000


def _strip_magnet_tail(raw: str) -> str:
    """去掉消息正文中紧贴在磁力链接末尾的标点与未配对括号。"""
    value = raw.rstrip(".,;!?")
    while value and value[-1] in ")]":
        opener = "(" if value[-1] == ")" else "["
        if value.count(value[-1]) > value.count(opener):
            value = value[:-1].rstrip(".,;!?")
        else:
            break
    return value


def _normalize_btih(value: str) -> str | None:
    """把 BTIH（40 位十六进制或 32 位 Base32）统一转成 40 位小写十六进制；不合法返回 None。"""
    token = (value or "").strip()
    if _BTIH_HEX_RE.fullmatch(token):
        return token.lower()
    if _BTIH_B32_RE.fullmatch(token):
        try:
            return base64.b32decode(token.upper(), casefold=False).hex()
        except Exception:
            return None
    return None


def parse_magnet(text: str, urls: list[str]) -> list[dict[str, Any]]:
    """从正文、超链接与按钮里提取磁力链接：``{name, size, hash, url}``，按 40 位小写 BTIH 去重。

    支持 40 位十六进制与 32 位 Base32 哈希，规范化后统一输出 ``xt=urn:btih:<40位小写hex>``，
    与 115 云下载返回的 ``info_hash`` 保持一致；截断或缺少合法 BTIH 的链接会被忽略。
    """
    found: dict[str, dict[str, Any]] = {}
    for content in [text, *urls]:
        for match in _MAGNET_RE.finditer(content or ""):
            raw = html.unescape(_strip_magnet_tail(match.group(0)))
            _, _, query = raw.partition("?")
            if not query:
                continue
            params = urllib.parse.parse_qsl(query, keep_blank_values=False)
            digest: str | None = None
            name = ""
            size: int | None = None
            extras: list[tuple[str, str]] = []
            for key, val in params:
                lower = key.lower()
                if lower == "xt":
                    if val.lower().startswith("urn:btih:"):
                        candidate = _normalize_btih(val[9:])
                        if candidate and digest is None:
                            digest = candidate
                        continue
                    extras.append((lower, val))
                elif lower == "dn":
                    if not name:
                        name = urllib.parse.unquote_plus(val).strip()[:255]
                    extras.append((lower, val))
                elif lower == "xl":
                    if size is None and val.isdecimal() and len(val) <= 15:
                        size = int(val)
                    extras.append((lower, val))
                elif lower in ("tr", "ws", "as", "xs", "kt", "mt"):
                    extras.append((lower, val))
            if not digest or digest in found or len(found) >= MAGNET_LIMIT:
                continue
            canonical = f"magnet:?xt=urn:btih:{digest}"
            for key, val in extras:
                part = "&" + urllib.parse.urlencode([(key, val)], safe=":/")
                if len(canonical) + len(part) <= _MAGNET_URL_LIMIT:
                    canonical += part
            found[digest] = {"name": name, "size": size, "hash": digest, "url": canonical}
    return list(found.values())


# --------------------------------------------------------------------------- #
# 规则解析（兜底 / 降级）
# --------------------------------------------------------------------------- #
# 只在同一行内匹配：「年份：2023」下一行的「集数：…」不能拼成「2023 集」
_SP = r"[ \t]*"
_RANGE = rf"{_SP}[-~～到至]{_SP}"
_YEAR_RE = re.compile(r"[(（]((?:19|20)\d{2})[)）]|年份" + _SP + r"[:：]" + _SP + r"((?:19|20)\d{2})")
_BARE_YEAR_RE = re.compile(r"(?<![\d.])((?:19|20)\d{2})(?![\d.]|[pPiIkK])")
# 点分文件名中的年份，后面需是季集、清晰度或常见版本标记，避免把普通小数当作年份。
_FILE_YEAR_RE = re.compile(
    rf"[._]((?:19|20)\d{{2}})(?=[._-](?:{RESOLUTION_TOKEN}|s\d{{1,2}}(?:ep?\d{{1,4}})?|ep?\d{{1,4}}"
    rf"|web[._-]?(?:dl|rip)|blu[._-]?ray|remux|hdtv|dvdrip|hevc|[hx]26[45])(?:$|[^a-z0-9]))", re.I)
# 「更新至第 8 集」「全 36 集」「共 12 集」「12 集全」：从第 1 集到这一集
_UPTO_RE = re.compile(rf"(?:更新至|更至|更新到|更到){_SP}第?{_SP}(\d{{1,4}})|(?:全|共){_SP}(\d{{1,4}}){_SP}[集话話]"
                      rf"|(\d{{1,4}}){_SP}[集话話]全")
# 写明的集与区间：S01E05、S01E01-E05、S01E01-05、E05、E001-100、EP01-EP03、第 5 集、第 1-3 集
_EPISODES_RE = re.compile(
    rf"(?i)(?<![0-9])S\d{{1,2}}[ \t._-]*EP?(\d{{1,4}})(?:{_RANGE}(?:S\d{{1,2}})?(?:EP?)?(\d{{1,4}})(?![0-9a-z]|(?:\.\d(?!\d))))?(?!\d)"
    rf"|第{_SP}(\d{{1,4}})(?:{_RANGE}第?{_SP}(\d{{1,4}}))?{_SP}[集话話]"
    rf"|(?<![a-z0-9])EP?(\d{{1,4}})(?:{_RANGE}(?:EP?)?(\d{{1,4}})(?![0-9a-z]|(?:\.\d(?!\d))))?(?![0-9a-z])")
# 剧集的其他写法（只用来判断是剧集，不取集数）：S01、全集、合集
_SERIES_RE = re.compile(rf"(?i)(?<![a-z0-9])S\d{{1,2}}(?![0-9])|全{_SP}\d*{_SP}集|第{_SP}{CN_NUMBER}{_SP}季")
# 「62GB」「15.12 GB」「800 MB」「1.5G」；单独的 K、M 不算（「4K」是清晰度）
_SIZE_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)" + _SP + r"(?:([KMGT])i?B|([GT]))(?![a-zA-Z])", re.I)
# 片名前的字段名：「名称：」「片名：」「资源名称：」「影视：」「电影：」……
_LABEL_RE = re.compile(rf"^(?:(?:资源|影视|影片|电影|剧集|电视剧|动漫|番剧|综艺|纪录片)(?:名称|名字|名)?|名称|片名|剧名|标题){_SP}[:：]{_SP}")
# 第一行里片名在这些标记前结束：年份、季集、更新进度、清晰度、分隔符
_TITLE_END_RE = re.compile(
    rf"(?i)[(（](?:19|20)\d{{2}}[)）]|(?<![\d.])(?:19|20)\d{{2}}(?![\d.]|[pik])|第{_SP}{CN_NUMBER}{_SP}[季集话話]"
    rf"|(?<![a-z0-9])S\d{{1,2}}(?![0-9])|(?<![a-z0-9])EP?\d{{1,4}}(?![0-9a-z])|更新至|更至|更新到|[全共]{_SP}\d+{_SP}集"
    rf"|(?<![a-z0-9])(?:{RESOLUTION_TOKEN})(?![a-z0-9])|[|｜]")
AD_KEYWORDS = ("招商", "广告", "投稿", "点击进群", "更多资源关注", "推广")


def _title_line(text: str) -> str:
    """片名所在的行：写明「名称：」「片名：」「影视：」的行优先，否则第一个不全是话题标签与符号的行；去掉开头的 emoji 与符号。"""
    lines = [re.sub(r"^[^\w【《(（\[]+", "", line).strip() for line in (text or "").splitlines()
             if re.sub(r"#\S+|[^\w]", "", line)]
    return next((line for line in lines if _LABEL_RE.match(line)), lines[0] if lines else "")


def _title(line: str) -> str | None:
    line = _LABEL_RE.sub("", line)
    quoted = re.match(r"^(?:【([^】]+)】|《([^》]+)》)", line)
    if quoted:
        return (quoted.group(1) or quoted.group(2)).strip() or None
    cut = min((match.start() for match in (_TITLE_END_RE.search(line), _FILE_YEAR_RE.search(line)) if match),
              default=len(line))
    title = line[:cut].strip()
    if " " not in title and re.search(r"[._]", title):
        title = re.sub(r"[._]+", " ", title)  # 文件名式的写法：繁花.S01E05.2160p
    # 「奥本海默 Oppenheimer」这样中英并列时取中文名
    bilingual = re.fullmatch(r"([^\x00-\x7f][^A-Za-z]*?)\s+[A-Za-z][\w :'’.&!,-]*", title)
    if bilingual:
        title = bilingual.group(1)
    return title.strip(" -·•:：/（(【[") or None


def _generic_episodes(text: str) -> list[int]:
    for line in (text or "").splitlines():
        upto = _UPTO_RE.search(line)
        if upto:
            last = int(next(group for group in upto.groups() if group))
            return list(range(1, min(last, 1000) + 1))
    found: set[int] = set()
    _non_ep = (480, 576, 720, 1080, 2160)
    for match in _EPISODES_RE.finditer(text or ""):
        groups = [group for group in match.groups()]
        start = next((int(g) for g in groups[0::2] if g), None)
        end = next((int(g) for g in groups[1::2] if g), None) or start
        if end in _non_ep or (end is not None and 1900 <= end <= 2099 and start is not None and end - start > 50):
            end = start
        if start and start <= end <= start + 999 and start not in _non_ep:
            found.update(range(start, end + 1))
    return sorted(found)


# --------------------------------------------------------------------------- #
# 字幕组标题解析（日漫/国漫主流命名）
# --------------------------------------------------------------------------- #
# 动漫来源：这类站点条目默认按 anime 处理，不等 TMDB genre 判断
ANIME_SOURCES = {"mikan", "nyaa_anime", "dmhy"}
_BRACKET_RE = re.compile(r"\[([^\[\]]*)\]|【([^【】]*)】")
_GROUP_HINT_RE = re.compile(
    r"字幕|汉化|压制|制作|搬运|合集|新番|月番|国漫|日漫|番剧|raws?|subs?|team|house|acg|ani|enc",
    re.I)
_SPEC_RE = re.compile(
    r"(?i)^(?:\d{3,4}[pi]|4k|8k|uhd|fhd|hd|web[ ._-]?(?:dl|rip)?|bd(?:rip)?|blu[ ._-]?ray|remux|hdtv|"
    r"hevc|avc|av1|x26[45]|h\.?26[45]|10[ ._-]?bit|8[ ._-]?bit|aac(?:\d(?:\.\d)?)?|flac|opus|mp4|mkv|dcprip|"
    r"baha|cr|nf|cht|chs|gb|jp|big5|简[繁体日双语]*|繁[体體日双语]*|簡[體繁]*|内[嵌封]|双语|字幕|官字|多国.*|招募.*|"
    r"end|fin|complete|v\d+|(?:19|20)\d{2}(?:年\d{1,2}月番)?|\d{1,2}月番|国漫|日漫|合集|搬运|"
    r"(?:box|disc|disk|vol(?:ume)?|cd|part)[ ._-]?\d{1,3}|"
    r"\d{1,4}(?:v\d+)?(?:[-~～]\d{1,4})?(?:tv|sp|ova|oad|end|fin)|"
    r"[\d.]+ ?[kmgt]i?b|ddp\d(?:\.\d)?|atmos|hdr10\+?|dv|dolby.*)$")
_FANSUB_EP_BRACKET_RE = re.compile(
    r"\[(\d{1,4})(?:v\d+)?(?:\s*[-~～]\s*(\d{1,4}))?(?:TV|SP|OVA|OAD|END|FIN)?\]", re.I)
_FANSUB_EP_DASH_RE = re.compile(r"(?:^|[\s|])[-–—]\s*(\d{1,4})(?:v\d+)?(?:\s*[-~～]\s*(\d{1,4}))?(?=\s*(?:\[|\(|【|$))")
_SEASON_TAIL_RE = re.compile(
    rf"[\s\-_:：·]*(?:第\s*{CN_NUMBER}\s*(?:季|期|部分)|season[ ._-]*\d{{1,2}}|s\d{{1,2}}|part[ ._-]*\d{{1,2}})\s*$",
    re.I)
_ARC_TAIL_RE = re.compile(r"[\s·・]*(?:[^\s]{1,12}篇)\s*$")


def _is_spec_token(value: str) -> bool:
    parts = [part for part in re.split(r"[\s_]+", (value or "").strip()) if part]
    return bool(parts) and all(_SPEC_RE.match(part) for part in parts)


# 纯数字段多半是集号而不是片名：「中文名 / 01」「中文名 01-12」。带前导零的单集与集数段
# 一律不当候选；无前导零的纯数字（如《86》《1917》）只在有其他候选时才让位。
_EP_SEGMENT_RE = re.compile(r"(\d{1,4})(?:\s*[-~～]\s*(\d{1,4}))?")


def is_episode_segment(value: str) -> tuple[int, int] | None:
    """整段是集号（``01``）或集数段（``01-12``）时返回 (起, 止)，否则 None。"""
    match = _EP_SEGMENT_RE.fullmatch((value or "").strip())
    if not match:
        return None
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else start
    if match.group(2) is None and not match.group(1).startswith("0"):
        return None  # 无前导零的单个纯数字可能是真片名（86 / 1917），不当集号吞掉
    if not (1 <= start <= end <= start + 999) or start in (480, 576, 720, 1080, 2160) \
            or (1900 <= start <= 2099 and 1900 <= end <= 2099):
        return None
    return start, end


# 合集/分卷标记：结构化源站有时把 BOX1/DISC2/Vol.1 这类分卷号填进标题字段，
# 它不是片名，真名在文件名方括号段里。纯编号、集数段带后缀（01-12TV）同理。
_COLLECTION_MARKER_RE = re.compile(
    r"(?i)^(?:box|disc|disk|vol(?:ume)?|cd|part|season|sp|ova|oad|menu|bonus|extra|"
    r"特典|合集|全集|第?\s*\d+\s*[卷碟盘])[\s._-]*\d{0,3}$")
_EP_SUFFIX_RE = re.compile(r"(?i)^\d{1,4}(?:v\d+)?(?:\s*[-~～]\s*\d{1,4})?(?:tv|sp|ova|oad|end|fin)$")


def is_meaningless_title(value: str) -> bool:
    """标题是合集标记/纯编号/规格词/集数段：不可靠，不能当片名搜 TMDB，
    应回退到文件名提取真名。真片名（如《86》无前导零纯数字）不在此列。"""
    text = (value or "").strip().strip("《》【】[]()（） ")
    if not text:
        return True
    if _COLLECTION_MARKER_RE.match(text) or _EP_SUFFIX_RE.match(text):
        return True
    if re.fullmatch(r"[1-9]\d{1,3}", text):
        return False  # 《86》《1917》这类无前导零纯数字可能是真片名（年份规格词不算）
    if is_episode_segment(text) is not None or _is_spec_token(text):
        return True
    return not any(ch.isalpha() for ch in text)


def is_dirty_candidate(value: str) -> bool:
    """候选名是集号/集数段/合集标记/纯标点：拿它搜 TMDB 只会误配，不能当片名。"""
    return is_meaningless_title(value)


def looks_like_release_title(value: str) -> bool:
    """整串发布名（字幕组括号/规格括号/斜杠多译名未切分）：不是可直接搜 TMDB 的片名。

    存量任务在解析器修好之前入库时，title/候选可能就是整串发布名；重识别时靠它
    判断要不要用当前解析器重新切候选，而不是拿脏串再搜一遍。
    """
    text = (value or "").strip()
    if not text:
        return False
    if re.match(r"^[【\[][^】\]]*[】\]]\s*\S", text):
        return True  # 【字幕组】片名… / [组] 片名…
    if re.search(r"\[(?:BDrip|HEVC|AVC|x26[45]|1080p|720p|2160p|WEB[- ]?DL|简繁|繁日|简日)[^\]]*\]", text, re.I):
        return True
    return bool(re.search(r"[\u4e00-\u9fff]/[\u4e00-\u9fff]", text) and len(text) > 12)


_SCENE_CUT_RE = re.compile(
    r"(?i)(?:^|[._\-\s])(?:s\d{1,2}e\d{1,4}|season[._\-\s]*\d{1,2}|ep?\d{1,4}|"
    r"(?:19|20)\d{2}|\d{3,4}p|4k|8k|web[._\-]?(?:dl|rip)?|bdrip|blu[._\-]?ray|remux|hdtv|"
    r"hevc|avc|av1|x26[45]|h[._]?26[45])(?=$|[._\-\s\[])")


def scene_title_candidates(names: list[str]) -> list[str]:
    """从 scene 文件名提取英文原名候选：``its.florida.man.s01e01.1080p...`` → ``its florida man``。

    结构化源站有时只给中文译名（与 TMDB 中文名完全不同、别名也没登记），但磁力/电驴
    文件名里带着英文原名，这是最可靠的身份信号。此前识别链完全没用文件名，译名对不上
    就漏认（如「这里可是佛罗里达」= It's Florida, Man，TMDB 名「此乃佛州」）。
    只取季集/年份/规格码之前的段，要求至少两个词或 5 个字母，防单词误配。
    """
    out: list[str] = []
    for name in names or []:
        text = str(name or "").strip()
        text = re.sub(r"(?i)\.(?:mkv|mp4|avi|mov|wmv|flv|ts|m2ts|rmvb|webm)(?:\[.*)?$", "", text)
        text = re.sub(r"\[[^\]]*\]\s*$", "", text).strip()
        cut = _SCENE_CUT_RE.search(text)
        head = text[:cut.start()] if cut else text
        head = re.sub(r"[._]+", " ", head)
        head = re.sub(r"\s*-\s*$", "", head).strip(" -")
        words = [w for w in head.split() if any(ch.isalpha() for ch in w)]
        if not words or _is_spec_token(head):
            continue
        if len(words) < 2 and len("".join(words)) < 5:
            continue
        if not re.search(r"[A-Za-z]{2,}", head):
            continue  # 纯中文文件名走字幕组候选，不在这里重复
        candidate = " ".join(words)
        if candidate.lower() not in {c.lower() for c in out}:
            out.append(candidate)
    return out[:3]


def alias_candidates(value: str) -> list[str]:
    """别名串拆分：源站 original_title 常是逗号/斜杠拼的别名表，逐个作候选查。

    如 btbtla 的「羊毛战记,羊毛记」「魔法禁书目录Ⅲ,魔法禁书目录 第三季」整串拿去搜
    TMDB 必然无果，拆开后任一别名命中即可。
    """
    parts = re.split(r"[,，、;；/|]", str(value or ""))
    out = []
    for part in parts:
        cleaned = _clean_candidate(part)
        if cleaned and len(cleaned) >= 2 and not is_dirty_candidate(cleaned) \
                and cleaned not in out:
            out.append(cleaned)
    return out[:6]


def _clean_candidate(value: str) -> str:
    """清洗一个候选片名：剥规格尾巴、季/部分后缀、年份括号与尾部集号。"""
    text = " ".join((value or "").split()).strip(" -·•:：/（(【[】)]★")
    text = re.sub(r"[（(](?:19|20)\d{2}[)）]\s*$", "", text).strip()
    # 尾部规格词逐个剥：「你的名字。 Your Name. 君の名は。 4K DCPRip MKV」
    while True:
        head, _, tail = text.rpartition(" ")
        if head and _is_spec_token(tail):
            text = head.strip()
        else:
            break
    # 尾部裸集数段整段剥掉：「中文名 01-12」「Romaji 01~12」，不能只剥后半截留下「中文名 01」
    text = re.sub(r"[\s/]\d{1,4}\s*[-~～]\s*\d{1,4}(?:v\d+)?\s*$", "", text)
    text = re.sub(r"\s*[-–—]\s*\d{1,4}(?:v\d+)?\s*$", "", text)  # 尾部裸集号
    text = re.sub(r"[~～]\s*\d{1,4}\s*$", "", text)
    text = re.sub(r"[\s/]0\d{1,3}(?:v\d+)?\s*$", "", text)  # 尾部带前导零的裸集号
    text = re.sub(r"\s*[（(](?:OVA|OAD|SP|剧场版|電影版)[)）]?\s*$", "", text, flags=re.I)
    text = _SEASON_TAIL_RE.sub("", text).strip(" -·•:：/")
    return text


def _candidate_variants(value: str) -> list[str]:
    """一个名字段展开成候选：原名、剥篇章后缀版、中英并列拆分版。"""
    cleaned = _clean_candidate(value)
    if not cleaned or is_meaningless_title(cleaned) \
            or re.fullmatch(r"(?:19|20)\d{2}", cleaned):
        return []  # 「01」「01-12」「BOX1」是集号/合集标记，不是片名候选
    out = [cleaned]
    no_paren = re.sub(r"\s*[（(][^()（）]*[)）]?\s*$", "", cleaned).strip()
    if no_paren and no_paren != cleaned:
        out.append(_SEASON_TAIL_RE.sub("", no_paren).strip())
    first_seg = cleaned.split(" ")[0]
    if len(first_seg) >= 4 and re.search(r"[\u4e00-\u9fff]", first_seg) and first_seg != cleaned:
        out.append(first_seg)
    arc = _ARC_TAIL_RE.sub("", cleaned).strip()
    if arc and arc != cleaned and len(arc) >= 2:
        out.append(arc)
    # 中英/中日并列无斜杠：「学生会也有洞！ Seitokai ni mo Ana wa Aru!」
    bilingual = re.fullmatch(r"([^\x00-\x7f][^A-Za-z]*?)\s+([A-Za-z][\w :'’.&!,-]*)", cleaned)
    if bilingual:
        out += [bilingual.group(1).strip(" ！!。"), bilingual.group(2).strip()]
    # 英文在前中文在后：「Kamen Rider MYTH 假面骑士 MY-TH」已由斜杠切分覆盖；此处补空格并列
    reverse = re.fullmatch(r"([A-Za-z][\w :'’.&!,-]*?)\s+([^\x00-\x7f].*)", cleaned)
    if reverse and not bilingual:
        out += [reverse.group(2).strip(), reverse.group(1).strip()]
    # 三语并列：「你的名字。 Your Name. 君の名は。」按空格切段，CJK 段与英文段分别作候选
    if not bilingual and not reverse:
        parts = [part.strip(" 。") for part in cleaned.split(" ") if part.strip()]
        if len(parts) >= 3 and any(re.search(r"[^\x00-\x7f]", part) for part in parts):
            out = [part for part in parts if len(part) >= 2] + out
    # 中/英/日三语长串并列（剧场版长标题）：按文字系统切段，各段作候选
    if len(cleaned) > 24:
        segs = []
        for seg in re.findall(r"[^\x00-\x7f]+(?: [^\x00-\x7f]+)*|[A-Za-z][A-Za-z :'’.-]*", cleaned):
            seg = re.sub(r"^(?:剧场版|劇場版|电影版)\s*", "", seg.strip(" :：-"))
            if len(seg) >= 4:
                segs.append(seg)
        out = segs + out  # 长串整段相似度必低，分段候选优先占查询名额
    return [item for item in dict.fromkeys(out) if item and len(item) >= 2]


def fansub_fields(line: str, source: str | None = None) -> dict | None:
    """字幕组命名标题 → {title, title_candidates, episodes, season, year, anime_hint}；不像字幕组命名时返回 None。

    认三种主流格式：
    - ``[字幕组] 中文名 / 日文名 / 罗马音 - 09 [WebRip][1080p][简繁内封]``
    - ``【字幕组】★01月新番★[中文名 / English][03][1080p]``
    - ``[组][国漫][中文名][English][2021][256][1080P]``（全括号）
    网页源组装消息把发布标题包在《》里，这里先解包。
    """
    text = _LABEL_RE.sub("", (line or "").strip())
    quoted = re.match(r"^《([^》]+)》\s*(?:\((?:19|20)\d{2}\))?\s*(?:\[(?:剧集|电影|动漫)\])?\s*$", text)
    if quoted:
        text = quoted.group(1).strip()
    if not text:
        return None
    if text.count("[") > text.count("]"):
        text += "]" * (text.count("[") - text.count("]"))  # 发布名截断缺右括号（如剧场版长标题）
    anime_hint = bool(re.search(r"新番|月番|国漫|日漫|番剧", text))
    brackets = [(m.group(1) if m.group(1) is not None else m.group(2) or "").strip()
                for m in _BRACKET_RE.finditer(text)]
    has_bracket_ep = bool(_FANSUB_EP_BRACKET_RE.search(text))
    starts_bracket = text[:1] in "[【"
    scene_like = bool(re.search(r"(?i)(?<![a-z0-9])S\d{1,2}E\d{1,4}|(?<![a-z0-9])EP\d{2,4}(?!\d)"
                                r"|\b\d{3,4}p\b|\b4k\b|\b(?:web[ ._-]?dl|blu[ ._-]?ray|remux|dcprip|hevc|mkv)\b", text))
    if not (starts_bracket or has_bracket_ep or "★" in text or (source in ANIME_SOURCES and scene_like)):
        return None
    if starts_bracket and not (len(brackets) >= 2 or re.search(r"\S\s*/\s*\S", text) or has_bracket_ep
                               or _FANSUB_EP_DASH_RE.search(text) or "★" in text or scene_like):
        return None  # 【繁花】2023 这类括号里就是片名本身，交给通用规则

    body = re.sub(r"★[^★\[]*(?:★)?", " ", text).strip()
    episodes: set[int] = set()
    for match in _FANSUB_EP_BRACKET_RE.finditer(body):
        start, end = int(match.group(1)), int(match.group(2) or match.group(1))
        if start <= end <= start + 999 and start not in (480, 576, 720, 1080, 2160) and not 1900 <= start <= 2099:
            episodes.update(range(start, end + 1))
    title_part = ""
    if re.fullmatch(r"(?:\[[^\[\]]*\]\s*|【[^【】]*】\s*)+", body):
        # 全括号格式：非规格、非字幕组名的括号内容依次是候选名
        names = []
        for content in brackets:
            if (not content or is_meaningless_title(content) or _GROUP_HINT_RE.search(content)
                    or re.fullmatch(r"\d{1,4}(?:v\d+)?(?:\s*[-~～]\s*\d{1,4})?", content)):
                continue
            names.append(content)
        # 【字幕组】[中文名/English][03]：带斜杠的标题段之前的括号是组名/分类，不是片名
        slash_at = next((i for i, name in enumerate(names) if re.search(r"\S\s*/\s*\S", name)), None)
        if slash_at:
            names = names[slash_at:]
        title_part = " / ".join(names)
    else:
        rest = body
        # 剥开头连续的字幕组/分类括号；紧跟的括号若是标题段（[中文名 / English][03]）则保留为标题
        while True:
            match = re.match(r"^\s*(?:\[([^\[\]]*)\]|【([^【】]*)】)\s*", rest)
            if not match:
                break
            content = (match.group(1) if match.group(1) is not None else match.group(2) or "").strip()
            after = rest[match.end():]
            # 标题括号的特征：内容带斜杠三名，或剥掉它后面只剩集数/规格括号
            next_bracket = re.match(r"^\s*(?:\[([^\[\]]*)\]|【([^【】]*)】)", after)
            next_content = ""
            if next_bracket:
                next_content = (next_bracket.group(1) if next_bracket.group(1) is not None
                                else next_bracket.group(2) or "").strip()
            after_only_tags = bool(next_content and (is_meaningless_title(next_content)
                                   or re.fullmatch(r"\d{1,4}(?:v\d+)?(?:\s*[-~～]\s*\d{1,4})?", next_content)))
            # 标题括号：斜杠多译名（空格可有可无）、或含 CJK 且后面是集数/规格/合集标记括号。
            # 合集标记（BOX1）本身永远不是标题括号，哪怕后面全是规格括号。
            is_title_bracket = bool(after[:1] in "[【"
                                    and (re.search(r"\S\s*/\s*\S", content) or after_only_tags
                                         or re.search(r"[^\x00-\x7f]", content))
                                    and not _GROUP_HINT_RE.search(content)
                                    and not is_meaningless_title(content)
                                    and not re.fullmatch(r"\d{1,4}(?:v\d+)?", content))
            if is_title_bracket:
                title_part = content
                rest = after
                break
            if _GROUP_HINT_RE.search(content) or not re.search(r"[^\x00-\x7f]", content) \
                    or after[:1] in "[【" or re.search(r"\S\s*/\s*\S", after) or _FANSUB_EP_DASH_RE.search(after):
                rest = after
                continue
            break
        if not title_part:
            # 标题段到第一个规格括号、集号横线或规格括号组为止
            cut = len(rest)
            for pattern in (r"\s*\[", r"\s*【", r"\s+[-–—]\s*\d{1,4}(?:v\d+)?(?:\s*[-~～]\s*\d{1,4})?(?=\s*(?:\[|\(|【|$))",
                            r"\s+\d{1,4}\s*[-~～]\s*\d{1,4}(?:v\d+)?(?=\s*(?:\[|\(|【|$))",
                            r"\s*\((?:web|bd|blu|1080|720|2160|4k)",
                            r"\s+(?i:S\d{1,2}E\d{1,4}|EP?\d{3,4}(?!\d)|\d{3,4}p\b|(?:19|20)\d{2}\b)",
                            r"\s*[（(](?:19|20)\d{2}[)）]"):
                found = re.search(pattern, rest, re.I)
                if found:
                    cut = min(cut, found.start())
            title_part = rest[:cut]
            if " " not in title_part and "." in title_part:
                # 点分文件名：丁丁历险记.The.Adventures.of.Tintin.S01.FRENCH.1080p...
                tokens = []
                for token in title_part.split("."):
                    if (re.fullmatch(r"(?i)S\d{1,2}(?:E\d{1,4})?|EP?\d{1,4}|\d{3,4}p|(?:19|20)\d{2}", token)
                            or _is_spec_token(token)):
                        break
                    tokens.append(token)
                title_part = " ".join(tokens)
    if not episodes:
        dash = _FANSUB_EP_DASH_RE.search(body)
        if dash:
            start, end = int(dash.group(1)), int(dash.group(2) or dash.group(1))
            if start <= end <= start + 999:
                episodes.update(range(start, end + 1))
    if not episodes:
        # 裸集数段：「中文名 01-12 [1080p]」「中文名 / Romaji 01~12」——是集数范围，不是片名的一部分
        bare = re.search(r"(?<![\d\[])(\d{1,4})\s*[-~～]\s*(\d{1,4})(?=\s*(?:\[|\(|【|$))", body)
        if bare:
            span = is_episode_segment(f"{bare.group(1)}-{bare.group(2)}")
            if span:
                episodes.update(range(span[0], span[1] + 1))
    candidates: list[str] = []
    for segment in re.split(r"\s*/\s*|\s*\|\s*", title_part):
        span = is_episode_segment(segment)
        if span:  # 「中文名 / 01」「中文名 / 01-12」：斜杠后是集号段，记集数不作候选
            episodes.update(range(span[0], span[1] + 1))
            continue
        candidates += _candidate_variants(segment)
        # 「English - 中文名 (Pinyin)」横线并列：各段也作候选，中文段优先排前
        dash_parts = [part for part in re.split(r"\s+[-–—]\s+", segment) if part.strip()]
        if len(dash_parts) > 1:
            extra: list[str] = []
            for part in dash_parts:
                extra += _candidate_variants(re.sub(r"\s*[（(][^()（）]*[)）]\s*$", "", part))
            candidates = [c for c in extra if re.search(r"[\u4e00-\u9fff]", c)] + candidates + extra
    # 斜杠多译名同属一个系列时拼组合候选：「数码宝贝/数码暴龙/数码兽驯兽师」里
    # 短名是系列通称（搜 TMDB 精确命中第一作），长名尾巴才是本作标识；拼出
    # 「数码宝贝驯兽师」这类组合名才能命中《数码宝贝：驯兽师之王》。
    cjk = [c for c in dict.fromkeys(candidates)
           if re.fullmatch(r"[\u4e00-\u9fff]+", c) and len(c) >= 3]
    if len(cjk) >= 2:
        longest = max(cjk, key=len)
        for short in cjk:
            if short == longest or len(short) >= len(longest):
                continue
            prefix = 0
            while prefix < min(len(short), len(longest)) and short[prefix] == longest[prefix]:
                prefix += 1
            if prefix >= 2:
                tail = longest[prefix + 1:]  # 跳过系列名变体字（宝贝/暴龙/兽 的首字）
                if len(tail) >= 2:
                    candidates.append(short + tail)
    candidates = [c for c in dict.fromkeys(candidates) if not is_meaningless_title(c)]
    # 纯数字候选（01 / 86 这类）在有真名候选时一律让位；只剩它时保留（可能是真片名）
    named = [c for c in candidates if any(ch.isalpha() for ch in c)]
    if named:
        candidates = named
    # 中文候选优先（TMDB 中文名命中率最高），其余保持原序
    candidates.sort(key=lambda c: 0 if re.search(r"[\u4e00-\u9fff]", c) else 1)
    candidates = candidates[:6]
    if not candidates:
        return None
    year_match = re.search(r"[\[(（]((?:19|20)\d{2})[\])）]", body)
    return {
        "title": candidates[0],
        "title_candidates": candidates,
        "episodes": sorted(episodes),
        "season": season_of(body),
        "year": int(year_match.group(1)) if year_match else None,
        "anime_hint": anime_hint,
    }


def regex_fields(text: str, rules: dict | None = None, source: str | None = None) -> dict:
    """按规则从正文取片名、年份、季、集、分辨率、大小；from_rules 是来源规则匹配到的字段。

    来源自己的识别规则（rules，见 core/parse_rules.py）优先，没写或没匹配到的字段沿用通用规则。
    source 是来源标识：动漫来源（mikan/nyaa_anime/dmhy）默认 media_type=anime。
    """
    metadata = link_text.metadata_text(text)
    line = _title_line(metadata)
    year = _YEAR_RE.search(metadata) or _FILE_YEAR_RE.search(line) or _BARE_YEAR_RE.search(line)
    size = _SIZE_RE.search(metadata)
    fields = {
        "title": _title(line),
        "title_candidates": [],
        "year": int(next(group for group in year.groups() if group)) if year else None,
        "season": season_of(metadata),
        "seasons": seasons_of(metadata),
        "episodes": _generic_episodes(metadata),
        "resolution": resolution_name(metadata),
        "size": f"{size.group(1)} {(size.group(2) or size.group(3)).upper()}B" if size else None,
    }
    fansub = fansub_fields(line, source=source)
    if fansub:
        fields["title"] = fansub["title"]
        fields["title_candidates"] = fansub["title_candidates"]
        if fansub["episodes"]:
            fields["episodes"] = sorted(set(fields["episodes"]) | set(fansub["episodes"]))
        if fields["season"] is None:
            fields["season"] = fansub["season"]
        if fields["year"] is None:
            fields["year"] = fansub["year"]
    custom = extract(rules, text)
    fields.update(custom)
    if "title" in custom:
        fields["title_candidates"] = [custom["title"]]
    elif not fields["title_candidates"] and fields["title"]:
        fields["title_candidates"] = [fields["title"]]
    named = [c for c in fields["title_candidates"] if not is_dirty_candidate(c)]
    if named:
        fields["title_candidates"] = named
    # 看不出是剧集时不猜电影：留空，由 TMDB（剧集与电影都搜）和读取分享补上
    if source in ANIME_SOURCES or (fansub and fansub["anime_hint"]):
        fields["media_type"] = "anime"
    else:
        fields["media_type"] = "tv" if fields["season"] or fields["episodes"] or _SERIES_RE.search(metadata) else None
    fields["from_rules"] = list(custom)
    return fields


def keyword_filter_reason(ctx, *, has_115_share: bool = False) -> str | None:
    """来源规则的关键词过滤（must_have / block_keywords），与 DefaultDecision 的硬过滤一致；命中时返回原因。

    「消息里有没有可转存的链接」由解析器按存储 Provider 判断，不在这里。
    """
    filters = (ctx.source_rule or {}).get("filters", {}) or {}
    text = ctx.raw.text or ""
    must = filters.get("must_have") or []
    if must and not any(keyword in content for keyword in must for content in [text, *ctx.raw.urls]):
        if has_115_share:
            return "未命中 must_have（已识别 115 分享，但未满足来源的「消息必须包含」）"
        return "未命中 must_have"
    if any(keyword in text for keyword in filters.get("block_keywords") or []):
        return "命中黑名单关键词"
    return None
