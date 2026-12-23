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
        )

    @api.post("/api/yysub/poll-now")
    async def poll_now():
        return await service.yysub_poll_now()

    return api
