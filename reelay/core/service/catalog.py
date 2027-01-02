"""媒体库：已入库作品的汇总（管理台媒体库页、MCP 与对话助手共用同一套汇总）、缺集情况与统计。"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from .. import cooldown, library, media, media_server, release, rules, runtime, tmdb, works
from .base import ConflictError, NotFoundError, ServiceBase

# 管理台媒体库页每部作品需要的字段
_WEB_FIELDS = ("title", "original_title", "media_type", "tmdb_kind", "year", "tmdbid", "episodes", "episode_pairs",
               "seasons", "season_totals", "season_totals_mismatch", "total_episodes", "collection_id", "collection_name",
               "tasks", "bytes", "poster_path", "backdrop_path", "rating", "rating_source", "overview",
               "save_dir_alias", "files", "updated_at", "resolution", "release", "origin_country",
               "genre_ids", "genres", "source", "storage_kind", "subtitle_status", "original_names")

_TV_META_STATE = ("library", "tv_meta")
_MOVIE_META_STATE = ("library", "movie_meta")


def _clean_genres(genre_ids: list[int] | set[int] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for gid in genre_ids or ():
        name = rules.GENRES.get(int(gid))
        if not name:
            continue
        clean = name.replace("（剧集）", "").replace("（电影）", "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _file_season(snap: dict, file_rec: dict) -> int | None:
    """尽量确定落地文件所属季号（用于跨季合集按季清理）。"""
    fid = str(file_rec.get("id")) if file_rec.get("id") is not None else None
    fname = str(file_rec.get("name") or "")
    storage = (snap.get("meta") or {}).get("storage") or {}
    for mf in (storage.get("manifest") or {}).get("files") or ():
        if not isinstance(mf, dict):
            continue
        mf_id = str(mf.get("id")) if mf.get("id") is not None else None
        if (fid and mf_id == fid) or (fname and mf.get("name") == fname):
            if type(mf.get("season")) is int:
                return int(mf["season"])
    if fname:
        s, e = media.episode_of(fname)
        if s is not None:
            return int(s)
        if e is not None:
            p = snap.get("parsed") or {}
            return int(p["season"]) if type(p.get("season")) is int else 1
    p = snap.get("parsed") or {}
    if type(p.get("season")) is int:
        return int(p["season"])
    pairs = (storage.get("manifest") or {}).get("pairs") or ()
    seasons = {int(pair[0]) for pair in pairs if isinstance(pair, (list, tuple)) and len(pair) == 2}
    return next(iter(seasons)) if len(seasons) == 1 else None

_LIST_FIELDS = ("aliases", "genre_ids", "origin_country", "release", "episodes", "files")


def _clone_value(key: str, value: Any) -> Any:
    if value is None:
        return None
    if key in _LIST_FIELDS and isinstance(value, list):
        return list(value)
    if key == "episode_pairs" and isinstance(value, list):
        return [list(pair) if isinstance(pair, list) else pair for pair in value]
    if key == "seasons" and isinstance(value, dict):
        return {k: list(v) if isinstance(v, list) else v for k, v in value.items()}
    return value


def _clone_group(group: dict[str, Any]) -> dict[str, Any]:
    return {key: _clone_value(key, val) for key, val in group.items()}


def _web_group(group: dict[str, Any]) -> dict[str, Any]:
    return {key: _clone_value(key, group.get(key)) for key in _WEB_FIELDS}


def _filter_cached(groups: list[dict[str, Any]], *, query: str | None, media_type: str | None) -> list[dict[str, Any]]:
    if not query and not media_type:
        return groups
    return [g for g in groups if library._matches_query(g, query) and library._matches_media_type(g, media_type)]


class CatalogMixin(ServiceBase):
    """媒体库查询与统计。"""

    def _catalog_cache_state(self) -> tuple[threading.RLock, dict[str, Any]]:
        lock = getattr(self, "_catalog_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._catalog_lock = lock
        cache = getattr(self, "_catalog_cache", None)
        if cache is None:
            cache = {}
            self._catalog_cache = cache
        return lock, cache

    def _reelay_groups_cached(self) -> tuple[int | None, list[dict[str, Any]]]:
        """按 SQLite ``library`` 代次缓存 ``library.group_library(...)`` 汇总结果（只读模板，调用方不得修改）。"""
        gen_fn = getattr(self.store, "library_generation", None)
        lib_gen = gen_fn() if callable(gen_fn) else None
        lock, cache = self._catalog_cache_state()
        if lib_gen is not None:
            with lock:
                hit = cache.get("reelay")
                if hit is not None and hit[0] == lib_gen:
                    return lib_gen, hit[1]
        groups = library.group_library(self.store.done_snapshots(), self.store.replaced_file_keys())
        if lib_gen is not None:
            with lock:
                cur = cache.get("reelay")
                if cur is None or lib_gen >= cur[0]:
                    cache["reelay"] = (lib_gen, groups)
        return lib_gen, groups

    def _external_groups_with_sig(self) -> tuple[tuple[Any, ...] | None, list[dict[str, Any]]]:
        """读取外部影视库分组及版本签名；若测试直接覆写了 ``pipeline.external_library_groups`` 则回退不缓存合并结果。"""
        if "external_library_groups" in vars(self.pipeline) or not hasattr(
            self.pipeline, "external_library_groups_with_signature"
        ):
            return None, self.pipeline.external_library_groups()
        return self.pipeline.external_library_groups_with_signature()

    def _merged_groups_cached(self, source: str = "all") -> tuple[list[dict[str, Any]], bool]:
        """按 ``(library_generation, external_versions_sig)`` 缓存合并后的全量作品列表（只读模板）。"""
        norm_source = source or "all"
        lib_gen, reelay_groups = self._reelay_groups_cached()
        ext_sig, external_groups = self._external_groups_with_sig()
        has_local = bool(external_groups)
        lock, cache = self._catalog_cache_state()
        if lib_gen is not None and ext_sig is not None:
            with lock:
                hit = cache.get("merged")
                if hit is not None and hit[0] == lib_gen and hit[1] == ext_sig and norm_source in hit[2]:
                    return hit[2][norm_source], has_local
        merged = library.merge_library_groups(reelay_groups, external_groups, source=norm_source)
        if lib_gen is not None and ext_sig is not None:
            with lock:
                cur = cache.get("merged")
                if cur is not None and cur[0] == lib_gen and cur[1] == ext_sig:
                    cur[2][norm_source] = merged
                elif cur is None or lib_gen >= cur[0]:
                    cache["merged"] = (lib_gen, ext_sig, {norm_source: merged})
        return merged, has_local

    def _groups(self, query: str | None = None, media_type: str | None = None,
                source: str | None = None) -> list[dict[str, Any]]:
        """全部已入库作品按作品汇总（含启用的外部影视库），先按全量建身份与别名再按来源/查询过滤。"""
        if source is not None and source not in ("all", "reelay", "local"):
            raise ValueError("来源只能是 all、reelay 或 local")
        merged, _ = self._merged_groups_cached(source or "all")
        return [_clone_group(g) for g in _filter_cached(merged, query=query, media_type=media_type)]

    @staticmethod
    def _match_tv_subscriptions(
        all_subs: list[dict[str, Any]],
        *,
        tmdbid: int | None,
        title: str | None = None,
    ) -> dict[str, Any]:
        norm_title = tmdb.normalize(title or "") if title else ""
        matched: list[dict[str, Any]] = []
        for s in all_subs:
            if s.get("media_type") == "movie":
                continue
            sub_tid = s.get("tmdbid")
            if tmdbid is not None and sub_tid is not None:
                if int(sub_tid) == int(tmdbid):
                    matched.append(s)
            elif norm_title and s.get("title") and tmdb.normalize(str(s["title"])) == norm_title:
                matched.append(s)
        active = [s for s in matched if not s.get("finished")]
        primary = (
            max(active, key=lambda s: int(s.get("season") or 0))
            if active
            else (max(matched, key=lambda s: int(s.get("season") or 0)) if matched else None)
        )
        return {
            "subscribed": bool(active),
            "subscription_finished": bool(matched and not active),
            "subscription_id": int(primary["id"]) if primary and primary.get("id") is not None else None,
            "subscription_season": int(primary["season"]) if primary and primary.get("season") is not None else None,
            "subscribed_seasons": sorted({int(s["season"]) for s in active if type(s.get("season")) is int}),
        }

    def _enrich_group_display(
        self,
        group: dict[str, Any],
        *,
        tv_meta: dict[str, Any],
        movie_meta: dict[str, Any],
        sub_totals: dict[tuple[int, int], int],
        all_subs: list[dict[str, Any]] | None = None,
        subtitle_inventory: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        out = {key: group.get(key) for key in _WEB_FIELDS}
        tmdbid = group.get("tmdbid")
        is_movie = group.get("media_type") == "movie" or group.get("tmdb_kind") == "movie"
        gids = list(group.get("genre_ids") or [])
        season_totals: dict[str, int] = dict(group.get("season_totals") or {})
        total_episodes = group.get("total_episodes")

        if tmdbid:
            tid_key = str(int(tmdbid))
            if is_movie:
                cached = movie_meta.get(tid_key)
                if isinstance(cached, dict):
                    if not gids and cached.get("genre_ids"):
                        gids = list(cached["genre_ids"])
                    col = cached.get("collection")
                    if isinstance(col, dict) and col.get("id"):
                        out["collection_id"] = out["collection_id"] or col["id"]
                        out["collection_name"] = out["collection_name"] or col.get("name")
            else:
                cached = tv_meta.get(tid_key)
                if isinstance(cached, dict):
                    if not gids and cached.get("genre_ids"):
                        gids = list(cached["genre_ids"])
                    for sk, sv in (cached.get("season_totals") or {}).items():
                        if type(sv) is int and sv > 0:
                            season_totals.setdefault(str(sk), sv)
                    if not total_episodes and type(cached.get("total_episodes")) is int:
                        total_episodes = cached["total_episodes"]
                # 同时合并追剧表里已有的单季总集数
                for (sub_tid, sub_season), sub_total in sub_totals.items():
                    if sub_tid == int(tmdbid) and sub_total > 0:
                        season_totals.setdefault(str(sub_season), sub_total)

        # 文件集号与 TMDB 集号两套编号时（TMDB 按分段、文件按整集），TMDB 各季总数
        # 不能当分母：会出现 11/10、15/33 缺 E16-E33 这类假缺集。判定见 works.numbering_mismatch。
        owned_by_season = {
            int(s): [int(ep) for ep in eps or () if type(ep) is int and ep > 0]
            for s, eps in (group.get("seasons") or {}).items()
            if str(s).isdigit() and int(s) > 0
        }
        totals_by_season = {
            int(s): int(v) for s, v in season_totals.items()
            if str(s).isdigit() and int(s) > 0 and type(v) is int and v > 0
        }
        mismatch = not is_movie and works.numbering_mismatch(owned_by_season, totals_by_season)
        out["season_totals_mismatch"] = mismatch
        if mismatch:
            # TMDB 每一季都已收录且从第 1 集起无断档时，按文件编号口径展示各季集数
            # （13/13、15/15）；否则只展示已收集数，不编造分母、也不报假缺集。
            if totals_by_season and set(totals_by_season) <= set(owned_by_season) and all(
                    works.contiguous_from_first(owned_by_season[s]) for s in totals_by_season):
                season_totals = {str(s): max(owned_by_season[s]) for s in sorted(totals_by_season)}
                total_episodes = sum(season_totals.values())
            else:
                season_totals = {}
                total_episodes = None
        elif not is_movie and season_totals:
            owned_seasons = sorted(owned_by_season)
            if len(owned_seasons) == 1 and str(owned_seasons[0]) in season_totals:
                total_episodes = season_totals[str(owned_seasons[0])]
            elif owned_seasons and all(str(s) in season_totals for s in owned_seasons):
                total_episodes = sum(season_totals[str(s)] for s in owned_seasons)
            elif not total_episodes:
                total_episodes = sum(v for v in season_totals.values() if type(v) is int and v > 0) or None

        # 库内字幕以 Jellyfin/FastSTRM 实测为准（后台低速同步缓存，读时按文件尾巴合并）；
        # 未匹配到媒体服务器文件时保持 None，前端不猜、不把未探测当无字幕。
        out["subtitle_status"] = media_server.subtitle_status_for_files(
            list(group.get("files") or []), subtitle_inventory)
        out["genre_ids"] = gids
        out["genres"] = _clean_genres(gids)
        out["season_totals"] = season_totals
        out["total_episodes"] = total_episodes if not is_movie else None
        if not is_movie and all_subs is not None:
            out.update(self._match_tv_subscriptions(
                all_subs,
                tmdbid=int(tmdbid) if tmdbid is not None else None,
                title=str(group.get("title") or ""),
            ))
        return out

    def library(self, *, query: str | None = None, media_type: str | None = None, sort: str = "recent",
                source: str | None = None, limit: int | None = None, offset: int = 0) -> dict[str, Any]:
        """管理台媒体库：每部作品的季集、体积、海报与整理后的文件。

        limit 为空时返回全部（兼容旧调用）；管理台分页读取，``sort`` 为 recent（最近入库）或 size（体积从大到小）。
        total_groups、total_done 与 estimated_gb 始终按全部匹配的作品统计，不随分页变化。
        """
        if sort not in ("recent", "size"):
            raise ValueError("排序只能是 recent 或 size")
        if source is not None and source not in ("all", "reelay", "local"):
            raise ValueError("来源只能是 all、reelay 或 local")
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("limit 必须是非负整数")
        all_groups, has_local = self._merged_groups_cached("all")
        all_matched = _filter_cached(all_groups, query=query, media_type=media_type)
        source_counts = {
            "all": len(all_matched),
            "reelay": sum(1 for g in all_matched if g.get("source") in ("reelay", "both")),
            "local": sum(1 for g in all_matched if g.get("source") in ("local", "both")),
        }
        if not source or source == "all":
            found = all_matched
        else:
            src_groups, _ = self._merged_groups_cached(source)
            found = _filter_cached(src_groups, query=query, media_type=media_type)
        if sort == "size":
            found = sorted(found, key=lambda group: -group["bytes"])
        tail = found[max(0, offset):]
        page = tail[:limit] if limit is not None else tail
        subtitle_inventory = media_server.get_subtitle_inventory(self.store)
        tv_meta = self.store.state_get(*_TV_META_STATE, {}) or {}
        movie_meta = self.store.state_get(*_MOVIE_META_STATE, {}) or {}
        all_subs = self.store.subscriptions()
        sub_totals = {
            (int(s["tmdbid"]), int(s["season"])): int(s["total"])
            for s in all_subs
            if s.get("media_type") != "movie" and s.get("tmdbid") and s.get("total")
        }
        return {
            "groups": [
                self._enrich_group_display(
                    _web_group(group), tv_meta=tv_meta, movie_meta=movie_meta, sub_totals=sub_totals, all_subs=all_subs,
                    subtitle_inventory=subtitle_inventory,
                )
                for group in page
            ],
            "total_groups": len(found),
            "total_done": sum(group["tasks"] for group in found),
            "estimated_gb": round(sum(group["bytes"] for group in found) / 1024 ** 3, 2),
            "has_local": has_local,
            "source_counts": source_counts,
        }

    async def library_work_meta(self, *, tmdbid: int, media_type: str = "tv") -> dict[str, Any]:
        """按需补拉单部影库作品的 TMDB 元数据（剧集总集数与类型、电影同系列合集与追更状态），并持久化缓存。"""
        is_movie = media_type == "movie"
        cfg = self.get_config()
        language = str((cfg.get("tmdb") or {}).get("language") or "zh-CN")
        timeout = float((cfg.get("tmdb") or {}).get("timeout") or 10)
        tid_key = str(int(tmdbid))

        if not is_movie:
            cache = dict(self.store.state_get(*_TV_META_STATE, {}) or {})
            entry = cache.get(tid_key)
            if not isinstance(entry, dict) and tmdb.api_key():
                try:
                    with self.pipeline.scope(cfg):
                        details = await asyncio.to_thread(tmdb.tv_details, int(tmdbid), language=language, timeout=timeout)
                    season_totals = {
                        str(s["season"]): int(s["episodes"])
                        for s in details.get("seasons") or []
                        if type(s.get("season")) is int and s["season"] > 0
                        and type(s.get("episodes")) is int and s["episodes"] > 0
                    }
                    entry = {
                        "genre_ids": list(details.get("genre_ids") or []),
                        "season_totals": season_totals,
                        "total_episodes": sum(season_totals.values()) or None,
                        "status": details.get("status"),
                        "fetched_at": int(time.time()),
                    }
                    cache[tid_key] = entry
                    self.store.state_set(*_TV_META_STATE, cache)
                except Exception:  # noqa: BLE001 - TMDB 偶发超时时温和降级
                    entry = {}
            entry = entry if isinstance(entry, dict) else {}
            gids = list(entry.get("genre_ids") or [])
            sub_info = self._match_tv_subscriptions(self.store.subscriptions(), tmdbid=int(tmdbid))
            return {
                "tmdbid": int(tmdbid),
                "media_type": "tv",
                "genre_ids": gids,
                "genres": _clean_genres(gids),
                "season_totals": entry.get("season_totals") or {},
                "total_episodes": entry.get("total_episodes"),
                "status": entry.get("status"),
                **sub_info,
            }

        cache = dict(self.store.state_get(*_MOVIE_META_STATE, {}) or {})
        entry = cache.get(tid_key)
        stale = not isinstance(entry, dict) or (time.time() - float(entry.get("fetched_at") or 0) > 7 * 86400)
        if stale and tmdb.api_key():
            try:
                with self.pipeline.scope(cfg):
                    info = await asyncio.to_thread(tmdb.movie_collection, int(tmdbid), language=language, timeout=timeout)
                entry = {
                    "genre_ids": list(info.get("genre_ids") or []),
                    "collection": info.get("collection"),
                    "fetched_at": int(time.time()),
                }
                cache[tid_key] = entry
                self.store.state_set(*_MOVIE_META_STATE, cache)
            except Exception:  # noqa: BLE001 - TMDB 不可用时保留旧缓存或降级
                entry = entry if isinstance(entry, dict) else {}
        entry = entry if isinstance(entry, dict) else {}
        gids = list(entry.get("genre_ids") or [])
        collection = entry.get("collection")
        enriched_collection = None
        if isinstance(collection, dict) and collection.get("parts"):
            all_movies = self._groups(media_type="movie")
            lib_tmdb_ids = {int(g["tmdbid"]) for g in all_movies if g.get("tmdbid")}
            lib_titles = {tmdb.normalize(g["title"]) for g in all_movies if g.get("title")}
            subs = [s for s in self.store.subscriptions() if s.get("media_type") == "movie" and not s.get("finished")]
            sub_by_tmdb = {int(s["tmdbid"]): s["id"] for s in subs if s.get("tmdbid")}
            sub_by_title = {tmdb.normalize(s["title"]): s["id"] for s in subs if s.get("title")}
            today = time.strftime("%Y-%m-%d")
            parts = []
            owned_count = 0
            for part in collection["parts"]:
                ptid = int(part["tmdbid"])
                norm = tmdb.normalize(part.get("title") or "")
                in_lib = ptid in lib_tmdb_ids or (bool(norm) and norm in lib_titles)
                if in_lib:
                    owned_count += 1
                sub_id = sub_by_tmdb.get(ptid) or (sub_by_title.get(norm) if norm else None)
                rel = str(part.get("release_date") or "")
                upcoming = (not rel) or (rel > today)
                parts.append({
                    **part,
                    "in_library": in_lib,
                    "is_current": ptid == int(tmdbid),
                    "subscribed": sub_id is not None,
                    "subscription_id": sub_id,
                    "upcoming": upcoming,
                })
            enriched_collection = {
                "id": collection.get("id"),
                "name": collection.get("name") or "",
                "owned_count": owned_count,
                "total_count": len(parts),
                "parts": parts,
            }
        return {
            "tmdbid": int(tmdbid),
            "media_type": "movie",
            "genre_ids": gids,
            "genres": _clean_genres(gids),
            "collection": enriched_collection,
        }

    async def delete_library_work(
        self,
        *,
        title: str,
        year: int | None = None,
        tmdbid: int | None = None,
        media_type: str | None = None,
        tmdb_kind: str | None = None,
        season: int | None = None,
        delete_cloud_files: bool = True,
    ) -> dict[str, Any]:
        """安全删除 Reelay 入库记录，并默认把该作品对应的精确网盘文件移入 115 回收站。

        - 按与 ``group_library`` 一致的身份规则匹配已入库任务（优先 ``tmdbid`` + ``kind``，否则规范片名 + 年份）。
        - 指定 ``season`` 时只删除该季的文件与去重记录，跨季合集不会误删其他季。
        - 若开启 ``delete_cloud_files``，先成功移入网盘回收站后再清理本地入库与去重记录，避免网盘失败导致账实不符。
        """
        clean_title = (title or "").strip()
        if not clean_title and not tmdbid:
            raise ValueError("需要提供片名或 TMDB 编号")
        req_kind = tmdb_kind if tmdb_kind in ("movie", "tv") else (
            "movie" if media_type == "movie" else ("tv" if media_type in ("tv", "anime", "variety", "documentary") else None)
        )
        norm_title = tmdb.normalize(clean_title) if clean_title else ""
        replaced = self.store.replaced_file_keys()
        full_task_ids: list[str] = []
        partial_removals: list[tuple[str, list[str]]] = []
        files_by_provider: dict[str, list[str]] = {}
        samples_by_provider: dict[str, list[str]] = {}
        seen_dir_hints: dict[str, set[str]] = {}

        for snap in self.store.done_snapshots():
            tid = snap.get("task_id")
            if not tid:
                continue
            p = snap.get("parsed") or {}
            if not p.get("title"):
                continue
            kept, all_removed = library.kept_files(snap, replaced)
            if all_removed:
                continue
            meta = snap.get("meta") or {}
            raw = p.get("raw_fields") or {}
            snap_kind = "tv" if media.is_episodic(p, meta.get("tmdb")) else "movie"
            if req_kind and snap_kind != req_kind:
                continue
            snap_tmdbid = raw.get("tmdbid")
            if tmdbid is not None:
                if snap_tmdbid is None or int(snap_tmdbid) != int(tmdbid):
                    continue
            else:
                if tmdb.normalize(p["title"]) != norm_title:
                    continue
                snap_year = p.get("year") or None
                if year is not None and snap_year is not None and int(snap_year) != int(year):
                    continue

            storage = meta.get("storage") or {}
            provider = str(storage.get("provider") or runtime.storage_name(None, self.pipeline.cfg))
            plan_dirs = {
                str(item["src_id"]): str(item.get("target_dir") or "")
                for item in (meta.get("organize") or {}).get("plan") or ()
                if isinstance(item, dict) and item.get("src_id") is not None
            }

            def _record_samples(prov_name: str, ids: list[str], dirs_map: dict[str, str], task_key: str) -> None:
                if not ids:
                    return
                seen = seen_dir_hints.setdefault(prov_name, set())
                bucket = samples_by_provider.setdefault(prov_name, [])
                for fid in ids:
                    hint = dirs_map.get(fid) or f"task:{task_key}"
                    if hint not in seen:
                        seen.add(hint)
                        bucket.append(fid)

            if season is None:
                fids = [str(f["id"]) for f in kept if isinstance(f, dict) and f.get("id") is not None]
                if not fids:
                    fids = [
                        str(item["src_id"])
                        for item in (meta.get("organize") or {}).get("plan") or ()
                        if isinstance(item, dict) and item.get("src_id") is not None
                    ]
                full_task_ids.append(str(tid))
                if fids:
                    files_by_provider.setdefault(provider, []).extend(fids)
                    _record_samples(provider, fids, plan_dirs, str(tid))
            else:
                if kept:
                    in_season = [f for f in kept if _file_season(snap, f) == season]
                    other_season = [f for f in kept if _file_season(snap, f) != season]
                    if not in_season:
                        continue
                    fids = [str(f["id"]) for f in in_season if isinstance(f, dict) and f.get("id") is not None]
                    if other_season:
                        partial_removals.append((str(tid), fids))
                    else:
                        full_task_ids.append(str(tid))
                    if fids:
                        files_by_provider.setdefault(provider, []).extend(fids)
                        _record_samples(provider, fids, plan_dirs, str(tid))
                else:
                    pairs = (storage.get("manifest") or {}).get("pairs") or ()
                    seasons = {int(pair[0]) for pair in pairs if isinstance(pair, (list, tuple)) and len(pair) == 2}
                    if not seasons and type(p.get("season")) is int:
                        seasons = {int(p["season"])}
                    if season not in seasons:
                        continue
                    full_task_ids.append(str(tid))

        if not full_task_ids and not partial_removals:
            raise NotFoundError("未找到对应的 Reelay 入库记录（本地扫描项请直接在媒体库或网盘处理）")

        trashed_ids: list[str] = []
        missing_ids: list[str] = []
        pruned_dirs: list[str] = []
        if delete_cloud_files and files_by_provider:
            self.pipeline.reload_config()
            cfg = self.pipeline.cfg
            stop_cids = {str(cid).strip() for cid in (self.pipeline.save_dirs or {}).values() if str(cid).strip()}
            for prov, raw_ids in files_by_provider.items():
                dedup_ids = list(dict.fromkeys(raw_ids))
                if not dedup_ids:
                    continue
                storage = self.pipeline.reg.providers.get("storage", {}).get(prov)
                if storage is None or not hasattr(storage, "trash_files"):
                    raise ConflictError(f"当前存储（{prov}）不支持移入回收站，请勾选仅清理本地记录或前往网盘手动删除")
                cooldown.pull(self.services, storage)
                try:
                    with self.pipeline.scope(cfg):
                        if hasattr(storage, "trash_files_and_prune"):
                            res = await asyncio.to_thread(
                                storage.trash_files_and_prune,
                                dedup_ids,
                                stop_cids=stop_cids,
                                sample_ids=samples_by_provider.get(prov) or dedup_ids[:10],
                            )
                        else:
                            res = await asyncio.to_thread(storage.trash_files, dedup_ids)
                except Exception as exc:
                    raise ConflictError(f"移入网盘回收站失败，未清理本地记录：{exc}") from exc
                finally:
                    cooldown.push(self.services, storage)
                trashed_ids.extend(res.get("trashed") or [])
                missing_ids.extend(res.get("missing") or [])
                pruned_dirs.extend(res.get("pruned_dirs") or [])

        scope_text = f"第 {season} 季" if season is not None else "全部记录"
        cloud_text = "并已将对应网盘文件移入回收站" if delete_cloud_files else "（保留网盘文件）"
        reason = f"管理台手动删除入库记录（{clean_title or tmdbid} · {scope_text}）{cloud_text}"
        purged = self.store.purge_done_tasks(full_task_ids, reason=reason)
        partial_updated = 0
        for tid, fids in partial_removals:
            if self.store.mark_done_task_files_removed(tid, fids, season=season, reason=reason):
                partial_updated += 1

        return {
            "ok": True,
            "deleted_tasks": purged,
            "updated_tasks": partial_updated,
            "trashed_files": len(trashed_ids),
            "missing_files": len(missing_ids),
            "pruned_dirs": len(pruned_dirs),
            "cloud_deleted": delete_cloud_files,
        }

    async def reconcile_library_work(
        self,
        *,
        title: str,
        year: int | None = None,
        tmdbid: int | None = None,
        media_type: str | None = None,
        tmdb_kind: str | None = None,
        season: int | None = None,
    ) -> dict[str, Any]:
        """按 115 网盘当前实际文件校准单部作品的 Reelay 本地台账与去重占位。

        仅列举该作品在 115 对应的目标目录（同目录缓存复用、不扫全盘）；
        确认已在 115 删除/移走的文件从本地台账与集级去重中剔除，保留仍在 115 的文件不动。
        """
        clean_title = (title or "").strip()
        if not clean_title and not tmdbid:
            raise ValueError("需要提供片名或 TMDB 编号")
        req_kind = tmdb_kind if tmdb_kind in ("movie", "tv") else (
            "movie" if media_type == "movie" else ("tv" if media_type in ("tv", "anime", "variety", "documentary") else None)
        )
        norm_title = tmdb.normalize(clean_title) if clean_title else ""
        replaced = self.store.replaced_file_keys()

        matched_snaps: list[tuple[str, dict[str, Any], list[dict[str, Any]], str]] = []
        for snap in self.store.done_snapshots():
            tid = snap.get("task_id")
            if not tid:
                continue
            p = snap.get("parsed") or {}
            if not p.get("title"):
                continue
            kept, all_removed = library.kept_files(snap, replaced)
            if all_removed or not kept:
                continue
            meta = snap.get("meta") or {}
            raw = p.get("raw_fields") or {}
            snap_kind = "tv" if media.is_episodic(p, meta.get("tmdb")) else "movie"
            if req_kind and snap_kind != req_kind:
                continue
            snap_tmdbid = raw.get("tmdbid")
            if tmdbid is not None:
                if snap_tmdbid is None or int(snap_tmdbid) != int(tmdbid):
                    continue
            else:
                if tmdb.normalize(p["title"]) != norm_title:
                    continue
                snap_year = p.get("year") or None
                if year is not None and snap_year is not None and int(snap_year) != int(year):
                    continue
            if season is not None:
                kept = [f for f in kept if _file_season(snap, f) == season]
                if not kept:
                    continue
            storage_meta = meta.get("storage") or {}
            provider = str(storage_meta.get("provider") or runtime.storage_name(None, self.pipeline.cfg))
            matched_snaps.append((str(tid), snap, kept, provider))

        if not matched_snaps:
            raise NotFoundError("未找到对应的 Reelay 入库记录（本地扫描项请直接在媒体库扫描刷新）")

        self.pipeline.reload_config()
        cfg = self.pipeline.cfg

        def _probe_sync() -> tuple[list[str], list[tuple[str, list[str], set[tuple[int, int]]]], int, int]:
            drive_cache: dict[str, Any] = {}
            dir_cache: dict[tuple[int, str], list[dict[str, Any]] | None] = {}
            path_cid_cache: dict[tuple[int, str, str], str | None] = {}

            def get_drive(prov_name: str) -> Any:
                if prov_name not in drive_cache:
                    st = self.pipeline.reg.providers.get("storage", {}).get(prov_name)
                    if st is None or not hasattr(st, "library"):
                        raise ConflictError(f"当前存储（{prov_name}）不支持目录校准")
                    cooldown.pull(self.services, st)
                    try:
                        with self.pipeline.scope(cfg):
                            drive_cache[prov_name] = (st, st.library())
                    except Exception as exc:
                        cooldown.push(self.services, st)
                        raise ConflictError(f"连接网盘校准失败：{exc}") from exc
                return drive_cache[prov_name][1]

            def list_cid(drive: Any, cid: str) -> list[dict[str, Any]] | None:
                key = (id(drive), str(cid))
                if key not in dir_cache:
                    try:
                        arg: Any = int(cid) if str(cid).isdigit() else cid
                        dir_cache[key] = list(drive.iterdir(arg))
                    except FileNotFoundError:
                        dir_cache[key] = None
                return dir_cache[key]

            def resolve_dir_files(drive: Any, base_cid: str, rel_dir: str) -> tuple[set[str], set[str]]:
                clean_rel = rel_dir.strip().strip("/")
                key = (id(drive), str(base_cid), clean_rel)
                if key not in path_cid_cache:
                    cur_cid: str | None = str(base_cid)
                    if clean_rel:
                        for seg in clean_rel.split("/"):
                            if not seg:
                                continue
                            entries = list_cid(drive, cur_cid)
                            if entries is None:
                                cur_cid = None
                                break
                            child = next(
                                (e for e in entries if (e.get("is_dir") or e.get("is_directory")) and str(e.get("name") or "") == seg),
                                None,
                            )
                            if not child or child.get("id") is None:
                                cur_cid = None
                                break
                            cur_cid = str(child["id"])
                    path_cid_cache[key] = cur_cid
                tcid = path_cid_cache[key]
                if tcid is None:
                    return set(), set()
                entries = list_cid(drive, tcid)
                if entries is None:
                    return set(), set()
                files = [e for e in entries if not (e.get("is_dir") or e.get("is_directory"))]
                return (
                    {str(e.get("id")) for e in files if e.get("id") is not None},
                    {str(e.get("name") or "") for e in files if e.get("name")},
                )

            full_purge: list[str] = []
            partial: list[tuple[str, list[str], set[tuple[int, int]]]] = []
            checked_files = 0
            alive_files = 0
            try:
                save_dirs = self.pipeline.save_dirs or {}
                for tid, snap, kept, prov_name in matched_snaps:
                    drive = get_drive(prov_name)
                    full_ctx = self.store.get_task(tid)
                    meta = (full_ctx.meta if full_ctx else None) or (snap.get("meta") or {})
                    org = meta.get("organize") or {}
                    base_cid = org.get("base_cid")
                    if base_cid is None and full_ctx is not None:
                        base_cid = full_ctx.save_dir_cid
                    if base_cid is None:
                        alias = (full_ctx.save_dir_alias if full_ctx else None) or snap.get("save_dir_alias")
                        if alias and alias in save_dirs:
                            base_cid = save_dirs[alias]
                    plan_by_id = {
                        str(item["src_id"]): item
                        for item in (org.get("plan") or ())
                        if isinstance(item, dict) and item.get("src_id") is not None
                    }
                    missing_ids: list[str] = []
                    missing_eps: set[tuple[int, int]] = set()
                    for f in kept:
                        if not isinstance(f, dict) or f.get("id") is None:
                            continue
                        fid = str(f["id"])
                        checked_files += 1
                        pitem = plan_by_id.get(fid)
                        exists = False
                        if pitem is not None and base_cid is not None:
                            live_ids, live_names = resolve_dir_files(drive, str(base_cid), str(pitem.get("target_dir") or ""))
                            tname = str(pitem.get("target_name") or "")
                            exists = (fid in live_ids) or (bool(tname) and tname in live_names)
                        elif hasattr(drive, "get_attr"):
                            try:
                                arg_id: Any = int(fid) if fid.isdigit() else fid
                                drive.get_attr(arg_id)
                                exists = True
                            except FileNotFoundError:
                                exists = False
                        else:
                            exists = True

                        if exists:
                            alive_files += 1
                        else:
                            missing_ids.append(fid)
                            fname = str((pitem or {}).get("target_name") or f.get("name") or "")
                            parsed_pairs, _ = media.parse_episodes_in_filename(fname)
                            if parsed_pairs:
                                for s_num, e_num in parsed_pairs:
                                    missing_eps.add((int(s_num), int(e_num)))
                            else:
                                s_guess = _file_season(snap, f)
                                p_eps = (snap.get("parsed") or {}).get("episodes") or []
                                if s_guess is not None and len(kept) == 1 and len(p_eps) == 1:
                                    missing_eps.add((int(s_guess), int(p_eps[0])))

                    if not missing_ids:
                        continue
                    # 只有本任务全部留存文件均不在 115 时才整条撤回；否则按文件粒度标记移除并释放对应集号去重
                    all_kept_total = len(library.kept_files(snap, replaced)[0])
                    if len(missing_ids) >= all_kept_total:
                        full_purge.append(tid)
                    else:
                        partial.append((tid, missing_ids, missing_eps))
                return full_purge, partial, checked_files, alive_files
            finally:
                for st, _drv in drive_cache.values():
                    cooldown.push(self.services, st)

        full_purge, partial, checked_files, alive_files = await asyncio.to_thread(_probe_sync)
        reason = f"按 115 实际目录校准移除不存在文件（{clean_title or tmdbid}）"
        purged = self.store.purge_done_tasks(full_purge, reason=reason)
        partial_updated = 0
        removed_files = checked_files - alive_files
        for tid, fids, eps in partial:
            if self.store.mark_done_task_files_removed(tid, fids, episodes=eps or None, reason=reason):
                partial_updated += 1

        if full_purge or partial:
            from .. import media_server

            touched_ids = [*full_purge, *(tid for tid, _, _ in partial)]
            media_server.dismiss_landing_alerts(self.store, touched_ids)

        return {
            "ok": True,
            "checked_files": checked_files,
            "removed_files": removed_files,
            "remaining_files": alive_files,
            "deleted_tasks": purged,
            "updated_tasks": partial_updated,
        }

    def library_query(self, *, query: str | None = None, media_type: str | None = None,
                      min_resolution: str | None = None, origin_country: str | None = None,
                      genre_id: int | None = None, source: str | None = None, limit: int = 30) -> dict[str, Any]:
        """媒体库问答（MCP、对话助手）：按类型（动漫按 TMDB 动画题材判断）、最低清晰度、地区、题材与来源筛选。"""
        found = library.filter_library(self._groups(query, source=source), media_type=media_type,
                                       min_resolution=min_resolution, origin_country=origin_country,
                                       genre_id=genre_id, source=source)
        return {"total": len(found), "items": found[:max(1, min(limit, 100))]}

    def missing_episodes(self, title: str | None = None) -> dict[str, Any]:
        report = self.pipeline.query("episode_report") or {}
        return {"checked_on": report.get("date"),
                "items": library.missing(report, self.pipeline.known_series(), title or None)}

    def stats(self, days: int = 30) -> dict[str, Any]:
        """统计页：各状态任务数与已入库的估算体积（全部），最近 days 天按天的任务数与任务最多的片名。"""
        data = self.store.task_stats(time.time() - days * 86400)
        sizes = [release.size_bytes(value) or 0 for value in data.pop("done_sizes")]
        return {"counts": self.store.counts_by_state(), **data,
                "estimated_done_gb": round(sum(sizes) / 1024 ** 3, 2)}
