"""通用存储接口：按当前默认存储 Provider 列出网盘子目录/文件，以及安全的重命名与移入回收站。"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..core import cooldown, runtime
from ..core.contracts import StorageBrowseError


class StorageRenameRequest(BaseModel):
    id: str
    name: str


class StorageTrashRequest(BaseModel):
    ids: list[str]


def _default_storage(service):
    pipeline = service.pipeline
    pipeline.reload_config()
    cfg = pipeline.cfg
    storage = pipeline.reg.get_provider("storage", runtime.storage_name(None, cfg))
    return pipeline, cfg, storage


def router(service) -> APIRouter:
    api = APIRouter()

    @api.get("/api/storage/dirs")
    async def storage_dirs(cid: str | None = Query(default=None), offset: int = Query(default=0, ge=0),
                           limit: int = Query(default=100, ge=1, le=1000),
                           include_files: bool = Query(default=False)):
        """选目录或浏览网盘：列出 cid 下的子目录（可选附带文件）；错误不伪装成空目录。"""
        pipeline, cfg, storage = _default_storage(service)
        if not hasattr(storage, "browse"):
            raise HTTPException(status_code=409, detail=f"存储 {storage.name} 不支持浏览目录")
        target = getattr(storage, "root_dir_id", "0") if cid is None else cid
        if not target or target != target.strip() or any(ord(ch) < 32 for ch in target) or ":" in target:
            raise HTTPException(status_code=422, detail="目录 ID 格式无效")
        if hasattr(storage, "validate_dir_id"):
            try:
                target = storage.validate_dir_id(target)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        cooldown.pull(service.services, storage)
        try:
            with pipeline.scope(cfg):  # 代理、限流等系统配置在线程里同样可用（to_thread 会带上当前作用域）
                if include_files:
                    return await asyncio.to_thread(storage.browse, target, offset, limit, include_files=True)
                return await asyncio.to_thread(storage.browse, target, offset, limit)
        except StorageBrowseError as exc:
            return JSONResponse(status_code=exc.status, content={"detail": str(exc), "code": exc.code})
        finally:
            cooldown.push(service.services, storage)

    @api.post("/api/storage/rename")
    async def storage_rename(req: StorageRenameRequest):
        """重命名网盘中的文件或目录。"""
        pipeline, cfg, storage = _default_storage(service)
        if not hasattr(storage, "rename_item"):
            raise HTTPException(status_code=409, detail=f"存储 {storage.name} 不支持重命名")
        cooldown.pull(service.services, storage)
        try:
            with pipeline.scope(cfg):
                return await asyncio.to_thread(storage.rename_item, req.id, req.name)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except Exception as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        finally:
            cooldown.push(service.services, storage)

    @api.post("/api/storage/trash")
    async def storage_trash(req: StorageTrashRequest):
        """将指定的网盘文件或目录移入回收站（不做永久删除）。"""
        if not req.ids:
            raise HTTPException(status_code=422, detail="请选择要删除的文件或目录")
        pipeline, cfg, storage = _default_storage(service)
        if not hasattr(storage, "trash_files"):
            raise HTTPException(status_code=409, detail=f"存储 {storage.name} 不支持移入回收站")
        cooldown.pull(service.services, storage)
        try:
            with pipeline.scope(cfg):
                return await asyncio.to_thread(storage.trash_files, req.ids)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except Exception as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        finally:
            cooldown.push(service.services, storage)

    return api
