"""追剧缺集一键补齐（Backfill）：按 TMDB 已播进度对比库存，多源搜片择优并错峰提交转存。

设计原则：
- 点「追剧」本身不自动扫老集；仅在用户手动点击「一键补齐」或为某部剧单独开启「每日漏集自动补」时执行；
- 缺集以 TMDB 已播集号减去当前已入库集号（含外部影视库）为准，绝不重复下载已入库集，也不搜未播集；
- 复用统一搜片接口（已启用的可搜索网页/YAML 站与外部资源插件）与 release.compare 版本偏好，磁力优先做公网
  Tracker 活种探活，避开 0 活种死链；
- 缺集 >= 3 且命中完整覆盖这些缺集的整季合集包时优先提交合集包，否则按集择优并分批提交，保护 115 配额；
  缺 1-2 集且无单集条目时允许选覆盖目标集的多集包（含无集号「全集」包，推测覆盖），
  按多余集数升序排序，提交时把 wanted_pairs 持久化进任务，只转存缺集。
"""
from __future__ import annotations

import asyncio
import functools
import logging
import re
import time
from typing import Any

from . import release, subscriptions, tmdb, works
from .media import parse_episodes_in_filename, resolution_rank

log = logging.getLogger("reelay.backfill")

MAX_EPISODE_GAP = 5000
MAX_RESOURCES_PER_SOURCE = 2
MAX_TOTAL_RESOURCES = 4
MAX_SUBMIT_BATCH = 5
AUTO_BACKFILL_COOLDOWN_SEC = 24 * 3600
AUTO_BACKFILL_MAX_ATTEMPTS = 3

_SIZE_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(TB|GB|MB|KB|B)\b", re.I)
_SIZE_UNIT = {"b": 1, "kb": 1024, "mb": 1024 ** 2, "gb": 1024 ** 3, "tb": 1024 ** 4}


def _parse_size_bytes(text: str | int | None) -> int | None:
    if isinstance(text, int) and text > 0:
        return text
    if not isinstance(text, str) or not text.strip():
        return None
    m = _SIZE_RE.search(text)
    if not m:
        return None
    val = float(m.group(1))
    unit = _SIZE_UNIT.get(m.group(2).lower(), 1)
    return int(val * unit)


def _item_episodes(item: dict[str, Any], target_season: int) -> list[int]:
    """提取单条候选资源在 target_season 下覆盖的集号列表。"""
    season = item.get("season")
    if season is not None and int(season) != target_season:
        return []
    eps_raw = item.get("episodes")
    eps: list[int] = []
    if isinstance(eps_raw, list) and eps_raw:
        eps = sorted({int(e) for e in eps_raw if isinstance(e, int) and 1 <= e <= MAX_EPISODE_GAP})
    elif isinstance(item.get("episode"), int) and 1 <= int(item["episode"]) <= MAX_EPISODE_GAP:
        eps = [int(item["episode"])]
    else:
        name = str(item.get("name") or "")
        pairs, _ = parse_episodes_in_filename(name)
        if pairs:
            # 若文件名明确写了其他季，跳过
            seasons_in_name = {s for s, _ in pairs if s is not None}
            if seasons_in_name and target_season not in seasons_in_name:
                return []
            eps = sorted({
                ep for s, ep in pairs
                if (s is None or s == target_season) and 1 <= ep <= MAX_EPISODE_GAP
            })
    return eps


def _is_pack_name(name: str, season: int) -> bool:
    """判断条目名称是否像整季/全集合集包（即使未解析出逐集范围）。"""
    low = (name or "").lower()
    if any(k in low for k in ("全集", "合集", "complete", "全季")):
        return True
    # 类似 S01.2160p / Season 1 Complete（无 E 集号）
    if re.search(rf"(?i)(?<![a-z0-9])s0?{season}(?![0-9e])", name or "") and not re.search(r"(?i)e\d{1,3}", name or ""):
        return True
    return False


def _match_score(hit: dict[str, Any], title: str, original_title: str, year: int | None) -> float:
    """对搜索结果与目标订阅剧集的匹配度打分；0 表示明显不相关。"""
    norm_t = tmdb.normalize(title)
    norm_orig = tmdb.normalize(original_title) if original_title else ""
    hit_t = tmdb.normalize(str(hit.get("title") or ""))
    hit_orig = tmdb.normalize(str(hit.get("original_title") or ""))
    score = 0.0
    if norm_t and (hit_t == norm_t or hit_orig == norm_t):
        score += 100.0
    elif norm_orig and (hit_orig == norm_orig or hit_t == norm_orig):
        score += 95.0
    elif norm_t and len(norm_t) >= 2 and (norm_t in hit_t or (hit_t and hit_t in norm_t)):
        score += 60.0
    elif norm_orig and len(norm_orig) >= 3 and (norm_orig in hit_orig or norm_orig in hit_t):
        score += 55.0
    else:
        return 0.0
    hit_year = hit.get("year")
    if year and isinstance(hit_year, int):
        diff = abs(hit_year - year)
        if diff == 0:
            score += 20.0
        elif diff <= 1:
            score += 10.0
        elif diff >= 4:
            score -= 40.0
    if hit.get("media_type") == "movie":
        score -= 50.0
    return max(0.0, score)


def _candidate_dict(item: dict[str, Any]) -> dict[str, Any]:
    name = str(item.get("name") or "")
    res = str(item.get("resolution") or "")
    return {
        "rank": max(resolution_rank(res), resolution_rank(name)),
        "release": release.from_text(f"{res} {name}"),
        "size": _parse_size_bytes(item.get("size")),
    }


def _compare_candidates(
    a: dict[str, Any],
    b: dict[str, Any],
    *,
    prefs: dict[str, Any] | None,
    probe: dict[str, dict[str, Any]],
) -> int:
    """比较两条候选资源：优先非死种 -> 有做种 -> 无水印 -> release.compare 偏好 -> 磁力/电驴可用性。"""
    pa = probe.get(a["item_id"]) or {}
    pb = probe.get(b["item_id"]) or {}

    def _liveness(it: dict[str, Any], p: dict[str, Any]) -> int:
        # 2 = 活种/电驴可用，1 = 未知，0 = 明确死种（0 做种且无电驴）
        status = str(p.get("status") or "")
        seeders = int(p.get("seeders") or 0)
        if seeders > 0 or status in ("alive", "healthy", "hot"):
            return 2
        if status == "dead" and not it.get("has_ed2k"):
            return 0
        if it.get("has_ed2k") and not it.get("has_magnet"):
            return 2
        return 1

    la, lb = _liveness(a, pa), _liveness(b, pb)
    if la != lb:
        return 1 if la > lb else -1
    wa, wb = bool(a.get("has_watermark")), bool(b.get("has_watermark"))
    if wa != wb:
        return -1 if wa else 1
    cmp_rel = release.compare(_candidate_dict(a), _candidate_dict(b), prefs)
    if cmp_rel != 0:
        return cmp_rel
    sa, sb = int(pa.get("seeders") or 0), int(pb.get("seeders") or 0)
    if sa != sb:
        return 1 if sa > sb else -1
    return 0


def select_backfill_candidates(
    missing_eps: list[int],
    resources: list[dict[str, Any]],
    *,
    season: int,
    prefs: dict[str, Any] | None = None,
    probes: dict[tuple[str, str], dict[str, dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """从多个来源资源中选出覆盖 missing_eps 的最佳提交条目列表。

    每条返回 ``{"source", "resource_id", "item_id", "name", "episodes", "is_pack",
    "wanted_pairs", "presumed_coverage"}``。``episodes`` 是该条目实际要补的缺集，
    ``wanted_pairs`` 为 ``[[season, ep], ...]``，提交时持久化进任务
    ``storage.selection_hints``，多集包只转存 wanted 集、不整包重复入库。
    ``presumed_coverage`` 表示无集号「全集」包、覆盖为推测。
    """
    remaining = set(missing_eps)
    if not remaining:
        return []
    probes = probes or {}

    all_entries: list[dict[str, Any]] = []
    for res in resources:
        src = str(res.get("source") or "")
        rid = str(res.get("id") or "")
        probe_map = probes.get((src, rid)) or {}
        for item in res.get("items") or []:
            iid = str(item.get("item_id") or "")
            if not iid:
                continue
            eps = _item_episodes(item, season)
            covered = sorted(set(eps) & remaining)
            is_pack = len(covered) >= 3 or (not eps and _is_pack_name(str(item.get("name") or ""), season))
            if not covered and not is_pack:
                continue
            all_entries.append({
                "source": src,
                "resource_id": rid,
                "item_id": iid,
                "item": item,
                "name": str(item.get("name") or ""),
                "covered": covered if covered else sorted(remaining),
                "exact_eps": eps,
                "is_pack": is_pack,
                "probe": probe_map,
            })

    if not all_entries:
        return []

    def _rank_list(cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
        def _cmp(x: dict[str, Any], y: dict[str, Any]) -> int:
            # 覆盖缺集多的优先（用于合集包比较）
            if len(x["covered"]) != len(y["covered"]):
                return 1 if len(x["covered"]) > len(y["covered"]) else -1
            # 复用统一比较逻辑（需要传入各自的 probe map）
            merged_probe = {
                x["item_id"]: (x["probe"].get(x["item_id"]) or {}),
                y["item_id"]: (y["probe"].get(y["item_id"]) or {}),
            }
            return _compare_candidates(x["item"], y["item"], prefs=prefs, probe=merged_probe)

        return sorted(cands, key=functools.cmp_to_key(_cmp), reverse=True)

    def _is_dead(entry: dict[str, Any]) -> bool:
        p_info = entry["probe"].get(entry["item_id"]) or {}
        return p_info.get("status") == "dead" and not entry["item"].get("has_ed2k")

    def _pick_dict(entry: dict[str, Any], covered_now: list[int], *, is_pack: bool) -> dict[str, Any]:
        return {
            "source": entry["source"],
            "resource_id": entry["resource_id"],
            "item_id": entry["item_id"],
            "name": entry["name"],
            "episodes": covered_now,
            "is_pack": is_pack,
            "wanted_pairs": [[season, ep] for ep in covered_now],
            "presumed_coverage": not entry["exact_eps"],
        }

    chosen: list[dict[str, Any]] = []
    chosen_keys: set[tuple[str, str, str]] = set()

    # 1. 缺集 >= 3 时，先看有没有覆盖绝大部分缺集的合集包（避免发十几个单集磁力触发 115 风控）
    if len(remaining) >= 3:
        min_pack_cov = max(3, int(len(remaining) * 0.7))
        packs = [
            e for e in all_entries
            if e["is_pack"] and len(set(e["covered"]) & remaining) >= min_pack_cov
        ]
        # 优先明确解析出集范围的合集包，其次名称含全集/Complete 的包
        exact_packs = [e for e in packs if e["exact_eps"]]
        ranked_packs = _rank_list(exact_packs or packs)
        if ranked_packs:
            best_pack = ranked_packs[0]
            # 排除明确死种的合集包，避免卡死整季
            if not _is_dead(best_pack):
                key = (best_pack["source"], best_pack["resource_id"], best_pack["item_id"])
                chosen_keys.add(key)
                covered_now = sorted(set(best_pack["covered"]) & remaining)
                chosen.append(_pick_dict(best_pack, covered_now, is_pack=True))
                remaining -= set(covered_now)

    # 2. 对剩余缺集逐集挑选：单集条目优先；缺 1-2 集且无单集条目时允许选覆盖
    #    目标集的多集包（如只缺 E24、源里只有 E21-E24 包），提交时靠 wanted_pairs
    #    只转存缺集。排序：明确死种靠后 -> 多余集数（包内非缺集）升序 ->
    #    覆盖缺集多优先 -> 版本偏好/活种比较。
    def _ep_cmp(x: dict[str, Any], y: dict[str, Any]) -> int:
        dx, dy = _is_dead(x), _is_dead(y)
        if dx != dy:
            return -1 if dx else 1
        extra_x = len(set(x["exact_eps"]) - remaining)
        extra_y = len(set(y["exact_eps"]) - remaining)
        if extra_x != extra_y:
            return 1 if extra_x < extra_y else -1
        cov_x = len(set(x["exact_eps"]) & remaining)
        cov_y = len(set(y["exact_eps"]) & remaining)
        if cov_x != cov_y:
            return 1 if cov_x > cov_y else -1
        merged_probe = {
            x["item_id"]: (x["probe"].get(x["item_id"]) or {}),
            y["item_id"]: (y["probe"].get(y["item_id"]) or {}),
        }
        return _compare_candidates(x["item"], y["item"], prefs=prefs, probe=merged_probe)

    for ep in sorted(remaining):
        if ep not in remaining:
            continue
        ep_cands = [
            e for e in all_entries
            if ep in e["exact_eps"] and (e["source"], e["resource_id"], e["item_id"]) not in chosen_keys
        ]
        if not ep_cands:
            continue
        pick = sorted(ep_cands, key=functools.cmp_to_key(_ep_cmp), reverse=True)[0]
        key = (pick["source"], pick["resource_id"], pick["item_id"])
        chosen_keys.add(key)
        covered_now = sorted(set(pick["exact_eps"]) & remaining) or [ep]
        # 多集包单独提交（不与单集混批），保证 wanted 只作用于该包
        chosen.append(_pick_dict(pick, covered_now, is_pack=len(pick["exact_eps"]) > 1))
        remaining -= set(covered_now)

    # 3. 仍剩 1-2 集且没有任何带集号的条目覆盖时，允许选无集号「全集/Complete」
    #    包（推测覆盖）：wanted_pairs 只写目标集，执行端只入库缺集，包里没有
    #    目标集则该任务自然失败/待人工，不会整包重复入库。
    if 0 < len(remaining) <= 2:
        presumed = [
            e for e in all_entries
            if e["is_pack"] and not e["exact_eps"]
            and (e["source"], e["resource_id"], e["item_id"]) not in chosen_keys
            and not _is_dead(e)
        ]
        if presumed:
            pick = _rank_list(presumed)[0]
            covered_now = sorted(remaining)
            chosen.append(_pick_dict(pick, covered_now, is_pack=True))
            remaining.clear()

    return chosen


async def compute_subscription_missing(service: Any, sub: dict[str, Any]) -> dict[str, Any]:
    """实时计算订阅剧集当前「已播出但尚未入库」的集号与元数据提示。"""
    if sub.get("media_type") == "movie":
        return {
            "have": [],
            "aired": None,
            "total": None,
            "missing": [],
            "original_title": "",
            "year": None,
            "tmdb_checked": False,
        }
    season = int(sub.get("season") or 1)
    stored = service.pipeline.known_series()
    have = sorted(works.episodes(stored, works.identity(sub["title"], tmdbid=sub.get("tmdbid")), season))
    have_set = set(have)

    today = time.strftime("%Y-%m-%d")
    language = (service.pipeline.cfg.get("tmdb") or {}).get("language", "zh-CN")
    timeout = (service.pipeline.cfg.get("tmdb") or {}).get("timeout", 10)
    aired_eps: list[int] = []
    aired: int | None = None
    total: int | None = sub.get("total")
    original_title = ""
    year: int | None = None
    tmdb_checked = False
    mismatch = False

    if sub.get("tmdbid") and tmdb.api_key():
        tid = int(sub["tmdbid"])
        try:
            eps_data, details = await asyncio.gather(
                asyncio.to_thread(tmdb.season_episodes, tid, season, language=language, timeout=timeout),
                asyncio.to_thread(tmdb.tv_details, tid, language=language, timeout=timeout),
                return_exceptions=True,
            )
            if isinstance(eps_data, list) and eps_data:
                tmdb_checked = True
                aired_eps = sorted({
                    int(ep["episode"])
                    for ep in eps_data
                    if ep.get("episode") and ep.get("air_date") and str(ep["air_date"]) <= today
                })
                if aired_eps:
                    aired = max(aired_eps)
                if not total:
                    total = len(eps_data)
            if isinstance(details, dict):
                original_title = str(details.get("original_name") or "").strip()
                first_air = str(details.get("first_air_date") or "")
                if len(first_air) >= 4 and first_air[:4].isdecimal():
                    year = int(first_air[:4])
                # 文件与 TMDB 两套编号（分段 vs 整集）：任一季已入库集号超过 TMDB 该季总数即判定，
                # 之后不拿 TMDB 已播集号算缺集，避免去搜不存在的整集 E16-E33。
                totals = {int(s["season"]): int(s["episodes"]) for s in details.get("seasons") or []
                          if type(s.get("season")) is int and s["season"] > 0
                          and type(s.get("episodes")) is int and s["episodes"] > 0}
                if totals:
                    work = works.identity(sub["title"], tmdbid=sub.get("tmdbid"))
                    owned = {s: works.episodes(stored, work, s) for s in totals}
                    mismatch = works.numbering_mismatch(owned, totals)
        except Exception as exc:  # noqa: BLE001
            log.warning("补集计算查询 TMDB 失败（%s）：%s", sub.get("title"), exc)

    if mismatch:
        # 只看已入库集之间的断档；TMDB 的 aired/total 与文件集号不可比，不展示也不补
        missing = [ep for ep in range(1, max(have) + 1) if ep not in have_set] if have else []
        aired = None
        total = max(have) if have and works.contiguous_from_first(have) else None
    elif aired_eps:
        missing = [ep for ep in aired_eps if ep not in have_set]
    else:
        report = (service.pipeline.query("episode_report") or {}).get("series", {})
        entry = report.get(f"{sub['title']}|S{season:02d}") or {}
        aired = entry.get("aired")
        upper = min(max([aired or 0, total or 0, *have], default=0), MAX_EPISODE_GAP)
        missing = [ep for ep in range(1, upper + 1) if ep not in have_set] if upper else []

    return {
        "have": have,
        "aired": aired,
        "total": total,
        "missing": missing,
        "original_title": original_title,
        "year": year,
        "tmdb_checked": tmdb_checked,
        "numbering_mismatch": mismatch,
    }


async def preview_backfill(service: Any, sub: dict[str, Any]) -> dict[str, Any]:
    """返回某条订阅的一键补齐预览（当前已入库集、已播缺集、可用搜索源），不发任何转存请求。"""
    if sub.get("media_type") == "movie":
        raise ValueError("电影订阅暂不需要按集补齐")
    info, sources = await asyncio.gather(
        compute_subscription_missing(service, sub),
        service.media_sources(),
    )
    enabled_sources = [s for s in sources if s.get("enabled")]
    return {
        "subscription_id": sub["id"],
        "title": sub["title"],
        "season": int(sub.get("season") or 1),
        "tmdbid": sub.get("tmdbid"),
        **info,
        "sources": enabled_sources,
    }


async def run_backfill(
    service: Any,
    sub: dict[str, Any],
    *,
    episodes: list[int] | None = None,
    source: str = "all",
    save_dir_alias: str | None = None,
    probe_trackers: bool = True,
) -> dict[str, Any]:
    """执行一次订阅缺集补齐：搜片 -> 活种探活 -> 择优 -> 分批提交进 115 转存队列。"""
    if sub.get("media_type") == "movie":
        raise ValueError("电影订阅不支持按集补齐")
    season = int(sub.get("season") or 1)
    info = await compute_subscription_missing(service, sub)
    have_set = set(info["have"])
    if episodes is not None:
        target_eps = sorted({
            int(ep) for ep in episodes
            if isinstance(ep, int) and 1 <= ep <= MAX_EPISODE_GAP and ep not in have_set
        })
    else:
        target_eps = list(info["missing"])

    if not target_eps:
        return {
            "ok": True,
            "subscription_id": sub["id"],
            "title": sub["title"],
            "season": season,
            "target_episodes": [],
            "submitted_episodes": [],
            "unmatched_episodes": [],
            "tasks": [],
            "sources_checked": [],
            "note": "当前没有需要补齐的已播缺集",
        }

    available_sources = [s for s in await service.media_sources() if s.get("enabled")]
    if not available_sources:
        raise ValueError("当前没有可用的搜索来源，请先在「设置 → 网页资源站」中启用支持搜索的站点或安装外部资源插件")

    queries = [str(sub["title"]).strip()]
    if info["original_title"] and info["original_title"].lower() != queries[0].lower():
        queries.append(info["original_title"])

    scored_hits: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
    sources_checked: set[str] = set()
    for q in queries:
        res = await service.media_search(q, source=source)
        for src_id, meta in (res.get("sources") or {}).items():
            if meta.get("ok"):
                sources_checked.add(src_id)
        for hit in res.get("items") or []:
            src_id = str(hit.get("source") or "")
            rid = str(hit.get("id") or "")
            if not src_id or not rid:
                continue
            sc = _match_score(hit, sub["title"], info["original_title"], info["year"])
            if sc <= 0:
                continue
            prev = scored_hits.get((src_id, rid))
            if prev is None or sc > prev[0]:
                scored_hits[(src_id, rid)] = (sc, hit)
        if scored_hits:
            break

    if not scored_hits:
        return {
            "ok": True,
            "subscription_id": sub["id"],
            "title": sub["title"],
            "season": season,
            "target_episodes": target_eps,
            "submitted_episodes": [],
            "unmatched_episodes": target_eps,
            "tasks": [],
            "sources_checked": sorted(sources_checked),
            "note": f"在已启用的搜索源中未找到《{sub['title']}》匹配的资源",
        }

    # 每个来源最多挑前 MAX_RESOURCES_PER_SOURCE 个最匹配条目，总量封顶 MAX_TOTAL_RESOURCES
    per_src_count: dict[str, int] = {}
    chosen_hits: list[dict[str, Any]] = []
    for _, hit in sorted(scored_hits.values(), key=lambda x: -x[0]):
        src_id = str(hit["source"])
        if per_src_count.get(src_id, 0) >= MAX_RESOURCES_PER_SOURCE:
            continue
        per_src_count[src_id] = per_src_count.get(src_id, 0) + 1
        chosen_hits.append(hit)
        if len(chosen_hits) >= MAX_TOTAL_RESOURCES:
            break

    async def _load_res(hit: dict[str, Any]) -> dict[str, Any] | None:
        try:
            return await asyncio.wait_for(service.media_resource(hit["source"], hit["id"]), timeout=15.0)
        except Exception as exc:  # noqa: BLE001
            log.warning("补集拉取资源详情失败 (%s/%s): %s", hit["source"], hit["id"], exc)
            return None

    loaded = [r for r in await asyncio.gather(*(_load_res(h) for h in chosen_hits)) if isinstance(r, dict)]
    if not loaded:
        return {
            "ok": True,
            "subscription_id": sub["id"],
            "title": sub["title"],
            "season": season,
            "target_episodes": target_eps,
            "submitted_episodes": [],
            "unmatched_episodes": target_eps,
            "tasks": [],
            "sources_checked": sorted(sources_checked),
            "note": "拉取资源下载列表失败，请稍后重试",
        }

    # 可选 Tracker 活种探活（每资源仅探测命中缺集的前 12 条磁力）
    probes: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    if probe_trackers:
        target_set = set(target_eps)

        async def _probe_one(res: dict[str, Any]) -> tuple[tuple[str, str], dict[str, dict[str, Any]]]:
            src_id, rid = str(res.get("source") or ""), str(res.get("id") or "")
            cand_ids = [
                str(it.get("item_id"))
                for it in (res.get("items") or [])
                if it.get("item_id")
                and it.get("has_magnet")
                and (set(_item_episodes(it, season)) & target_set or _is_pack_name(str(it.get("name") or ""), season))
            ][:12]
            if not cand_ids:
                return (src_id, rid), {}
            try:
                out = await asyncio.wait_for(service.media_probe(src_id, rid, cand_ids), timeout=10.0)
                return (src_id, rid), dict(out.get("results") or {})
            except Exception:  # noqa: BLE001
                return (src_id, rid), {}

        probe_pairs = await asyncio.gather(*(_probe_one(r) for r in loaded))
        probes = dict(probe_pairs)

    prefs = service.pipeline.cfg.get("release")
    picks = select_backfill_candidates(target_eps, loaded, season=season, prefs=prefs, probes=probes)
    if not picks:
        return {
            "ok": True,
            "subscription_id": sub["id"],
            "title": sub["title"],
            "season": season,
            "target_episodes": target_eps,
            "submitted_episodes": [],
            "unmatched_episodes": target_eps,
            "tasks": [],
            "sources_checked": sorted(sources_checked),
            "note": f"已找到作品，但第 {season} 季暂未收录所缺集数",
        }

    # 按 (source, resource_id) 分组并分批提交，合集包单独提交
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for p in picks:
        groups.setdefault((p["source"], p["resource_id"]), []).append(p)

    submitted_tasks: list[dict[str, Any]] = []
    submitted_eps: set[int] = set()
    errors: list[str] = []
    for (src_id, rid), entries in groups.items():
        packs = [e for e in entries if e["is_pack"]]
        singles = [e for e in entries if not e["is_pack"]]
        batches: list[list[dict[str, Any]]] = [[p] for p in packs]
        for idx in range(0, len(singles), MAX_SUBMIT_BATCH):
            batches.append(singles[idx:idx + MAX_SUBMIT_BATCH])
        for batch in batches:
            item_ids = [e["item_id"] for e in batch]
            batch_eps = sorted({ep for e in batch for ep in e["episodes"]})
            try:
                task = await service.media_submit(
                    src_id,
                    rid,
                    item_ids,
                    save_dir_alias=save_dir_alias,
                    season=season,
                    # 想要哪几集全链路持久化到任务 storage.selection_hints：
                    # 多集/全集包只转存缺集，已入库集不重复、不撞冲突
                    wanted_episodes=batch_eps,
                    wanted_pairs=[[season, ep] for ep in batch_eps],
                )
                submitted_eps.update(batch_eps)
                submitted_tasks.append({
                    "task_id": task.get("task_id"),
                    "source": src_id,
                    "episodes": batch_eps,
                    "items": len(item_ids),
                    "names": [e["name"] for e in batch],
                    "is_pack": any(e["is_pack"] for e in batch),
                    "presumed_coverage": any(e.get("presumed_coverage") for e in batch),
                })
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{src_id}: {exc}")

    unmatched = [ep for ep in target_eps if ep not in submitted_eps]
    note_parts = []
    if submitted_eps:
        note_parts.append(f"已提交 {len(submitted_eps)} 集进入转存队列")
    if unmatched:
        note_parts.append(f"仍有 {len(unmatched)} 集暂未找到可用源")
    if errors and not submitted_eps:
        note_parts.append("；".join(errors[:2]))

    return {
        "ok": True,
        "subscription_id": sub["id"],
        "title": sub["title"],
        "season": season,
        "target_episodes": target_eps,
        "submitted_episodes": sorted(submitted_eps),
        "unmatched_episodes": unmatched,
        "tasks": submitted_tasks,
        "sources_checked": sorted(sources_checked),
        "errors": errors,
        "note": "，".join(note_parts) or "补齐完成",
    }


async def run_daily_auto_backfill(service: Any, *, now: float | None = None) -> dict[str, Any]:
    """每日巡检兜底：仅对用户手动开启了「每日漏集自动补」的活跃订阅执行缺集补齐（带冷却与重试上限）。"""
    now = time.time() if now is None else now
    auto_map = dict(service.store.state_get(*subscriptions.AUTO_BACKFILL, {}) or {})
    if not auto_map:
        return {"checked": 0, "submitted": 0}
    history = dict(service.store.state_get(*subscriptions.BACKFILL_HISTORY, {}) or {})
    checked = 0
    submitted = 0
    dirty = False

    for sub in service.store.subscriptions():
        if sub.get("finished") or sub.get("media_type") == "movie":
            continue
        sub_key = subscriptions.key(sub)
        if not auto_map.get(sub_key):
            continue
        checked += 1
        info = await compute_subscription_missing(service, sub)
        missing = info["missing"]
        if not missing:
            continue
        sub_hist = dict(history.get(sub_key) or {})
        eligible: list[int] = []
        for ep in missing:
            rec = sub_hist.get(str(ep)) or {}
            attempts = int(rec.get("attempts") or 0)
            last_at = float(rec.get("last_at") or 0)
            if attempts >= AUTO_BACKFILL_MAX_ATTEMPTS:
                continue
            if last_at > 0 and (now - last_at) < AUTO_BACKFILL_COOLDOWN_SEC:
                continue
            eligible.append(ep)
        if not eligible:
            continue
        try:
            res = await run_backfill(service, sub, episodes=eligible, probe_trackers=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("自动补集执行失败《%s》S%02d：%s", sub["title"], int(sub.get("season") or 1), exc)
            continue
        for ep in eligible:
            rec = dict(sub_hist.get(str(ep)) or {})
            sub_hist[str(ep)] = {
                "attempts": int(rec.get("attempts") or 0) + 1,
                "last_at": now,
                "submitted": ep in set(res.get("submitted_episodes") or []),
            }
        history[sub_key] = sub_hist
        dirty = True
        submitted += len(res.get("submitted_episodes") or [])

    if dirty:
        service.store.state_set(*subscriptions.BACKFILL_HISTORY, history)
    return {"checked": checked, "submitted": submitted}
