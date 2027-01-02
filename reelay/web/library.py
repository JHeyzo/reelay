"""媒体库与统计。"""
from __future__ import annotations

import asyncio
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from ..core.service import ConflictError, NotFoundError

MAX_ARTWORK_BYTES = 20 * 1024 * 1024
ARTWORK_EXECUTOR_WORKERS = 2


def create_artwork_executor() -> ThreadPoolExecutor:
    """海报文件读取专用小容量线程池，避免异常慢盘拖死默认线程池。"""
    return ThreadPoolExecutor(max_workers=ARTWORK_EXECUTOR_WORKERS, thread_name_prefix="reelay-artwork")


class LibraryDeleteRequest(BaseModel):
    title: str
    year: int | None = None
    tmdbid: int | None = None
    media_type: str | None = None
    tmdb_kind: str | None = None
    season: int | None = None
    delete_cloud_files: bool = True


def _matches_magic(data: bytes, mime: str) -> bool:
    if mime == "image/jpeg":
        return len(data) >= 3 and data[:3] == b"\xff\xd8\xff"
    if mime == "image/png":
        return len(data) >= 8 and data[:8] == b"\x89PNG\r\n\x1a\n"
    if mime == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def _read_artwork_safe(root: Path, rel_parts: tuple[str, ...], mime: str) -> bytes | None:
    """从可信根目录 fd 开始逐层 O_NOFOLLOW 打开海报，校验文件类型、大小与光栅图魔数。"""
    if not rel_parts or any(p in ("", ".", "..") or "/" in p or "\\" in p for p in rel_parts):
        return None
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    step_dir_flags = dir_flags | getattr(os, "O_NOFOLLOW", 0)
    file_flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    dir_fd = -1
    file_fd = -1
    try:
        dir_fd = os.open(root, dir_flags)
        for part in rel_parts[:-1]:
            next_fd = os.open(part, step_dir_flags, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = next_fd
        file_fd = os.open(rel_parts[-1], file_flags, dir_fd=dir_fd)
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > MAX_ARTWORK_BYTES:
            return None
        with os.fdopen(file_fd, "rb") as fh:
            file_fd = -1
            data = fh.read(MAX_ARTWORK_BYTES + 1)
        if not data or len(data) > MAX_ARTWORK_BYTES or not _matches_magic(data, mime):
            return None
        return data
    except OSError:
        return None
    finally:
        if file_fd >= 0:
            os.close(file_fd)
        if dir_fd >= 0:
            os.close(dir_fd)


def _resolve_and_read_artwork(service, token: str) -> tuple[bytes, str] | None:
    resolved = service.pipeline.external_artwork(token)
    if resolved is None:
        return None
    root, rel_parts, mime = resolved
    data = _read_artwork_safe(root, rel_parts, mime)
    if data is None:
        return None
    return data, mime


def router(service, *, artwork_executor: ThreadPoolExecutor | None = None) -> APIRouter:
    api = APIRouter()

    @api.get("/api/library")
    async def library(q: str | None = None, media_type: str | None = None, sort: str = "recent",
                      source: str | None = None,
                      limit: int | None = Query(default=None, ge=1, le=1000), offset: int = Query(default=0, ge=0)):
        """已入库作品，按作品汇总后返回，与 MCP 的 search_library 同一套汇总。不带 limit 时返回全部；
        管理台带 limit/offset 分页读取（total_groups 是全部匹配的作品数）。"""
        return service.library(query=q, media_type=media_type, sort=sort, source=source, limit=limit, offset=offset)

    @api.get("/api/library/meta")
    async def library_meta(
        tmdbid: int = Query(..., ge=1),
        media_type: str = Query(default="tv"),
    ):
        """按需补拉单部影库作品的 TMDB 元数据（剧集各季总集数/类型、电影同系列合集与追更状态），并缓存到本地。"""
        try:
            return await service.library_work_meta(tmdbid=tmdbid, media_type=media_type)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @api.post("/api/library/delete")
    async def delete_library_work(req: LibraryDeleteRequest):
        """安全删除入库错误的影视记录，并默认把对应网盘文件移入 115 回收站。"""
        try:
            return await service.delete_library_work(
                title=req.title,
                year=req.year,
                tmdbid=req.tmdbid,
                media_type=req.media_type,
                tmdb_kind=req.tmdb_kind,
                season=req.season,
                delete_cloud_files=req.delete_cloud_files,
            )
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @api.post("/api/library/reconcile")
    async def reconcile_library_work(req: LibraryDeleteRequest):
        """按 115 实际目录校准单部作品台账与去重占位（只剔除网盘已不存在的文件）。"""
        try:
            return await service.reconcile_library_work(
                title=req.title,
                year=req.year,
                tmdbid=req.tmdbid,
                media_type=req.media_type,
                tmdb_kind=req.tmdb_kind,
                season=req.season,
            )
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @api.get("/api/library/artwork/{token}")
    async def artwork(token: str):
        """本地影视库刮削海报/背景图的安全代理：逐层 O_NOFOLLOW 打开、校验光栅魔数、在独立线程池执行 I/O。"""
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(artwork_executor, _resolve_and_read_artwork, service, token)
        if result is None:
            raise HTTPException(status_code=404, detail="图片不存在")
        data, mime = result
        return Response(
            content=data,
            media_type=mime,
            headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
        )

    @api.get("/api/stats")
    async def stats(days: int = Query(default=30, ge=1, le=365)):
        return service.stats(days)

    return api
