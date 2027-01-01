"""脏标题 AI 识别：合集子文件、字幕组命名、大包文件名的主识别路径。

设计分工（用户定版）：脏标题以 AI 解析为主，规则只做快速通道与护栏——
干净标题规则直查 TMDB 省调用；脏标题或规则/TMDB 未命中时批量交给 AI 提取
片名/年份/类型/季集，AI 结果仍必须经 TMDB 校验命中才算数，防幻觉；
结果按文件名持久缓存，批量合并请求并限流，避免重复调用。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from typing import Any

from . import ai

log = logging.getLogger("reelay.ai_identify")

CHUNK_SIZE = 40          # 短键输出后 40 条一批，摊薄 system prompt
MAX_TITLES_PER_CALL = 240  # 单任务预算熔断：超出部分降级规则，不啃周额度
MAX_CONCURRENT = 3       # AI 并发上限，防免费额度限流
CACHE_PLUGIN = "ai_identify"
MIN_CONFIDENCE = 0.5

_CJK_RE = re.compile(r"[一-鿿]")
# 通用规格码形态（不是词表）：分辨率/编码粘连码、字母数字混合码
_SPEC_CODE_RE = re.compile(r"(?i)(?:\b\d{3,4}p\b|\b[48]k\d{2,3}\b|\b[a-z]{1,4}\d{2,4}\b|\b\d{2,4}[a-z]{1,3}\b)")
_BRACKET_RE = re.compile(r"[\[\]【】()（）]")


def is_dirty_title(guessed_title: str, year: int | None) -> bool:
    """规则清洗后的标题是否仍是脏标题（带后缀/标签残留），需要 AI 主解析。

    通用形态判断，不堆后缀词表：残留括号、规格码、或无年份的中文标题里
    还带空格分段（片名后跟来源/语言等标签段），都判脏。带年份且无规格码
    残留的视为干净，走规则快速通道。
    """
    title = (guessed_title or "").strip()
    if not title:
        return True
    if _BRACKET_RE.search(title):
        return True
    if _SPEC_CODE_RE.search(title):
        return True
    if year is None and _CJK_RE.search(title) and re.search(r"\s", title):
        # 中文片名本身极少带空格；带空格多半是「片名 来源/语言标签」残留
        return True
    return False


_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {
            "i": {"type": "integer"}, "t": {"type": "string"}, "o": {"type": "string"},
            "y": {"type": ["integer", "null"]},
            "m": {"type": "string", "enum": ["movie", "tv", "anime", "unknown"]},
            "s": {"type": ["integer", "null"]},
            "e": {"type": "array", "items": {"type": "integer"}},
            "c": {"type": "number"},
        },
        "required": ["i", "t", "o", "y", "m", "s", "e", "c"],
    }}},
    "required": ["items"],
}

_SYSTEM = (
    "影视文件名识别器。逐条去掉清晰度/编码/来源/字幕组/语言/版本等后缀，只留作品本身。"
    "t=中文名(无则原名) o=原名(无填空串) y=年份(不准填null不编造) "
    "m=movie/tv/anime(日漫)/unknown s=季 e=集数组 c=把握0-1。i与输入序号对应，每条都输出。"
)


def _validate(value: Any, count: int) -> list[dict[str, Any]]:
    if not isinstance(value, dict) or not isinstance(value.get("items"), list):
        raise ValueError("items missing")
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in value["items"]:
        if not isinstance(item, dict):
            raise ValueError("item not object")
        idx = item.get("i")
        title = str(item.get("t") or "").strip()
        if type(idx) is not int or not (0 <= idx < count) or idx in seen or not title:
            raise ValueError("bad index/title")
        seen.add(idx)
        year = item.get("y")
        season = item.get("s")
        episodes = item.get("e") or []
        out.append({
            "index": idx,
            "title": title[:200],
            "original_title": str(item.get("o") or "").strip()[:200],
            "year": year if type(year) is int and 1900 <= year <= 2100 else None,
            "media_type": item.get("m") if item.get("m") in
                          ("movie", "tv", "anime", "unknown") else "unknown",
            "season": season if type(season) is int and 0 <= season <= 99 else None,
            "episodes": [e for e in episodes if type(e) is int and 0 <= e <= 9999][:200],
            "confidence": max(0.0, min(1.0, float(item.get("c") or 0))),
        })
    if len(out) != count:
        raise ValueError("items count mismatch")
    return sorted(out, key=lambda x: x["index"])


def _cache_key(model: str, raw: str) -> str:
    return hashlib.sha256(f"{model}\n{raw}".encode("utf-8")).hexdigest()


async def identify_titles(
    raws: list[str],
    *,
    state: Any = None,
    task_id: str | None = None,
    context: str = "",
) -> dict[str, dict[str, Any]]:
    """批量 AI 解析脏标题，返回 {原始串: 识别结果}。AI 不可用/失败时返回已缓存部分，不抛错。

    state 是带 get(key)/set(key,value) 的持久缓存（如 runtime PluginState），可为 None。
    """
    unique = list(dict.fromkeys(r.strip() for r in raws if r and r.strip()))
    if not unique:
        return {}
    client, model = ai.make_client()
    results: dict[str, dict[str, Any]] = {}
    pending: list[str] = []
    for raw in unique:
        cached = None
        if state is not None:
            try:
                cached = state.get(_cache_key(model, raw))
            except Exception:  # noqa: BLE001 - 缓存读失败不阻断识别
                cached = None
        if isinstance(cached, dict) and cached.get("title"):
            results[raw] = cached
        else:
            pending.append(raw)
    if len(pending) > MAX_TITLES_PER_CALL:
        log.warning("AI 脏标题单任务超预算：%d 条只处理前 %d 条，其余降级规则", len(pending), MAX_TITLES_PER_CALL)
        pending = pending[:MAX_TITLES_PER_CALL]
    if state is not None and pending:
        try:
            quota_until = float(state.get("__quota_until__") or 0)
        except Exception:  # noqa: BLE001
            quota_until = 0
        if quota_until > time.time() and ai.make_fallback_client()[0] is None:
            log.info("AI 配额熔断中（至 %s），脏标题降级规则结果 %d 条",
                     time.strftime("%m-%d %H:%M", time.localtime(quota_until)), len(pending))
            return results
    if not pending or client is None:
        if pending and client is None:
            log.info("AI 未配置，脏标题识别降级为规则结果（%d 条）", len(pending))
        return results

    sem = asyncio.Semaphore(MAX_CONCURRENT)

    async def _chunk(chunk: list[str], depth: int = 0) -> None:
        lines = "\n".join(f"{i}. {raw}" for i, raw in enumerate(chunk))
        user = (f"背景：{context}\n" if context else "") + f"待识别文件名：\n{lines}"
        try:
            async with sem:
                items, _ = await ai.complete_json(
                    client, model=model, purpose="identify", task_id=task_id,
                    messages=[{"role": "system", "content": _SYSTEM},
                              {"role": "user", "content": user}],
                    schema=_SCHEMA, name="identify_titles",
                    validate=lambda v: _validate(v, len(chunk)), timeout=120, invalid_retries=0,
                    reasoning_effort="minimal", max_tokens=90 * len(chunk) + 200, retries=0)
        except ai.AIError as exc:
            log.warning("AI 脏标题识别失败（%d 条）：%s", len(chunk), exc.category)
            if getattr(exc, "status_code", None) in (402, 429):
                # 配额/限流熔断 6 小时，避免每次预览重复打失败请求烧额度
                if state is not None:
                    try:
                        state.set("__quota_until__", time.time() + 6 * 3600)
                    except Exception:  # noqa: BLE001
                        pass
                return
            if exc.category == "invalid" and depth == 0 and len(chunk) > 5:
                # 仅输出非法时拆半重试一次；瞬时/网关错误不盲目重试放大消耗
                mid = len(chunk) // 2
                await asyncio.gather(_chunk(chunk[:mid], 1), _chunk(chunk[mid:], 1))
            return
        for item in items:
            raw = chunk[item["index"]]
            record = {k: item[k] for k in
                      ("title", "original_title", "year", "media_type", "season", "episodes", "confidence")}
            results[raw] = record
            if state is not None:
                try:
                    state.set(_cache_key(model, raw), record)
                except Exception:  # noqa: BLE001
                    pass

    chunks = [pending[i:i + CHUNK_SIZE] for i in range(0, len(pending), CHUNK_SIZE)]
    await asyncio.gather(*(_chunk(c) for c in chunks))
    log.info("AI 脏标题识别：%d 条，缓存命中 %d，新调用 %d 批",
             len(unique), len(unique) - len(pending), len(chunks))
    return results
