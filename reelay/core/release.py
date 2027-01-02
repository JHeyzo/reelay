"""发布版本信息：字幕、音轨、HDR、片源、编码与打包形式。

LLM 在识别时一并抽取（strict schema + 本地校验）；规则从正文再抽一遍补上 LLM 漏掉的明确标记。
同一集多个版本时由 ``compare`` 按用户偏好（``release`` 配置）择优：收件箱推荐版本与整理时的洗版
用同一套比较。比较依次看：偏好的字幕语言 → 清晰度 → HDR 偏好 → 偏好的音轨 → 偏好的片源 → 体积。

消息没写的项（如没提字幕）有两种处理：推荐版本时视为不符合偏好，明确符合偏好的版本优先；
洗版会删除旧文件，用严格模式 —— 旧文件已知符合偏好而新文件未知时不替换，未知的一方不算更好。
"""
from __future__ import annotations

import re
from typing import Any

from .media import resolution_rank

SUBTITLE_LANGS = ("chs", "cht", "eng", "jpn", "kor")
SUBTITLE_FORMATS = ("embedded", "external", "hardsub")
AUDIO_LANGS = ("mandarin", "cantonese", "english", "japanese", "korean")
HDR_FORMATS = ("hdr10", "hdr10plus", "dolby_vision", "hlg")
SOURCES = ("remux", "bluray", "web-dl", "webrip", "hdtv", "dvd")
CODECS = ("h265", "h264", "av1")
PACKAGING = ("single", "batch", "season", "complete")
HDR_PREFERENCES = ("any", "prefer", "avoid_dv", "avoid")

LABELS = {
    "chs": "简体中字", "cht": "繁体中字", "zh": "中字", "eng": "英字", "jpn": "日字", "kor": "韩字",
    "embedded": "内封字幕", "external": "外挂字幕", "hardsub": "内嵌字幕",
    "mandarin": "国语", "cantonese": "粤语", "english": "英语", "japanese": "日语", "korean": "韩语",
    "hdr10": "HDR10", "hdr10plus": "HDR10+", "dolby_vision": "杜比视界", "hlg": "HLG",
    "remux": "Remux", "bluray": "蓝光", "web-dl": "WEB-DL", "webrip": "WEBRip", "hdtv": "HDTV", "dvd": "DVD",
    "h265": "H.265", "h264": "H.264", "av1": "AV1",
    "single": "单集", "batch": "多集合集", "season": "整季", "complete": "全集",
}

SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "subtitles": {"type": "array", "items": {"type": "string", "enum": list(SUBTITLE_LANGS)}},
        "subtitle_formats": {"type": "array", "items": {"type": "string", "enum": list(SUBTITLE_FORMATS)}},
        "audio": {"type": "array", "items": {"type": "string", "enum": list(AUDIO_LANGS)}},
        "hdr": {"type": "array", "items": {"type": "string", "enum": list(HDR_FORMATS)}},
        "source": {"type": ["string", "null"], "enum": [*SOURCES, None]},
        "codec": {"type": ["string", "null"], "enum": [*CODECS, None]},
        "packaging": {"type": ["string", "null"], "enum": [*PACKAGING, None]},
        "group": {"type": ["string", "null"]},
    },
    "required": ["subtitles", "subtitle_formats", "audio", "hdr", "source", "codec", "packaging", "group"],
}
_LISTS = {"subtitles": SUBTITLE_LANGS, "subtitle_formats": SUBTITLE_FORMATS, "audio": AUDIO_LANGS, "hdr": HDR_FORMATS}
_ONE_OF = {"source": SOURCES, "codec": CODECS, "packaging": PACKAGING}

PROMPT_FIELDS = (
    "release(发布版本信息对象：subtitles 字幕语言数组 chs简体/cht繁体/eng/jpn/kor，"
    "subtitle_formats 字幕形式数组 embedded内封/external外挂/hardsub内嵌硬字幕（可同时有内封和外挂），"
    "audio 音轨语言数组 mandarin国语/cantonese粤语/english/japanese/korean，hdr 数组 hdr10/hdr10plus/dolby_vision/hlg，"
    "source 片源 remux/bluray/web-dl/webrip/hdtv/dvd，codec h265/h264/av1，"
    "packaging 打包形式 single单集/batch多集合集/season整季/complete全集完结，group 发布组或字幕组；"
    "消息没写的项：数组字段给 []，source/codec/packaging/group 给 null)"
)


def empty() -> dict[str, Any]:
    return {"subtitles": [], "subtitle_formats": [], "audio": [], "hdr": [], "source": None,
            "codec": None, "packaging": None, "group": None}


def validate(value: Any, label: str = "release") -> dict[str, Any]:
    """校验并补齐为完整结构；未知字段、非法枚举值都拒绝。"""
    if not isinstance(value, dict) or set(value) - set(SCHEMA["properties"]):
        raise ValueError(f"{label} 必须是只含 {'/'.join(SCHEMA['properties'])} 的对象")
    out = empty()
    for key, allowed in _LISTS.items():
        items = value.get(key, [])
        if type(items) is not list or any(item not in allowed for item in items) or len(set(items)) != len(items):
            raise ValueError(f"{label}.{key} 只能包含 {'、'.join(allowed)}，且不能重复")
        out[key] = list(items)
    for key, allowed in _ONE_OF.items():
        item = value.get(key)
        if item is not None and item not in allowed:
            raise ValueError(f"{label}.{key} 只能是 {'、'.join(allowed)}")
        out[key] = item
    group = value.get("group")
    if group is not None and (type(group) is not str or len(group) > 100):
        raise ValueError(f"{label}.group 必须是不超过 100 字的字符串")
    out["group"] = group.strip() or None if group else None
    return out


# --------------------------------------------------------------------------- #
# 规则抽取：只认明确的标记
# --------------------------------------------------------------------------- #
_TOKEN = r"(?<![A-Za-z0-9])(?:{})(?![A-Za-z0-9])"
_RULES: list[tuple[str, str, re.Pattern]] = [
    ("subtitles", "chs", re.compile(r"简繁|简中|简体|中字|中文字幕|简日|简英|中英(?:双|字)|双语字幕|官字|官方字幕|多国字幕|"
                                    + _TOKEN.format(r"CHS"), re.I)),
    ("subtitles", "cht", re.compile(r"简繁|繁中|繁体|繁體|繁日|繁英|官字|官方字幕|多国字幕|"
                                    + _TOKEN.format(r"CHT|BIG5"), re.I)),
    ("subtitles", "eng", re.compile(r"中英(?:双|字)|简英|繁英|英字|英文字幕|双语字幕|多国字幕")),
    ("subtitle_formats", "embedded", re.compile(r"内封")),
    ("subtitle_formats", "external", re.compile(r"外挂")),
    ("subtitle_formats", "hardsub", re.compile(r"内嵌|硬字幕")),
    ("audio", "mandarin", re.compile(r"国语|國語|国配|普通话|国粤|國粵")),
    ("audio", "cantonese", re.compile(r"粤语|粵語|粤配|国粤|國粵")),
    ("audio", "english", re.compile(r"英语音轨|英配|英语原声")),
    ("audio", "japanese", re.compile(r"日语|日配|日语原声")),
    ("audio", "korean", re.compile(r"韩语|韓語")),
    ("hdr", "hdr10plus", re.compile(_TOKEN.format(r"HDR10\+|HDR10Plus"), re.I)),
    ("hdr", "hdr10", re.compile(_TOKEN.format(r"HDR10(?!\+)|HDR(?!10)"), re.I)),
    ("hdr", "dolby_vision", re.compile(_TOKEN.format(r"DV|DoVi|Dolby[ .]?Vision") + r"|杜比视界", re.I)),
    ("hdr", "hlg", re.compile(_TOKEN.format(r"HLG"), re.I)),
]
_SINGLE: list[tuple[str, str, re.Pattern]] = [
    ("source", "remux", re.compile(_TOKEN.format(r"REMUX"), re.I)),
    ("source", "bluray", re.compile(_TOKEN.format(r"Blu-?Ray|BDRip|BD") + r"|蓝光|原盘", re.I)),
    ("source", "web-dl", re.compile(_TOKEN.format(r"WEB-?DL"), re.I)),
    ("source", "webrip", re.compile(_TOKEN.format(r"WEB-?Rip"), re.I)),
    ("source", "hdtv", re.compile(_TOKEN.format(r"HDTV"), re.I)),
    ("source", "dvd", re.compile(_TOKEN.format(r"DVD(?:Rip)?"), re.I)),
    ("codec", "h265", re.compile(_TOKEN.format(r"H\.?265|HEVC|x265"), re.I)),
    ("codec", "h264", re.compile(_TOKEN.format(r"H\.?264|AVC|x264"), re.I)),
    ("codec", "av1", re.compile(_TOKEN.format(r"AV1"), re.I)),
    ("packaging", "complete", re.compile(r"全集|完结|全\s*\d+\s*集")),
    ("packaging", "season", re.compile(r"整季|全季")),
    ("packaging", "batch", re.compile(r"合集|打包")),
]


def from_text(text: str | None) -> dict[str, Any]:
    value = empty()
    content = text or ""
    for key, item, pattern in _RULES:
        if item not in value[key] and pattern.search(content):
            value[key].append(item)
    for key, item, pattern in _SINGLE:
        if value[key] is None and pattern.search(content):
            value[key] = item
    return value


def fill(primary: dict | None, fallback: dict) -> dict[str, Any]:
    """LLM 结果为主，规则只补 LLM 留空的项。"""
    value = dict(primary or empty())
    for key in SCHEMA["properties"]:
        if not value.get(key) and fallback.get(key):
            value[key] = fallback[key]
    return value


def describe(value: dict | None) -> list[str]:
    """展示用的中文标签，如 ["简体中字", "内封字幕", "国语", "杜比视界", "WEB-DL"]。"""
    value = value or {}
    out = [LABELS[item] for key in ("subtitles", "subtitle_formats", "audio", "hdr") for item in value.get(key) or []]
    out += [LABELS[value[key]] for key in ("source", "codec", "packaging") if value.get(key)]
    return out


_NO_SUBTITLE = re.compile(r"无字幕|无中字|没有字幕|生肉|无字版|" + _TOKEN.format(r"RAW|NO[ ._-]?SUBS?"), re.I)
_EXTERNAL_LANG = [
    ("chs", re.compile(r"简|chs|gb|sc|zh[-_. ]?cn|chi", re.I)),
    ("cht", re.compile(r"繁|cht|big5|tc|zh[-_. ]?tw|zh[-_. ]?hk", re.I)),
    ("eng", re.compile(r"英|eng|en", re.I)),
    ("jpn", re.compile(r"日|jpn|ja|jp", re.I)),
    ("kor", re.compile(r"韩|kor|ko|kr", re.I)),
]


def declared_no_subtitle(text: str | None) -> bool:
    """发布名/正文明说无字幕（生肉/RAW/无中字）。"""
    return bool(_NO_SUBTITLE.search(text or ""))


def external_subtitle_langs(names: list[str]) -> list[str]:
    """外挂字幕文件名 → 语言列表（.chs.ass / 简体.srt / .zh.default.srt 等）；认不出语言不猜。"""
    langs: list[str] = []
    for name in names or []:
        stem = re.sub(r"\.(srt|ass|ssa|vtt|sub|sup)$", "", name or "", flags=re.I)
        tail = stem.rsplit(".", 1)[-1] if "." in stem else stem
        for lang, pattern in _EXTERNAL_LANG:
            if lang not in langs and pattern.search(tail):
                langs.append(lang)
        if not langs and re.search(r"(?<![A-Za-z])zh(?![A-Za-z])", tail, re.I):
            langs.append("chs")
    return langs


def merge(*values: dict | None) -> dict[str, Any]:
    """合并多处 release（消息/文件名/分享清单）：列表并集，单值取第一个非空。"""
    out = empty()
    for value in values:
        if not value:
            continue
        for key in _LISTS:
            for item in value.get(key) or []:
                if item in _LISTS[key] and item not in out[key]:
                    out[key].append(item)
        for key in _ONE_OF:
            if out[key] is None and value.get(key):
                out[key] = value[key]
        if out["group"] is None and value.get("group"):
            out["group"] = value["group"]
    return out


def subtitle_status(info: dict | None, *, text: str = "", external_count: int = 0,
                    external_langs: list[str] | None = None) -> dict[str, Any]:
    """入库字幕状态：有中字 / 只有外语字幕 / 明说无字幕 / 中文音轨 / 未知。

    依据依次为外挂字幕文件（分享清单实测）、release 标记（消息/文件名）、正文重扫；
    都没有时不猜——中文音轨单独标出（这类资源没字幕也能看），其余显示「字幕未知」，
    审片时一眼能看出要不要等补字幕，而不是默认以为有。
    """
    merged = merge(info, from_text(text) if text else None)
    langs = list(merged["subtitles"])
    for lang in external_langs or []:
        if lang not in langs:
            langs.append(lang)
    formats = list(merged["subtitle_formats"])
    if external_count and "external" not in formats:
        formats.append("external")
    lang_labels = [LABELS[lang] for lang in langs]
    format_labels = [LABELS[fmt] for fmt in formats]
    if any(lang in langs for lang in ("chs", "cht", "zh")):
        status, label = "zh", "·".join(lang_labels + format_labels)
    elif langs or external_count:
        status = "foreign"
        label = "·".join(lang_labels + format_labels) if lang_labels else f"外挂字幕×{external_count}"
    elif declared_no_subtitle(text):
        status, label = "none", "无字幕"
    elif any(lang in merged["audio"] for lang in ("mandarin", "cantonese")):
        status, label = "zh_audio", "中文音轨"
    else:
        status, label = "unknown", "字幕未知"
    return {"status": status, "label": label, "langs": langs, "formats": formats,
            "external_count": external_count}


# --------------------------------------------------------------------------- #
# 媒体服务器实测字幕状态与外挂字幕匹配置信分层
# --------------------------------------------------------------------------- #
_STREAM_LANG = {
    "chi": "zh", "zho": "zh", "zh": "zh", "cn": "chs", "chs": "chs", "zh-cn": "chs",
    "zh-hans": "chs", "cht": "cht", "tw": "cht", "hk": "cht", "zh-tw": "cht",
    "zh-hk": "cht", "zh-hant": "cht", "zh-hant-tw": "cht", "eng": "eng", "en": "eng",
    "jpn": "jpn", "ja": "jpn", "kor": "kor", "ko": "kor",
}
_STREAM_AUDIO = {"chi": "mandarin", "zho": "mandarin", "zh": "mandarin", "cmn": "mandarin",
                 "yue": "cantonese", "eng": "english", "jpn": "japanese", "kor": "korean"}


def probed_subtitle_status(streams: list[dict] | None) -> dict[str, Any]:
    """Jellyfin/FastSTRM 已探测 MediaStreams → 字幕状态。

    没有任何流信息是「未探测」，不能当无字幕；已探测且无字幕轨才是实测无字幕。
    外挂轨以 IsExternal 为准，内封图形字幕保留 codec（如 pgssub）供后续 OCR 判断。
    """
    streams = [s for s in streams or [] if isinstance(s, dict)]
    if not streams:
        return {"status": "unprobed", "label": "字幕未探测", "langs": [], "formats": [],
                "external_count": 0, "codecs": [], "source": "media_server"}
    langs: list[str] = []
    formats: list[str] = []
    codecs: list[str] = []
    external_count = 0
    subtitle_count = 0
    for stream in streams:
        if stream.get("Type") != "Subtitle":
            continue
        subtitle_count += 1
        raw_lang = str(stream.get("Language") or "").strip().lower()
        lang = _STREAM_LANG.get(raw_lang)
        # DisplayTitle 有时比 Language 更具体（简体/繁体），只在通用 zh 时细化。
        title = f"{stream.get('Title') or ''} {stream.get('DisplayTitle') or ''}"
        if lang == "zh" and re.search(r"简体|简中|CHS", title, re.I):
            lang = "chs"
        elif lang == "zh" and re.search(r"繁体|繁中|CHT|BIG5", title, re.I):
            lang = "cht"
        if lang and lang not in langs:
            langs.append(lang)
        fmt = "external" if stream.get("IsExternal") else "embedded"
        if fmt not in formats:
            formats.append(fmt)
        if stream.get("IsExternal"):
            external_count += 1
        codec = str(stream.get("Codec") or "").strip().lower()
        if codec and codec not in codecs:
            codecs.append(codec)
    audio = []
    for stream in streams:
        if stream.get("Type") == "Audio":
            lang = _STREAM_AUDIO.get(str(stream.get("Language") or "").strip().lower())
            if lang and lang not in audio:
                audio.append(lang)
    lang_labels = [LABELS[lang] for lang in langs]
    format_labels = [LABELS[fmt] for fmt in formats]
    if any(lang in langs for lang in ("chs", "cht", "zh")):
        status, label = "zh", "·".join(lang_labels + format_labels)
    elif subtitle_count:
        status = "foreign"
        label = "·".join(lang_labels + format_labels) if lang_labels else "外语/未知语言字幕"
    elif any(lang in audio for lang in ("mandarin", "cantonese")):
        status, label = "zh_audio", "中文音轨·无字幕轨"
    else:
        status, label = "none", "实测无字幕"
    return {"status": status, "label": label, "langs": langs, "formats": formats,
            "external_count": external_count, "codecs": codecs, "source": "media_server"}


def subtitle_match_assessment(candidate: dict | None, target: dict | None) -> dict[str, Any]:
    """外挂字幕候选与库内视频的匹配置信分层；宁可人工确认，不自动乱挂。

    candidate/target 可含：source_type(source_internal/download)、tmdbid、imdbid、season、episode、
    release_name、source、codec、group、runtime_sec、fps、language、last_cue_sec。
    返回 score/tier/action/reasons。action=auto 仅限源内字幕或 ID+季集+时长/版本多重吻合；
    manual 表示展示候选等用户确认；reject 表示硬冲突（错季集、时长/帧率明显不合等）。
    """
    c, t = candidate or {}, target or {}
    reasons: list[str] = []
    hard: list[str] = []
    if c.get("source_type") == "source_internal":
        return {"score": 100, "tier": "source_internal", "action": "auto",
                "reasons": ["源内字幕，与视频同包同时间轴"]}
    for field, label in (("season", "季"), ("episode", "集")):
        if c.get(field) is not None and t.get(field) is not None and int(c[field]) != int(t[field]):
            hard.append(f"{label}号不一致")
    runtime_c, runtime_t = c.get("runtime_sec"), t.get("runtime_sec")
    runtime_diff = None
    if isinstance(runtime_c, (int, float)) and isinstance(runtime_t, (int, float)) and runtime_t > 0:
        runtime_diff = abs(float(runtime_c) - float(runtime_t))
        if runtime_diff > 120 or runtime_diff / float(runtime_t) > 0.05:
            hard.append(f"时长差 {runtime_diff:.0f} 秒，疑似不同剪辑版本")
    fps_c, fps_t = c.get("fps"), t.get("fps")
    if isinstance(fps_c, (int, float)) and isinstance(fps_t, (int, float)) and abs(float(fps_c) - float(fps_t)) > 0.05:
        hard.append("帧率不一致，未做时间轴转换不能直接挂")
    last_cue = c.get("last_cue_sec")
    if isinstance(last_cue, (int, float)) and isinstance(runtime_t, (int, float)) and runtime_t > 0:
        if float(last_cue) > float(runtime_t) + 10:
            hard.append("字幕末句超出视频时长")
        elif float(last_cue) < float(runtime_t) * 0.75:
            hard.append("字幕末句过早，疑似缺段或错版本")
    if hard:
        return {"score": 0, "tier": "reject", "action": "reject", "reasons": hard}

    score = 0
    if c.get("tmdbid") and t.get("tmdbid") and str(c["tmdbid"]) == str(t["tmdbid"]):
        score += 35
        reasons.append("TMDB ID 一致")
    if c.get("imdbid") and t.get("imdbid") and str(c["imdbid"]).lower() == str(t["imdbid"]).lower():
        score += 35
        reasons.append("IMDb ID 一致")
    if c.get("rid_match"):
        score += 35
        reasons.append("源站作品 ID 一致")
    if t.get("season") is not None and c.get("season") == t.get("season"):
        score += 10
        reasons.append("季号一致")
    if t.get("episode") is not None and c.get("episode") == t.get("episode"):
        score += 15
        reasons.append("集号一致")
    name_c = re.sub(r"[^a-z0-9]+", "", str(c.get("release_name") or "").lower())
    name_t = re.sub(r"[^a-z0-9]+", "", str(t.get("release_name") or "").lower())
    if name_c and name_t and name_c == name_t:
        score += 30
        reasons.append("发布文件名一致")
    else:
        tokens_c = set(re.findall(r"[a-z0-9]{3,}", str(c.get("release_name") or "").lower()))
        tokens_t = set(re.findall(r"[a-z0-9]{3,}", str(t.get("release_name") or "").lower()))
        overlap = tokens_c & tokens_t
        if overlap:
            score += min(15, len(overlap) * 3)
            reasons.append(f"版本词重合 {len(overlap)} 个")
    for field, label, points in (("source", "片源", 5), ("codec", "编码", 3), ("group", "发布组", 8)):
        if c.get(field) and t.get(field) and str(c[field]).lower() == str(t[field]).lower():
            score += points
            reasons.append(f"{label}一致")
    if runtime_diff is not None:
        if runtime_diff <= 2:
            score += 25
            reasons.append("时长差 ≤2 秒")
        elif runtime_diff <= 5:
            score += 18
            reasons.append("时长差 ≤5 秒")
        elif runtime_diff <= 15:
            score += 8
            reasons.append("时长差 ≤15 秒")
        else:
            reasons.append(f"时长差 {runtime_diff:.0f} 秒，需人工确认版本")
    else:
        reasons.append("无时长校验，不能仅凭 ID 自动挂")
    if str(c.get("language") or "").lower() in ("chs", "cht", "zh", "chi", "zho"):
        score += 5
        reasons.append("中文语言明确")
    score = min(100, score)
    has_id = any("ID 一致" in r for r in reasons)
    episode_ok = t.get("episode") is None or c.get("episode") == t.get("episode")
    if score >= 90 and has_id and episode_ok and ((runtime_diff is not None and runtime_diff <= 5) or c.get("rid_match")):
        tier, action = "high", "auto"
    elif score >= 60:
        tier, action = "medium", "manual"
    else:
        tier, action = "low", "reject"
    return {"score": score, "tier": tier, "action": action, "reasons": reasons}


# --------------------------------------------------------------------------- #
# 用户偏好与版本比较
# --------------------------------------------------------------------------- #
DEFAULT_PREFERENCES: dict[str, Any] = {"prefer_subtitles": ["chs", "cht"], "prefer_audio": [], "hdr": "any",
                                       "prefer_sources": []}


def is_pure_dolby_vision(rel: dict[str, Any] | None) -> bool:
    """是否为单层纯杜比视界（含 dolby_vision 但无 HDR10/HDR10+/HLG 兼容层，非 DV 设备播放易发绿/黑屏）。"""
    hdrs = set((rel or {}).get("hdr") or [])
    return "dolby_vision" in hdrs and not (hdrs & {"hdr10", "hdr10plus", "hlg"})


def validate_preferences(prefs: Any) -> None:
    if not isinstance(prefs, dict) or set(prefs) - set(DEFAULT_PREFERENCES):
        raise ValueError(f"release 只支持 {'、'.join(DEFAULT_PREFERENCES)}")
    for key, allowed in (("prefer_subtitles", SUBTITLE_LANGS), ("prefer_audio", AUDIO_LANGS),
                         ("prefer_sources", SOURCES)):
        items = prefs.get(key, [])
        if type(items) is not list or any(item not in allowed for item in items) or len(set(items)) != len(items):
            raise ValueError(f"release.{key} 只能包含 {'、'.join(allowed)}，且不能重复（顺序即优先级）")
    if prefs.get("hdr", "any") not in HDR_PREFERENCES:
        raise ValueError("release.hdr 必须为 any、prefer、avoid_dv 或 avoid")


def _rank_in(values: list[str], preferred: list[str]) -> int | None:
    """偏好列表里的名次分（越靠前越高，没有命中为 0）；values 为空表示未知，返回 None。"""
    if not values:
        return None
    hits = [len(preferred) - preferred.index(v) for v in values if v in preferred]
    return max(hits, default=0)


def _resolution(item: dict) -> int:
    return item["rank"] if type(item.get("rank")) is int else resolution_rank(item.get("resolution"))


def compare(a: dict, b: dict, prefs: dict | None = None, *, strict: bool = False) -> int:
    """a、b 为 ``{"resolution" 或 "rank", "release", "size"}``（size 为字节数或 None）；
    1 表示 a 更好，-1 表示 b 更好，0 表示无法区分。

    strict（洗版用，a 是新文件、b 是库中文件）：某项 b 已知而 a 未知时直接返回 0（不能确认新文件不更差），
    a 已知而 b 未知时这一项跳过；非严格时未知按「不符合偏好」计。
    """
    prefs = {**DEFAULT_PREFERENCES, **(prefs or {})}
    ra, rb = a.get("release") or {}, b.get("release") or {}

    def sign(x, y) -> int:
        return (x > y) - (x < y)

    def ranked(key: str, preferred: list[str]):
        values = [(r.get(key) if isinstance(r.get(key), list) else [r[key]] if r.get(key) else []) for r in (ra, rb)]
        return tuple(_rank_in(v, preferred) for v in values)

    steps = []
    if prefs["prefer_subtitles"]:
        steps.append(ranked("subtitles", prefs["prefer_subtitles"]))
    if prefs["hdr"] == "avoid_dv":
        # 明确避开纯杜比视界（Profile 5 易发绿/黑屏）：可正常播放的 HDR10/HDR+DV/SDR 优先于纯 DV，即使清晰度更高
        steps.append((not is_pure_dolby_vision(ra), not is_pure_dolby_vision(rb)))
    steps.append((_resolution(a), _resolution(b)))
    if prefs["hdr"] in ("prefer", "avoid"):
        want = prefs["hdr"] == "prefer"
        steps.append(tuple((bool(r.get("hdr")) == want) if (r.get("hdr") or not strict) else None for r in (ra, rb)))
    if prefs["prefer_audio"]:
        steps.append(ranked("audio", prefs["prefer_audio"]))
    if prefs["prefer_sources"]:
        steps.append(ranked("source", prefs["prefer_sources"]))
    steps.append((a.get("size"), b.get("size")))
    for x, y in steps:
        if strict and y is not None and x is None:
            return 0
        if x is None or y is None:
            if strict:
                continue
            x, y = x or 0, y or 0
        result = sign(x, y)
        if result:
            return result
    return 0


def size_bytes(value: Any) -> int | None:
    """把 '1.46 GB' / '800 MB' / 字节数换算成字节；无法识别返回 None。"""
    if value in (None, ""):
        return None
    if type(value) in (int, float):
        return int(value)
    match = re.match(r"\s*([0-9.]+)\s*(TB|GB|MB|KB|T|G|M|K|B)?", str(value), re.I)
    if not match:
        return None
    try:
        number = float(match.group(1))
    except ValueError:
        return None
    unit = (match.group(2) or "B").upper().rstrip("B") or "B"
    return int(number * {"B": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}[unit])
