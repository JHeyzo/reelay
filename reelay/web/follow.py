"""追剧订阅与「不再接收」的作品（用户数据，存在数据库里）。"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel


class SubscriptionPayload(BaseModel):
    id: int | None = None  # 已有订阅的 ID；取消、继续订阅时可以只给它
    title: str = ""
    season: int | None = None
    tmdbid: int | None = None
    total: int | None = None
    auto: bool = True
    media_type: str | None = None


class TextPayload(BaseModel):
    text: str


class IgnoredWorkPayload(BaseModel):
    id: int | None = None
    title: str = ""
    tmdbid: int | None = None
    kind: str | None = None


class WatchedPayload(BaseModel):
    id: int | None = None
    title: str = ""
    season: int | None = None
    tmdbid: int | None = None
    watched: bool = True


class AutoBackfillPayload(BaseModel):
    id: int | None = None
    title: str = ""
    season: int | None = None
    tmdbid: int | None = None
    enabled: bool = False


class BackfillPayload(BaseModel):
    episodes: list[int] | None = None
    source: str = "all"
    save_dir_alias: str | None = None
    probe_trackers: bool = True


class MediaServerTestPayload(BaseModel):
    base_url: str | None = None
    api_key: str | None = None
    use_proxy: bool | None = None
    type: str | None = None


class DownstreamTriggerPayload(BaseModel):
    moviepilot: bool = True
    jellyfin: bool = True
    delay_jellyfin_sec: int | None = None
    use_landing_paths: bool = False


class LandingDismissPayload(BaseModel):
    task_ids: list[str] | None = None


class MoviePilotTestPayload(BaseModel):
    base_url: str | None = None
    sync_path: str | None = None
    api_token: str | None = None
    use_proxy: bool | None = None


def router(service) -> APIRouter:
    api = APIRouter()

    def item(payload: BaseModel) -> dict:
        data = payload.model_dump()
        return {"id": data["id"]} if data.get("id") is not None else data

    @api.get("/api/subscriptions")
    async def subscriptions():
        return service.list_subscriptions()

    @api.post("/api/subscriptions")
    async def add_subscription(payload: SubscriptionPayload):
        return await service.add_subscription(payload.model_dump(exclude={"id"}))

    @api.post("/api/subscriptions/resolve")
    async def resolve(payload: TextPayload):
        return await service.resolve_subscription(payload.text)

    @api.post("/api/subscriptions/from-task/{task_id}")
    async def subscribe_from_task(task_id: str):
        return await service.subscribe_from_task(task_id)

    @api.post("/api/subscriptions/reopen")
    async def reopen(payload: SubscriptionPayload):
        service.reopen_subscription(item(payload))
        return {"ok": True}

    @api.post("/api/subscriptions/watched")
    async def mark_watched(payload: WatchedPayload):
        return service.set_subscription_watched(item(payload), payload.watched)

    @api.post("/api/subscriptions/auto-backfill")
    async def set_auto_backfill(payload: AutoBackfillPayload):
        return service.set_subscription_auto_backfill(item(payload), payload.enabled)

    @api.get("/api/subscriptions/{subscription_id}/backfill-preview")
    async def backfill_preview(subscription_id: int):
        return await service.preview_subscription_backfill(subscription_id)

    @api.post("/api/subscriptions/{subscription_id}/backfill")
    async def run_backfill(subscription_id: int, payload: BackfillPayload):
        return await service.backfill_subscription(
            subscription_id,
            episodes=payload.episodes,
            source=payload.source,
            save_dir_alias=payload.save_dir_alias,
            probe_trackers=payload.probe_trackers,
        )

    @api.post("/api/subscriptions/sync-watched")
    async def sync_watched():
        return await service.sync_watched_subscriptions()

    @api.post("/api/media-server/test")
    async def test_media_server(payload: MediaServerTestPayload):
        return await service.test_media_server(
            base_url=payload.base_url,
            api_key=payload.api_key,
            use_proxy=payload.use_proxy,
            server_type=payload.type,
        )

    @api.get("/api/downstream/status")
    async def downstream_status():
        return service.downstream_status()

    @api.post("/api/downstream/trigger")
    async def trigger_downstream(payload: DownstreamTriggerPayload):
        return await service.trigger_downstream_sync(
            moviepilot=payload.moviepilot,
            jellyfin=payload.jellyfin,
            delay_jellyfin_sec=payload.delay_jellyfin_sec,
            use_landing_paths=payload.use_landing_paths,
        )

    @api.post("/api/downstream/test-moviepilot")
    async def test_moviepilot(payload: MoviePilotTestPayload):
        return await service.test_moviepilot_sync(
            base_url=payload.base_url,
            sync_path=payload.sync_path,
            api_token=payload.api_token,
            use_proxy=payload.use_proxy,
        )

    @api.post("/api/media-server/verify-landing")
    async def verify_landing():
        return await service.verify_jellyfin_landing()

    @api.post("/api/media-server/landing/dismiss")
    async def dismiss_landing(payload: LandingDismissPayload):
        return service.dismiss_landing_alerts(payload.task_ids)

    @api.post("/api/subscriptions/remove")
    async def remove(payload: SubscriptionPayload):
        await service.remove_subscription(item(payload))
        return {"ok": True}

    @api.post("/api/subscriptions/suggestions/dismiss")
    async def dismiss_suggestion(payload: SubscriptionPayload):
        service.dismiss_suggestion(payload.model_dump(exclude={"id"}))
        return {"ok": True}

    @api.get("/api/ignored-works")
    async def ignored_works():
        return service.list_ignored_works()

    @api.post("/api/ignored-works/from-task/{task_id}")
    async def ignore_from_task(task_id: str):
        return await service.ignore_work(task_id)

    @api.post("/api/ignored-works/remove")
    async def unignore(payload: IgnoredWorkPayload):
        await service.unignore_work(item(payload))
        return {"ok": True}

    return api
