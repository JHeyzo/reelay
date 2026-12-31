"""聚合搜片与外部资源源包导入管理台 API（通用协议，零特定站点硬编码）。"""
from __future__ import annotations

from fastapi import APIRouter, File, Query, UploadFile
from pydantic import BaseModel, Field


class MediaSubmitPayload(BaseModel):
    source: str
    id: str
    item_ids: list[str] = Field(default_factory=list)
    save_dir_alias: str | None = None
    season: int | None = None
    replace_task_id: str | None = None
    # 多集包勾选只要的集数（搜片页展开集号 chips 时传）；不传 = 整包
    wanted_episodes: list[int] | None = None
    wanted_pairs: list[list[int]] | None = None


class SourceImportUrlPayload(BaseModel):
    url: str
    token: str | None = None
    use_proxy: bool = True
    remember: bool = True


def router(service) -> APIRouter:
    api = APIRouter()

    @api.get("/api/search/sources")
    async def media_sources():
        return {"sources": await service.media_sources()}

    @api.get("/api/search")
    async def media_search(
        q: str = Query(default="", max_length=200),
        source: str = Query(default="all", max_length=64),
    ):
        return await service.media_search(q, source=source)

    @api.get("/api/search/resource/{source}/{resource_id}")
    async def media_resource(source: str, resource_id: str):
        return await service.media_resource(source, resource_id)

    @api.post("/api/search/submit")
    async def media_submit(payload: MediaSubmitPayload):
        return await service.media_submit(
            payload.source,
            payload.id,
            payload.item_ids,
            save_dir_alias=payload.save_dir_alias,
            season=payload.season,
            replace_task_id=payload.replace_task_id,
            wanted_episodes=payload.wanted_episodes,
            wanted_pairs=payload.wanted_pairs,
        )

    @api.post("/api/search/probe")
    async def media_probe(payload: dict):
        source = str(payload.get("source") or "").strip()
        rid = str(payload.get("id") or "").strip()
        raw_ids = payload.get("item_ids") or []
        item_ids = [str(v).strip() for v in raw_ids if str(v).strip()] if isinstance(raw_ids, list) else []
        return await service.media_probe(source, rid, item_ids)

    @api.post("/api/sources/import-url")
    async def import_from_url(payload: SourceImportUrlPayload):
        return await service.import_sources_from_url(
            payload.url,
            token=payload.token,
            use_proxy=payload.use_proxy,
            remember=payload.remember,
        )

    @api.post("/api/sources/upload")
    async def upload_bundle(file: UploadFile = File(...)):
        data = await file.read()
        return await service.import_sources_bytes(file.filename or "upload.yaml", data)

    @api.get("/api/sources/plugins")
    async def list_plugins():
        return {"plugins": service.list_external_plugins()}

    @api.delete("/api/sources/plugins/{name}")
    async def delete_plugin(name: str):
        return service.delete_external_plugin(name)

    return api
