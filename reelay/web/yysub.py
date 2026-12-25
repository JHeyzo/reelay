"""YYSUB（www.yysub.cc）管理台 API：状态查询、测试登录态、搜剧、拉取下载列表、一键入库与立即巡检。"""
from __future__ import annotations

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field


class YysubTestPayload(BaseModel):
    cookie: str | None = None
    base_url: str | None = None
    use_proxy: bool | None = None


class YysubSubmitPayload(BaseModel):
    rid: str
    item_ids: list[str] = Field(default_factory=list)
    save_dir_alias: str | None = None
    season: int | None = None
    replace_task_id: str | None = None


class MediaSubmitPayload(BaseModel):
    source: str
    id: str
    item_ids: list[str] = Field(default_factory=list)
    save_dir_alias: str | None = None
    season: int | None = None
    replace_task_id: str | None = None


def router(service) -> APIRouter:
    api = APIRouter()

    @api.get("/api/yysub/status")
    async def status():
        return service.yysub_status()

    @api.post("/api/yysub/test")
    async def test(payload: YysubTestPayload | None = None):
        return await service.yysub_test(
            cookie=payload.cookie if payload else None,
            base_url=payload.base_url if payload else None,
            use_proxy=payload.use_proxy if payload else None,
        )

    @api.get("/api/yysub/search")
    async def search(q: str = Query(default="", max_length=200)):
        return await service.yysub_search(q)

    @api.get("/api/yysub/resource/{rid}")
    async def resource(rid: str):
        return await service.yysub_resource(rid)

    @api.post("/api/yysub/submit")
    async def submit(payload: YysubSubmitPayload):
        return await service.yysub_submit(
            payload.rid,
            payload.item_ids,
            save_dir_alias=payload.save_dir_alias,
            season=payload.season,
            replace_task_id=payload.replace_task_id,
        )

    @api.post("/api/yysub/poll-now")
    async def poll_now():
        return await service.yysub_poll_now()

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
        )

    @api.post("/api/search/probe")
    async def media_probe(payload: dict):
        source = str(payload.get("source") or "").strip()
        rid = str(payload.get("id") or "").strip()
        raw_ids = payload.get("item_ids") or []
        item_ids = [str(v).strip() for v in raw_ids if str(v).strip()] if isinstance(raw_ids, list) else []
        return await service.media_probe(source, rid, item_ids)

    return api
