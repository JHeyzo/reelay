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

CHUNK_SIZE = 20          # 每批合并的文件名数：40 条实测输出超限失败，20 条稳定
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
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "index": {"type": "integer"},
                    "title": {"type": "string"},
                    "original_title": {"type": "string"},
                    "year": {"type": ["integer", "null"]},
                    "media_type": {"type": "string", "enum": ["movie", "tv", "anime", "unknown"]},
                    "season": {"type": ["integer", "null"]},
                    "episodes": {"type": "array", "items": {"type": "integer"}},
                    "confidence": {"type": "number"},
                },
                "required": ["index", "title", "original_title", "year", "media_type",
                             "season", "episodes", "confidence"],
            },
        }
    },
    "required": ["items"],
}

_SYSTEM = (
    "你是影视文件名识别器。用户给一批脏文件名/标题（合集子文件、字幕组命名、大包文件），"
    "逐条提取干净的作品信息：去掉清晰度、编码、来源、字幕组、语言音轨、版本等一切后缀标签，"
    "只留作品本身的片名。title 用中文名（没有中文名用原名），original_title 用日文/英文原名（没有填空串）。"
    "year 是作品首播/上映年份，拿不准填 null，不要编造。media_type 区分 movie/tv/anime（日漫动画填 anime）。"
    "season/episodes 从命名提取，没有填 null/空数组。confidence 0-1 表示把握。"
    "index 必须与输入序号一一对应，每条都要输出。"
)


def _validate(value: Any, count: int) -> list[dict[str, Any]]:
    if not isinstance(value, dict) or not isinstance(value.get("items"), list):
        raise ValueError("items missing")
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in value["items"]:
        if not isinstance(item, dict):
            raise ValueError("item not object")
        idx = item.get("index")
        title = str(item.get("title") or "").strip()
        if type(idx) is not int or not (0 <= idx < count) or idx in seen or not title:
            raise ValueError("bad index/title")
        seen.add(idx)
        year = item.get("year")
        season = item.get("season")
        episodes = item.get("episodes") or []
        out.append({
            "index": idx,
            "title": title[:200],
            "original_title": str(item.get("original_title") or "").strip()[:200],
            "year": year if type(year) is int and 1900 <= year <= 2100 else None,
            "media_type": item.get("media_type") if item.get("media_type") in
                          ("movie", "tv", "anime", "unknown") else "unknown",
            "season": season if type(season) is int and 0 <= season <= 99 else None,
            "episodes": [e for e in episodes if type(e) is int and 0 <= e <= 9999][:200],
            "confidence": max(0.0, min(1.0, float(item.get("confidence") or 0))),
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
    if state is not None and pending:
        try:
            quota_until = float(state.get("__quota_until__") or 0)
        except Exception:  # noqa: BLE001
            quota_until = 0
        if quota_until > time.time():
            log.info("AI 配额熔断中（至 %s），脏标题降级规则结果 %d 条",
                     time.strftime("%m-%d %H:%M", time.localtime(quota_until)), len(pending))
            return results
    if not pending or client is None:
        if pending and client is None:
            log.info("AI 未配置，脏标题识别降级为规则结果（%d 条）", len(pending))
        return results

    sem = asyncio.Semaphore(MAX_CONCURRENT)

    async def _chunk(chunk: list[str]) -> None:
        lines = "\n".join(f"{i}. {raw}" for i, raw in enumerate(chunk))
        user = (f"背景：{context}\n" if context else "") + f"待识别文件名：\n{lines}"
        try:
            async with sem:
                items, _ = await ai.complete_json(
                    client, model=model, purpose="identify", task_id=task_id,
                    messages=[{"role": "system", "content": _SYSTEM},
                              {"role": "user", "content": user}],
                    schema=_SCHEMA, name="identify_titles",
                    validate=lambda v: _validate(v, len(chunk)), timeout=120, reasoning_effort="low")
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
            if len(chunk) > 5:
                # 大批输出超限/网关错误时拆半重试（信号量已释放，防死锁），不整批放弃
                mid = len(chunk) // 2
                await asyncio.gather(_chunk(chunk[:mid]), _chunk(chunk[mid:]))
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
