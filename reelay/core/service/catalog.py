"""媒体库：已入库作品的汇总（管理台媒体库页、MCP 与对话助手共用同一套汇总）、缺集情况与统计。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from .. import cooldown, library, media, release, runtime, tmdb
from .base import ConflictError, NotFoundError, ServiceBase

# 管理台媒体库页每部作品需要的字段
_WEB_FIELDS = ("title", "media_type", "tmdb_kind", "year", "tmdbid", "episodes", "episode_pairs", "tasks", "bytes",
               "poster_path", "backdrop_path", "rating", "rating_source", "overview", "save_dir_alias", "files",
               "updated_at", "resolution", "release", "origin_country", "genre_ids", "source", "storage_kind")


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


class CatalogMixin(ServiceBase):
    """媒体库查询与统计。"""

    def _groups(self, query: str | None = None, media_type: str | None = None,
                source: str | None = None) -> list[dict[str, Any]]:
        """全部已入库作品按作品汇总（含启用的外部影视库），先按全量建身份与别名再按来源/查询过滤。"""
        reelay_groups = library.group_library(self.store.done_snapshots(), self.store.replaced_file_keys())
        external_groups = self.pipeline.external_library_groups()
        return library.merge_library_groups(reelay_groups, external_groups,
                                            query=query, media_type=media_type, source=source)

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
        reelay_groups = library.group_library(self.store.done_snapshots(), self.store.replaced_file_keys())
        external_groups = self.pipeline.external_library_groups()
        all_matched = library.merge_library_groups(
            reelay_groups, external_groups, query=query, media_type=media_type, source="all",
        )
        source_counts = {
            "all": len(all_matched),
            "reelay": sum(1 for g in all_matched if g.get("source") in ("reelay", "both")),
            "local": sum(1 for g in all_matched if g.get("source") in ("local", "both")),
        }
        found = (
            all_matched
            if not source or source == "all"
            else library.merge_library_groups(
                reelay_groups, external_groups, query=query, media_type=media_type, source=source,
            )
        )
        if sort == "size":
            found = sorted(found, key=lambda group: -group["bytes"])
        tail = found[max(0, offset):]
        page = tail[:limit] if limit is not None else tail
        return {"groups": [{key: group.get(key) for key in _WEB_FIELDS} for group in page],
                "total_groups": len(found), "total_done": sum(group["tasks"] for group in found),
                "estimated_gb": round(sum(group["bytes"] for group in found) / 1024 ** 3, 2),
                "has_local": bool(external_groups), "source_counts": source_counts}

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
        if delete_cloud_files and files_by_provider:
            self.pipeline.reload_config()
            cfg = self.pipeline.cfg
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
                        res = await asyncio.to_thread(storage.trash_files, dedup_ids)
                except Exception as exc:
                    raise ConflictError(f"移入网盘回收站失败，未清理本地记录：{exc}") from exc
                finally:
                    cooldown.push(self.services, storage)
                trashed_ids.extend(res.get("trashed") or [])
                missing_ids.extend(res.get("missing") or [])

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
            "cloud_deleted": delete_cloud_files,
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
