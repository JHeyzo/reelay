"""检片台：运行概况、连接状态、任务列表与任务详情。"""
from __future__ import annotations

import asyncio
import time
import logging
from typing import Any


from ... import __version__
from .. import original_names, runtime, secret_store, upgrade, versions
from ..contracts import PipelineContext, TaskState
from ..media import multi_season
from .base import ConflictError, NotFoundError, ServiceBase

log = logging.getLogger("reelay.service")


class OverviewMixin(ServiceBase):
    """运行概况与任务查询。"""

    async def update_status(self, *, force: bool = False) -> dict[str, Any]:
        """检查更新的结果，附源码部署能否一键升级与升级进度（见 core/upgrade.py）。

        检查由提供 ``update_status`` 能力的扩展完成（内置的是 update_check 插件）；没有扩展提供
        （插件关掉或被移除）时不联网，``enabled`` 为 false、``available`` 恒为 false。"""
        self.pipeline.reload_config()
        steps = await asyncio.to_thread(upgrade.status, self.store, self.config_path.parent)
        # 查询在作用域里进行（代理设置随配置读取）；作用域会带进工作线程
        result = await asyncio.to_thread(self.pipeline.query, "update_status", force=force)
        if result is None:
            return {"enabled": False, "current": __version__, "latest": None, "available": False, "url": "",
                    "notes": "", "published_at": None, "checked_at": None, "error": None,
                    "pinned": versions.pinned_version(), "docker": versions.in_docker(), "upgrade": steps}
        return {**result, "enabled": True, "upgrade": steps}

    async def start_upgrade(self) -> dict[str, Any]:
        """源码部署升级到已查到的最新正式版，在后台执行；Docker 部署与不满足条件时说明原因。"""
        self.pipeline.reload_config()
        latest = self.pipeline.query("update_cached")  # 只读上次的结果，不联网
        if latest is None:
            raise ConflictError("版本更新检查已关闭")
        if not latest["available"]:
            raise ConflictError("没有可升级的新版本")
        try:
            with self.pipeline.scope(self.pipeline.cfg):  # 读取 GitHub 的代理设置
                await asyncio.to_thread(upgrade.start, self.store, latest["latest"], data_dir=self.config_path.parent)
        except upgrade.UpgradeError as exc:
            raise ConflictError(str(exc)) from None
        return await self.update_status()

    def dashboard(self) -> dict[str, Any]:
        counts = self.store.counts_by_state()
        pending = counts.get(TaskState.PENDING_APPROVAL.value, 0) + counts.get(
            TaskState.NEED_MANUAL.value, 0
        )
        active = sum(counts.get(state.value, 0) for state in (
            TaskState.RECEIVED, TaskState.PARSED, TaskState.QUEUED,
            TaskState.SAVING, TaskState.STORED, TaskState.ORGANIZING,
        ))
        connections = self.connection_status()
        storage_key = self._default_storage_name()
        storage_conn = connections.get(storage_key) or {}
        live_ready = connections["telegram"]["configured"] and bool(storage_conn.get("configured"))
        health = self.store.health_status()
        worker = health.get("worker", {})
        source = health.get("source", {})
        live_running = (worker.get("status") == "running" and not worker.get("stale", True)
                        and source.get("status") == "connected" and not source.get("stale", True))
        self.pipeline.reload_config()
        from .. import cooldown, downstream, media_server

        landing_state = media_server.get_landing_state(self.store)
        stuck_manual = self._stuck_manual_summary()
        alerts = self.store.active_alerts()
        if alerts:
            try:
                storage = self.pipeline.reg.get_provider("storage", storage_key)
                if cooldown.supported(storage):
                    cd_saved = cooldown.saved(self.pipeline.services, storage)
                    cd_until = float(cd_saved.get("until") or 0)
                    if cd_until > time.time():
                        for al in alerts:
                            if "cooldown" in str(al.get("key") or ""):
                                al["until"] = cd_until
            except Exception:  # noqa: BLE001
                pass
        return {
            "counts": counts,
            "pending": pending,
            "active": active,
            "failed": counts.get(TaskState.FAILED.value, 0),
            "done": counts.get(TaskState.DONE.value, 0),
            "connections": connections,
            "runtime": health,
            "alerts": alerts,
            "recent": self._recent(),
            "deliveries": self.store.delivery_counts(),
            "config_revision": self.pipeline.revision,
            "mode": "live" if live_running else ("not_running" if live_ready else "not_configured"),
            "version": __version__,
            "backdrop": self.store.latest_backdrop(),  # 管理台背景：最近入库作品的剧照
            "landing_alerts": landing_state["missing"],
            "landing_checked_at": landing_state["checked_at"],
            "landing_scanning": bool(landing_state.get("scanning")),
            "landing_scan_progress": landing_state.get("scan_progress"),
            "stuck_manual": stuck_manual,
            "downstream": downstream.status(self.store, self.pipeline.cfg),
        }

    def _stuck_manual_summary(self) -> dict[str, Any]:
        """汇总当前处于 NEED_MANUAL 的卡住任务，区分磁力僵死、整理冲突与待核验，供 Web 顶栏醒目提醒。"""
        now = time.time()
        rows = self.store.list_task_contexts([TaskState.NEED_MANUAL], 50)
        items: list[dict[str, Any]] = []
        magnet_stalled = 0
        magnet_waiting = 0
        organize_conflicts = 0
        oldest_min = 0
        for row, ctx in rows:
            storage = ctx.meta.get("storage") or {}
            manifest = storage.get("manifest") or {}
            org = ctx.meta.get("organize") or {}
            recheck = storage.get("auto_recheck") or {}
            since = float(recheck.get("since") or row.get("updated_at") or now)
            stuck_min = max(0, int((now - since) // 60))
            is_magnet = manifest.get("cloud_kind") == "magnet"
            if is_magnet:
                is_stalled = bool(recheck.get("notified") or recheck.get("gave_up") or stuck_min >= 30)
                if not is_stalled:
                    # 刚提交不久、正在 115 正常离线下载中的磁力不算「卡住」，不触发红色告警条
                    magnet_waiting += 1
                    continue
                kind = "magnet_stalled"
                magnet_stalled += 1
            elif org.get("pending_conflict"):
                kind = "organize_conflict"
                organize_conflicts += 1
            elif storage.get("manual_selection_needed"):
                kind = "manual_selection"
            else:
                kind = "need_manual"
            if stuck_min > oldest_min:
                oldest_min = stuck_min
            p = ctx.parsed
            items.append({
                "task_id": ctx.task_id,
                "title": (p.title if p and p.title else None) or row.get("title") or ctx.task_id,
                "season": p.season if p else None,
                "episodes": list(p.episodes) if p else [],
                "kind": kind,
                "stuck_min": stuck_min,
                "error": str(row.get("error") or "")[:140],
            })
        items.sort(key=lambda x: (0 if x["kind"] == "magnet_stalled" else 1, -x["stuck_min"]))
        return {
            "total": len(items),
            "magnet_stalled": magnet_stalled,
            "magnet_waiting": magnet_waiting,
            "organize_conflicts": organize_conflicts,
            "oldest_min": oldest_min,
            "items": items[:12],
        }

    def _recent(self) -> dict[str, int]:
        return self.store.recent_counts(time.time() - 86400)

    def _default_storage_name(self) -> str:
        return runtime.storage_name(None, self.pipeline.cfg)

    def _storage_connection(self, health: dict[str, Any]) -> tuple[str, dict[str, Any], str | None]:
        """返回默认存储的连接摘要：(connections 键, 基础字典, runtime_health 观察键)。"""
        name = self._default_storage_name()
        storage = self.pipeline.reg.providers.get("storage", {}).get(name)
        if storage is not None and hasattr(storage, "connection_info"):
            info = dict(storage.connection_info(health))
            observed = info.pop("health_key", None)
            return name, info, observed
        ready = bool(getattr(storage, "ready", lambda: True)()) if storage is not None else False
        label = getattr(storage, "display_name", None) or name
        return name, {"configured": ready, "label": str(label)}, f"{name}_auth"

    def connection_status(self) -> dict[str, dict[str, Any]]:
        health = self.store.health_status()
        storage_key, storage_entry, storage_health_key = self._storage_connection(health)
        connections: dict[str, dict[str, Any]] = {
            "telegram": {
                "configured": bool(secret_store.get("telegram_api_id") and secret_store.get("telegram_api_hash")),
                "label": "Telegram 监听",
            },
            "control_bot": {
                "configured": bool(secret_store.get("control_bot_token") and self.pipeline.cfg["telegram"]["owner_id"]),
                "label": "控制 Bot",
            },
            storage_key: storage_entry,
            "llm": {
                "configured": bool(secret_store.get("llm_api_key")),
                "label": "AI 解析",
            },
            "tmdb": {
                "configured": bool(secret_store.get("tmdb_api_key")),
                "label": "TMDB 元数据",
            },
        }
        ws_cfg = (self.pipeline.cfg.get("plugins") or {}).get("web_sources") or {}
        ws_obs = health.get("web_sources") or {}
        if ws_cfg.get("enabled") or (ws_obs and ws_obs.get("status") not in (None, "", "unknown", "disabled")):
            ws_status = str(ws_obs.get("status") or "")
            ws_entry: dict[str, Any] = {
                "configured": bool(ws_cfg.get("enabled")),
                "label": "网页资源站",
                "status": ws_status or ("unverified" if ws_cfg.get("enabled") else "not_configured"),
            }
            if ws_obs.get("updated_at"):
                ws_entry["observed_at"] = ws_obs["updated_at"]
            if ws_obs.get("error"):
                ws_entry["error"] = ws_obs["error"]
            connections["web_sources"] = ws_entry
        # 允许已加载的外部资源插件通过 provides["connection_status"] 汇报自身连接状态
        for fn in self.pipeline.reg.capabilities("connection_status", self.pipeline.cfg):
            try:
                with self.pipeline.scope():
                    extra_conns = fn(health)
                if isinstance(extra_conns, dict):
                    for ck, cv in extra_conns.items():
                        if isinstance(cv, dict) and ck not in connections:
                            connections[str(ck)] = dict(cv)
            except Exception:  # noqa: BLE001
                continue
        ms_cfg = self.pipeline.cfg.get("media_server") or {}
        ms_key = bool(secret_store.get("media_server_api_key"))
        ms_configured = bool(ms_cfg.get("base_url") and ms_key)
        if ms_cfg.get("enabled") or ms_configured:
            ms_obs = health.get("media_server") or {}
            ms_status = str(ms_obs.get("status") or "")
            ms_label = "Emby 观看记录" if ms_cfg.get("type") == "emby" else "Jellyfin 观看记录"
            ms_entry: dict[str, Any] = {
                "configured": ms_configured,
                "label": ms_label,
                "status": ms_status or ("unverified" if ms_configured else "not_configured"),
            }
            if ms_obs.get("updated_at"):
                ms_entry["observed_at"] = ms_obs["updated_at"]
            if ms_obs.get("error"):
                ms_entry["error"] = ms_obs["error"]
            connections["media_server"] = ms_entry
        observed_as = {"telegram": "source"}
        if storage_health_key:
            observed_as[storage_key] = storage_health_key
        for key, conn in connections.items():
            if "status" in conn:
                continue
            conn["status"] = "unverified" if conn["configured"] else "not_configured"
            observation = health.get(observed_as.get(key, key))
            if observation and observation.get("status") != "unknown":
                # 是否过期按组件的心跳方式判断（定时探活、只在调用时记录等），见 store.health_status
                conn["status"] = "stale" if observation["stale"] else observation.get("status", "unverified")
                conn["observed_at"] = observation["updated_at"]
                if observation.get("error"):
                    conn["error"] = observation["error"]
        return connections

    def list_tasks(self, **filters: Any) -> list[dict[str, Any]]:
        """state 可以是逗号分隔的多个状态，如 "received,queued,saving"。"""
        state_value = filters.pop("state", None)
        states = [TaskState(item.strip()) for item in str(state_value).split(",") if item.strip()] \
            if state_value else None
        items = self.store.list_tasks(states=states, **filters)
        for item in items:
            # 跨多季的合集附带（季, 集），界面显示「S01–S03 · 30 集」；单季为 None，界面沿用季与集
            item["episode_pairs"] = multi_season(item["episode_pairs"])
        return items

    def explanation(self, task_id: str, state: str | None = None) -> dict | None:
        """失败解释扩展写下的原因与建议操作（见 plugins/failure_explainer/）；与任务当前状态不符的旧解释不返回。"""
        found = self.pipeline.query("task_explanation", task_id)
        return found if found and (state is None or found.get("state") == state) else None

    def _auto_target(self, ctx: PipelineContext | None, *, paths: dict[str, str] | None = None) -> dict[str, str | None]:
        """待审批任务不改目录时的去向：auto_dir 是「别名/分类」，auto_path 是网盘真实路径（未知时为 None）。"""
        if not ctx:
            return {"auto_dir": None, "auto_path": None}
        label = self.pipeline.target_preview(ctx)
        path = self.pipeline.display_target(label, paths=paths)
        return {"auto_dir": label, "auto_path": path if path != label else None}

    @staticmethod
    def _split_context(ctx: PipelineContext | None) -> dict[str, Any] | None:
        """拆包子任务（或用户已单选文件）的选择上下文摘要，供前端判断详情页形态：
        有它时不渲染父包拆分 UI，改为「拆包子任务 · 已选文件 X」+ 重试。无身份返回 None。"""
        if ctx is None:
            return None
        storage = ctx.meta.get("storage") or {}
        split_file = storage.get("split_file") if isinstance(storage.get("split_file"), dict) else None
        hints = storage.get("selection_hints") if isinstance(storage.get("selection_hints"), dict) else {}
        split_file_id = str(storage.get("split_file_id") or (split_file or {}).get("id") or "").strip()
        movie_file = str(hints.get("movie_file") or (split_file or {}).get("name") or "").strip()
        if not split_file and not split_file_id and not movie_file:
            return None
        return {
            "split_file": (
                {
                    "id": str(split_file.get("id") or ""),
                    "name": str(split_file.get("name") or ""),
                    "size": split_file.get("size") if type(split_file.get("size")) is int else None,
                    "sha1": str(split_file["sha1"]) if split_file.get("sha1") else None,
                }
                if split_file else None
            ),
            "split_file_id": split_file_id or None,
            "selection_hints": {
                "movie_file": movie_file or None,
                "user_selected": bool(hints.get("user_selected")),
                "keep_files": list(hints.get("keep_files") or []),
                "wanted_pairs": [list(pair) for pair in hints.get("wanted_pairs") or []
                                 if isinstance(pair, (list, tuple)) and len(pair) == 2],
            },
            "split_from": str((ctx.meta.get("task") or {}).get("split_from") or "") or None,
        }

    def get_task(self, task_id: str) -> dict[str, Any]:
        from .. import confidence

        record = self.store.get_task_record(task_id)
        if not record:
            raise NotFoundError("任务不存在")
        ctx = self.store.get_task(task_id)
        if ctx is not None:
            eff_score, eff_caps, _, _ = confidence.effective(ctx)
            ctx_dict = record.get("context")
            if isinstance(ctx_dict, dict):
                parsed_dict = ctx_dict.get("parsed")
                if isinstance(parsed_dict, dict):
                    parsed_dict["confidence"] = eff_score
                meta_dict = ctx_dict.get("meta")
                if isinstance(meta_dict, dict):
                    conf_dict = meta_dict.get("confidence")
                    if isinstance(conf_dict, dict):
                        conf_dict["score"] = eff_score
                        conf_dict["caps"] = eff_caps
        record["original_names"] = original_names.for_ctx(ctx) if ctx else None
        record["actions"] = self.task_actions(ctx)
        record["cloud_recheck"] = self._cloud_recheck_info(ctx)
        split_context = self._split_context(ctx)
        record["split_context"] = split_context
        # 拆包子任务已选定单文件：存量任务里残留的整包候选不再输出，详情页不退化成父包拆分 UI
        record["manual_candidates"] = (
            [] if split_context is not None
            else list(((ctx.meta.get("storage") or {}).get("manual_candidates") or [])) if ctx else []
        )
        has_conflict = bool(ctx and ((ctx.meta.get("organize") or {}).get("pending_conflict")))
        record["sibling_conflict_count"] = len(self._sibling_conflict_tasks(ctx)) if has_conflict else 0
        record.update(self._auto_target(ctx if record["state"] == TaskState.PENDING_APPROVAL.value else None))
        if record["state"] in (TaskState.FAILED.value, TaskState.NEED_MANUAL.value):
            record["explanation"] = self.explanation(task_id, record["state"])
        return record
