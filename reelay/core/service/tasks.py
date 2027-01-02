"""任务操作：批准、忽略、重试、重新识别、重新整理、核验转存、修正识别结果。

人工裁决（批准、忽略、修正）在这里记成带标签的样本（``feedback`` 表），供解析示例、偏好决策、通过率统计与本地评测使用。
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
import uuid
from dataclasses import asdict
from typing import Any


from .. import ai_identify, collection_split, cooldown, ignored, link_preview, messages, parse_rules, runtime, subscriptions, works
from ..contracts import ParsedResource, PipelineContext, RawMessage, TaskState
from ..media import RESOLUTION_LABELS, incoming_movie_rank, incoming_pair_rank, is_episodic, is_video, planned_pairs
from ..parse_rules import parse_115_url, parse_ed2k, parse_magnet
from ..validation import MEDIA_SCHEMA, validate_resource
from .base import _BUSY, ConflictError, NotFoundError, ServiceBase

log = logging.getLogger("reelay.service")

class TaskOpsMixin(ServiceBase):
    """任务的人工操作；只改任务状态，115 操作由 Worker 执行。"""

    def _effective_target_binding(self, ctx: PipelineContext, target_preview: str | None = None) -> dict[str, str]:
        """解析本次批准所绑定的有效目标（存储 Provider + 目标目录 CID + 别名），用于二次/洗版确认防串目标。"""
        task_cfg = self.pipeline.task_config(ctx)
        provider = runtime.storage_name(ctx, task_cfg)
        pinned = (ctx.meta.get("library") or {}).get("pinned")
        alias = pinned
        if not alias and target_preview:
            head = target_preview.split("/", 1)[0]
            if head in self.pipeline.save_dirs:
                alias = head
        alias = alias or ctx.save_dir_alias or ctx.source_rule.get("save_to") or self.pipeline.cfg["defaults"]["save_to"]
        cid = str(self.pipeline.save_dirs.get(alias) or ctx.save_dir_cid or "")
        return {"provider": str(provider or ""), "cid": cid, "alias": str(alias or "")}

    def _apply_movie_upgrade_basis(self, ctx: PipelineContext, *, target_binding: dict[str, str]) -> None:
        """按最新外部电影库存重算电影洗版依据并绑定目标 CID（供修正识别后批准或失败重试复用）。"""
        if not (ctx.parsed and ctx.parsed.title) or is_episodic(ctx.parsed, ctx.meta.get("tmdb")):
            return
        work = works.of(ctx.parsed, ctx.meta.get("tmdb"))
        view = self.pipeline.external_library_view(ctx)
        candidates = [
            (item, policy) for item, policy in view["movies"]
            if policy.get("movie_policy", "skip_same_or_lower") != "off"
            and item.get("work") and works.same(item["work"], work)
        ]
        if not candidates:
            return
        best_item, best_policy = max(
            candidates,
            key=lambda pair: (int(pair[0].get("best_rank") or 0), pair[1].get("movie_policy") == "skip_all"),
        )
        existing_rank = int(best_item.get("best_rank") or 0)
        existing_res = best_item.get("resolution") or RESOLUTION_LABELS.get(existing_rank)
        incoming_rank = incoming_movie_rank(ctx)
        if best_policy.get("movie_policy", "skip_same_or_lower") == "skip_same_or_lower" \
                and existing_rank > 0 and incoming_rank > existing_rank:
            ctx.ns("external_library").update(
                movie_in_library=True,
                existing_resolution=existing_res,
                existing_rank=existing_rank,
                ask_upgrade=True,
                upgrade_basis="higher_quality",
                movie_upgrade_approved=True,
                movie_baseline_rank=existing_rank,
                movie_upgrade_target=target_binding,
            )

    async def approve(self, task_id: str, *, save_dir_alias: str | None = None,
                      confirm_mismatch: bool = False, confirm_unavailable: bool = False,
                      approval_round: int | None = None,
                      _advice_context: dict[str, Any] | None = None) -> None:
        """save_dir_alias 是手动指定的目录：与自动分类不一致时直接存入，不套用分类子目录。

        当任务已进入新的确认轮次（``approval_round > 0``，含电影实测画质不符 ``mismatch_reconfirm``、
        本地影视库索引不可用 ``unavailable``、执行前发现高画质洗版等）时，普通批准与批量批准（以及缺少或过期轮次的请求）
        都会被拒绝；必须携带匹配的 ``approval_round``（以及对应的独立确认标志）才放行，并绑定当前目标目录与文件签名。
        """
        ctx = self._require_context(task_id)
        if ctx.state != TaskState.PENDING_APPROVAL:
            raise ConflictError("任务不是待审批状态")
        current_round = int(ctx.ns("task").get("approval_round") or 0)
        if approval_round is not None and int(approval_round) != current_round:
            raise ConflictError("该审批操作对应的确认轮次已失效，请使用最新提示操作")
        ext_meta = ctx.meta.get("external_library") or {}
        is_mismatch_reconfirm = bool(ext_meta.get("movie_in_library") and ext_meta.get("upgrade_basis") == "mismatch_reconfirm")
        is_unavailable_reconfirm = bool(ext_meta.get("unavailable"))
        if confirm_mismatch and not is_mismatch_reconfirm:
            raise ConflictError("该实测画质二次确认操作已失效，任务状态已变更，请使用最新提示操作")
        if confirm_unavailable and not is_unavailable_reconfirm:
            raise ConflictError("该忽略核对确认操作已失效，任务状态已变更，请使用最新提示操作")
        if is_mismatch_reconfirm:
            if not confirm_mismatch:
                actual = ext_meta.get("actual_resolution") or "未知"
                base = ext_meta.get("existing_resolution") or "库中版本"
                if ext_meta.get("mismatch_changed"):
                    file_part = f"「{ext_meta['actual_file']}」" if ext_meta.get("actual_file") else ""
                    raise ConflictError(
                        f"分享正片已变更为{file_part}（{actual}），与上次确认的文件不一致，请在最新确认提示中明确确认「仍要转存」"
                    )
                raise ConflictError(
                    f"实际正片清晰度（{actual}）未高于库中版本（{base}），原批准请求已失效，请在最新确认提示中明确确认「仍要转存」"
                )
            if approval_round is None:
                raise ConflictError("实测画质二次确认必须携带当前审批轮次，请在最新确认提示中操作")
        if is_unavailable_reconfirm:
            if not confirm_unavailable:
                raise ConflictError(
                    "本地影视库当前索引不可用，无法核对库中已有版本，原批准或批量批准请求不可跳过核对，请在最新确认提示中明确确认「忽略核对仍转存」"
                )
            if approval_round is None:
                raise ConflictError("忽略本地库存核对的确认必须携带当前审批轮次，请在最新确认提示中操作")
        if current_round > 0 and approval_round is None:
            raise ConflictError("该任务已进入新的确认轮次，原批准或批量批准请求已失效，请在最新确认提示中操作")
        is_reconfirm = is_mismatch_reconfirm or is_unavailable_reconfirm or current_round > 0
        advice = self.advice_action(ctx, context=_advice_context)
        target = self.pipeline.target_preview(ctx)
        if save_dir_alias:
            self._validate_alias(save_dir_alias, ctx)
            ctx.save_dir_alias = save_dir_alias
            ctx.ns("library")["pinned"] = save_dir_alias
        elif not is_reconfirm and ctx.ns("library").pop("pinned", None):
            ctx.save_dir_alias = None  # 撤销此前手动指定的目录，重新按分类（二次确认不改目录时保留原固定目录）
        target_binding = self._effective_target_binding(ctx, target_preview=target)
        share_code = ctx.parsed.link_code() if ctx.parsed else None
        ctx.ns("task")["approved_by_user"] = True
        if is_unavailable_reconfirm:
            ext_ns = ctx.ns("external_library")
            ext_ns["unavailable_approved"] = True
            ext_ns["unavailable_approved_target"] = target_binding
            if share_code:
                ext_ns["unavailable_approved_share"] = share_code
            if isinstance(ext_meta.get("unavailable_files"), list) and ext_meta["unavailable_files"]:
                ext_ns["unavailable_approved_files"] = [dict(x) for x in ext_meta["unavailable_files"] if isinstance(x, dict)]
            else:
                ext_ns.pop("unavailable_approved_files", None)
            ext_ns.pop("unavailable", None)
            ext_ns.pop("unavailable_files", None)
        if is_mismatch_reconfirm:
            ext_ns = ctx.ns("external_library")
            ext_ns["movie_force_approved"] = True
            ext_ns["movie_force_target"] = target_binding
            if isinstance(ext_meta.get("mismatch_files"), list) and ext_meta["mismatch_files"]:
                ext_ns["movie_force_files"] = [dict(x) for x in ext_meta["mismatch_files"] if isinstance(x, dict)]
            else:
                ext_ns.pop("movie_force_files", None)
            if ext_meta.get("existing_rank"):
                ext_ns["movie_baseline_rank"] = max(
                    int(ext_ns.get("movie_baseline_rank") or 0),
                    int(ext_meta.get("existing_rank") or 0),
                )
            ext_ns.pop("movie_upgrade_approved", None)
            ext_ns.pop("movie_upgrade_target", None)
            ext_ns.pop("movie_in_library_approved", None)
            ext_ns.pop("upgrade_basis", None)
            ext_ns.pop("mismatch_changed", None)
        elif ext_meta.get("movie_in_library"):
            ext_ns = ctx.ns("external_library")
            ext_ns["movie_upgrade_target"] = target_binding
            if ext_meta.get("upgrade_basis") == "higher_quality":
                ext_ns["movie_upgrade_approved"] = True
                ext_ns["movie_baseline_rank"] = int(ext_meta.get("existing_rank") or 0)
            else:
                ext_ns["movie_in_library_approved"] = True
        elif ctx.parsed and ctx.parsed.title and not is_episodic(ctx.parsed, ctx.meta.get("tmdb")):
            self._apply_movie_upgrade_basis(ctx, target_binding=target_binding)
        if ext_meta.get("ask_upgrade") and ext_meta.get("upgrade_pairs"):
            ext_ns = ctx.ns("external_library")
            ext_ns["upgrade_approved"] = True
            ext_ns["upgrade_approved_target"] = target_binding
            if share_code:
                ext_ns["upgrade_approved_share"] = share_code
            if ctx.parsed and ctx.parsed.title:
                work = works.of(ctx.parsed, ctx.meta.get("tmdb"))
                if "baseline_task_ids" not in ext_ns:
                    ext_ns["baseline_task_ids"] = self.store.stored_episode_task_ids(work)
                stored = self.pipeline.known_series(ctx)
                prev_ranks = dict(ext_ns.get("baseline_ranks") or {})
                for s, ep in ext_meta.get("upgrade_pairs") or ():
                    cur_r = works.external_episode_info(stored, work, int(s), int(ep))[0]
                    key = f"{int(s)}:{int(ep)}"
                    prev_ranks[key] = max(int(prev_ranks.get(key) or 0), cur_r)
                ext_ns["baseline_ranks"] = prev_ranks
        elif ctx.parsed and ctx.parsed.title:
            pairs = sorted(set(planned_pairs(ctx)))
            if pairs:
                stored = self.pipeline.known_series(ctx)
                work = works.of(ctx.parsed, ctx.meta.get("tmdb"))
                owned = [(s, ep) for s, ep in pairs if ep in works.episodes(stored, work, s)]
                rank_fn = lambda s, ep: incoming_pair_rank(ctx, s, ep)  # noqa: E731
                upgrade_pairs, _ = works.episode_upgrade_pairs(stored, work, owned, rank_fn)
                if upgrade_pairs:
                    baseline_ranks = {
                        f"{s}:{ep}": works.external_episode_info(stored, work, s, ep)[0]
                        for s, ep in upgrade_pairs
                    }
                    ext_up = {
                        "ask_upgrade": True,
                        "upgrade_pairs": [list(x) for x in upgrade_pairs],
                        "upgrade_approved": True,
                        "upgrade_approved_target": target_binding,
                        "baseline_task_ids": self.store.stored_episode_task_ids(work),
                        "baseline_ranks": baseline_ranks,
                    }
                    if share_code:
                        ext_up["upgrade_approved_share"] = share_code
                    ctx.ns("external_library").update(ext_up)
        ctx.state = TaskState.QUEUED
        ctx.log("管理端二次确认仍要转存" if is_reconfirm else "管理端批准转存")
        self._update(ctx, expected=TaskState.PENDING_APPROVAL)
        self._record(
            ctx, "approve",
            {"save_dir_alias": (save_dir_alias or (ctx.save_dir_alias if is_reconfirm else None)) or None, "target": target},
            advice,
        )
        try:
            self._suggest_subscription(ctx)
        except Exception as exc:  # noqa: BLE001 - 订阅建议不影响批准
            log.warning("订阅建议生成失败：%s", exc)

    def task_actions(self, ctx: PipelineContext, *, subs: list[dict[str, Any]] | None = None,
                     ignored_works: list[dict[str, Any]] | None = None) -> list[str]:
        """这条任务现在允许的人工操作（管理台按它显示按钮）；判断与各操作自己的检查一致。"""
        state, storage = ctx.state, ctx.meta.get("storage") or {}
        unknown_transfer = storage.get("phase") == "receiving" and bool(storage.get("manifest"))
        rechecking = (
            state == TaskState.QUEUED
            and unknown_transfer
            and bool(storage.get("auto_recheck_run"))
            and not storage.get("abandon")
        )
        out: list[str] = []
        if state == TaskState.PENDING_APPROVAL:
            out += ["approve", "reject"]
            if subscriptions.subscribable(ctx):
                active_subs = self.store.subscriptions() if subs is None else subs
                if not subscriptions.subscribed(active_subs, ctx):
                    out.append("subscribe")
        if (state in (TaskState.PENDING_APPROVAL, TaskState.NEED_MANUAL, TaskState.SKIPPED, TaskState.DONE, TaskState.FAILED)
                or rechecking) \
                and ctx.parsed and ctx.parsed.is_media and not ctx.parsed.is_ad \
                and ctx.parsed.title and ctx.parsed.title.strip():
            active_ignored = self.store.ignored_works() if ignored_works is None else ignored_works
            # 待确认/待人工永远给「不再接收」：作品可能已在名单里（重识别把任务顶回审片），
            # 此时点它幂等清理这条；已结束任务已在名单则隐藏，避免重复操作。
            if state in (TaskState.PENDING_APPROVAL, TaskState.NEED_MANUAL) or rechecking \
                    or ignored.match(active_ignored, ctx.parsed, ctx.meta.get("tmdb", {})) is None:
                out.append("ignore_work")
        if state == TaskState.FAILED:
            out.append("retry")
        if state == TaskState.NEED_MANUAL or rechecking:
            if unknown_transfer:
                out += ["reconcile", *(["accept_partial"] if storage.get("partial") else []), "abandon"]
            elif state == TaskState.NEED_MANUAL and storage.get("landed"):
                out.append("reorganize")
                if (ctx.meta.get("organize") or {}).get("pending_conflict"):
                    out.append("resolve_conflict")
        if state in (TaskState.FAILED, TaskState.NEED_MANUAL) and not unknown_transfer and not storage.get("landed"):
            out.append("dismiss")
        if state not in _BUSY and not storage.get("manifest") and not storage.get("landed"):
            out.append("reparse")
        if messages.correctable(ctx):
            out.append("correct")
        return out

    async def bulk(self, action: str, task_ids: list[str], *, save_dir_alias: str | None = None) -> list[dict[str, Any]]:
        """逐条批准 / 忽略 / 重试 / 重新识别，一条失败不影响其余（管理台、控制 Bot 与 MCP 共用）。

        每条返回 ``{task_id, ok, state}``，失败时 ``{task_id, ok: False, error, stale}``：stale 表示任务不在可操作的
        状态（多半是期间已被处理）或已不存在。
        """
        unique_ids = list(dict.fromkeys(task_ids))
        shared_advice = (self._advice_context()
                         if action in ("approve", "reject") and len(unique_ids) > 1 and self.pipeline.cfg["ai"]["advice"]
                         else None)
        shared_stored = (shared_advice["stored"] if shared_advice is not None
                         else (self.pipeline.known_series() if action == "reject" and len(unique_ids) > 1 else None))
        operations = {
            "approve": lambda task_id: self.approve(task_id, save_dir_alias=save_dir_alias, _advice_context=shared_advice),
            "reject": lambda task_id: self.reject(task_id, _advice_context=shared_advice, _stored_series=shared_stored),
            "retry": self.retry,
            "reparse": self.reparse,
            "abandon": self.abandon_transfer,
        }
        if action not in operations:
            raise ValueError(f"批量操作只能是 {'、'.join(operations)}")
        results = []
        for task_id in unique_ids:
            try:
                await operations[action](task_id)
            except (ConflictError, NotFoundError) as exc:
                results.append({"task_id": task_id, "ok": False, "error": str(exc), "stale": True})
                continue
            except Exception as exc:  # noqa: BLE001 - 逐条报告，不中断其余任务
                if not isinstance(exc, ValueError):
                    log.exception("批量操作 %s %s 出错", action, task_id)
                results.append({"task_id": task_id, "ok": False, "error": str(exc) or type(exc).__name__,
                                "stale": False})
                continue
            ctx = self.store.get_task(task_id)
            results.append({"task_id": task_id, "ok": True, "state": ctx.state.value if ctx else None})
        return results

    async def reject(self, task_id: str, *, _advice_context: dict[str, Any] | None = None,
                     _stored_series: list[dict[str, Any]] | None = None) -> None:
        """忽略：待审批的资源不转存；失败或待人工的任务不再处理（见 dismiss）。"""
        ctx = self.store.get_task(task_id)
        if not ctx:
            raise NotFoundError("任务不存在")
        if ctx.state in (TaskState.FAILED, TaskState.NEED_MANUAL):
            self.dismiss(ctx)
            return
        if ctx.state != TaskState.PENDING_APPROVAL:
            raise ConflictError("任务不是待审批状态")
        advice = self.advice_action(ctx, context=_advice_context)
        if not self.store.set_state(task_id, TaskState.SKIPPED, expected=TaskState.PENDING_APPROVAL,
                                    version=ctx.version, skip_reason="manual"):
            raise ConflictError("任务已被其他操作修改，请刷新后重试")
        # 分享已失效、库中已有该电影（仅拒绝换版本而非讨厌该片）、或消息里的集都已入库（重复）时忽略，
        # 不说明你不想要这部资源：不记为样本，以免影响偏好参考（AI 会当成你不想要这部作品）、通过率与来源质量建议
        stored = self.pipeline.known_series() if _stored_series is None else _stored_series
        ext_meta = ctx.meta.get("external_library") or {}
        if (ctx.meta.get("share") or {}).get("status") != "unavailable" and \
                not ext_meta.get("movie_in_library") and \
                not works.already_stored(stored, ctx):
            self._record(ctx, "reject", {}, advice)

    def dismiss(self, ctx: PipelineContext) -> None:
        """失败或待人工的任务不再处理，转为已忽略（如分享已失效）。

        只限网盘里没有留下这次转存的任务：结果不明（receiving）的要先核验，文件已转存的要整理或删除
        转存文件。115 明确拒绝时阶段已退回 ready、暂存目录已清理，可以忽略。
        不记为反馈样本：这不代表你不想要这部资源。
        """
        storage = ctx.ns("storage")
        if storage.get("phase") == "receiving":
            raise ConflictError("转存结果还没核验，不能直接忽略；请先核验转存")
        if storage.get("landed"):
            raise ConflictError("文件已经转存，不能直接忽略；请重新整理或删除转存文件")
        previous = ctx.state
        ctx.state = TaskState.SKIPPED
        ctx.ns("task")["skip_reason"] = "manual"
        ctx.log("管理端忽略了这条任务，不再处理")
        self._update(ctx, expected=previous)

    async def retry(self, task_id: str) -> None:
        ctx = self._require_context(task_id)
        if ctx.state != TaskState.FAILED:
            raise ConflictError("只有失败任务可以重试")
        retry_from = ctx.ns("task").get("retry_from", TaskState.QUEUED.value)
        try:
            next_state = TaskState(retry_from)
        except ValueError:
            next_state = TaskState.QUEUED
        if next_state not in (TaskState.RECEIVED, TaskState.QUEUED, TaskState.STORED):
            raise ConflictError("任务重试阶段无效，请核验检查点")
        if next_state == TaskState.QUEUED and ctx.ns("task").get("approved_by_user") and not ctx.ns("storage").get("manifest"):
            if not (ctx.meta.get("external_library") or {}):
                target = self.pipeline.target_preview(ctx)
                self._apply_movie_upgrade_basis(ctx, target_binding=self._effective_target_binding(ctx, target_preview=target))
        ctx.state = next_state
        ctx.ns("task")["generation"] = ctx.ns("task").get("generation", 0) + 1
        ctx.ns("task").pop("no_auto_retry", None)  # 人工已介入，之后的失败可再自动重试
        ctx.log("管理端请求重试")
        self._update(ctx, expected=TaskState.FAILED, reset_retries=True)

    async def reparse(self, task_id: str) -> None:
        ctx = self._require_context(task_id)
        self._require_editable(ctx)
        if ctx.ns("storage").get("manifest") or ctx.ns("storage").get("landed"):
            raise ConflictError("已有转存检查点，不能重新解析；请核验转存或重新整理")
        previous = ctx.state
        ctx.ns("task")["generation"] = ctx.ns("task").get("generation", 0) + 1
        ctx.parsed = None
        ctx.decision = None
        ctx.result = None
        ctx.source_rule = self.pipeline.rule_for(ctx.raw.source)
        self.pipeline.stamp_config(ctx)
        ctx.meta.pop("parse", None)
        ctx.meta.pop("preference", None)
        ctx.meta.pop("external_library", None)
        ctx.meta.pop("share", None)  # 重新识别后不再沿用旧分享探测清单，避免关闭 share_probe 时误用旧 pairs 跳过新集
        ctx.meta.pop("storage", None)  # 无远端写检查点，显式重新解析可重新选择 Provider。
        ctx.ns("task").pop("approved_by_user", None)
        ctx.meta["parse_request"] = {"bypass_cache": True}  # 人工要求重新解析，不复用缓存结果
        ctx.state = TaskState.RECEIVED
        ctx.ns("task")["retry_from"] = TaskState.RECEIVED.value
        ctx.log("由管理端请求重新解析")
        self._update(ctx, expected=previous, reset_retries=True)

    def _sibling_conflict_tasks(self, ctx: PipelineContext) -> list[PipelineContext]:
        """找出同作品其他处于 need_manual 且存在待决整理冲突的任务（不含自身）。"""
        if not ctx or not ctx.parsed or not (ctx.parsed.title or "").strip():
            return []
        from .. import works
        target_work = works.of(ctx.parsed, ctx.meta.get("tmdb"))
        if not target_work.get("title") and not target_work.get("tmdb"):
            return []
        out: list[PipelineContext] = []
        for _, other in self.store.list_task_contexts([TaskState.NEED_MANUAL], limit=200):
            if other.task_id == ctx.task_id or not other.parsed:
                continue
            org = other.meta.get("organize") or {}
            if not org.get("pending_conflict") or not (other.meta.get("storage") or {}).get("landed"):
                continue
            if works.same(target_work, works.of(other.parsed, other.meta.get("tmdb"))):
                out.append(other)
        return out

    async def requeue_organize(
        self,
        task_id: str,
        *,
        save_dir_alias: str | None = None,
        conflict: str | None = None,
        apply_all: bool = False,
        include_same_work: bool = False,
    ) -> dict[str, Any]:
        """conflict 是库里已有同一集 / 同一部时人工的选择：keep_both 保留两份（分部/版本命名去重），skip 删除本次转存的文件，replace 覆盖保存。"""
        ctx = self._require_context(task_id)
        if ctx.state != TaskState.NEED_MANUAL:
            raise ConflictError("只有待人工整理任务可以重新整理")
        organize = ctx.ns("organize")
        if conflict is not None:
            if conflict not in ("keep_both", "skip", "replace"):
                raise ValueError("conflict 只能是 keep_both、skip 或 replace")
            if not organize.get("pending_conflict"):
                raise ConflictError("任务没有待处理的文件冲突")
            if save_dir_alias and save_dir_alias != ctx.save_dir_alias:
                raise ConflictError("处理冲突时不能同时更换保存目录")
        if save_dir_alias and save_dir_alias != ctx.save_dir_alias:
            self._validate_alias(save_dir_alias, ctx)
            ctx.save_dir_alias = save_dir_alias
            ctx.save_dir_cid = self.pipeline.cfg["save_dirs"][save_dir_alias]
            ctx.meta.pop("library", None)  # 改到其他目录后不再套用分类子目录
            organize["dir_changed"] = True
        # 按当前的命名模板重新生成整理计划；整理按文件 ID 读取实际位置续跑，已移动、改名的文件会挪到新位置
        organize.pop("plan", None)
        organize.pop("base_cid", None)
        if not ctx.ns("storage").get("landed"):
            raise ConflictError("任务没有已落地文件记录，不能只重新整理")
        siblings = self._sibling_conflict_tasks(ctx) if (conflict and include_same_work) else []
        pending = organize.pop("pending_conflict", None)
        if conflict:
            organize["resolve"] = conflict
            if apply_all:
                organize["resolve_all"] = True
                organize.pop("resolve_target", None)
                ctx.log({"skip": "管理端选择整任务删除转存文件", "replace": "管理端选择整任务覆盖保存"}.get(conflict, "管理端选择整任务保留两份"))
            else:
                organize.pop("resolve_all", None)
                organize["resolve_target"] = {
                    "target": f"{pending.get('target_dir') or ''}/{pending.get('target_name') or ''}",
                    "existing_id": str((pending.get("existing") or {}).get("id") or ""),
                    "incoming_id": str((pending.get("incoming") or {}).get("id") or ""),
                }
                existing = (pending.get("existing") or {}).get("name")
                ctx.log(f"管理端选择删除本次转存的文件，保留库里的「{existing}」" if conflict == "skip"
                        else f"管理端选择覆盖保存，替换库里的「{existing}」" if conflict == "replace"
                        else f"管理端选择保留两份，与库里的「{existing}」并存")
        else:
            organize.pop("resolve", None)
            organize.pop("resolve_target", None)
            organize.pop("resolve_all", None)
        ctx.state = TaskState.QUEUED
        ctx.ns("task")["action"] = "organize_only"
        ctx.ns("task")["generation"] = ctx.ns("task").get("generation", 0) + 1
        self.pipeline.stamp_config(ctx)
        ctx.ns("task")["retry_from"] = TaskState.QUEUED.value
        ctx.log("由管理端请求按当前命名重新整理，不重复转存")
        self._update(ctx, expected=TaskState.NEED_MANUAL, reset_retries=True)

        extra_ok = 0
        for other in siblings:
            try:
                await self.requeue_organize(
                    other.task_id,
                    conflict=conflict,
                    apply_all=True,
                    include_same_work=False,
                )
                extra_ok += 1
            except Exception as exc:  # noqa: BLE001 - 单条同剧任务异常不阻断主任务与其他同剧任务
                log.warning("一并处理同剧冲突任务 %s 失败：%s", other.task_id, exc)
        return {"applied_tasks": 1 + extra_ok, "extra_tasks": extra_ok}

    def _require_unknown_transfer(self, task_id: str) -> PipelineContext:
        ctx = self._require_context(task_id)
        storage = ctx.ns("storage")
        if ctx.state != TaskState.NEED_MANUAL or storage.get("phase") != "receiving" \
                or not storage.get("manifest"):
            raise ConflictError("只有转存结果未知且有清单的任务可以核验")
        return ctx

    async def accept_partial_transfer(self, task_id: str) -> None:
        """转存只到了一部分：按已到的文件继续整理入库，没到的不补转存、不记为已入库（以后可再转存）。"""
        ctx = self._require_unknown_transfer(task_id)
        storage = ctx.ns("storage")
        if not storage.get("partial"):
            raise ConflictError("核验时暂存目录里没有能对上清单的部分文件，不能按已到的文件继续")
        storage.pop("abandon", None)
        storage["accept_partial"] = True
        ctx.state = TaskState.QUEUED
        ctx.log("管理端选择按已到的文件继续，只读核验后整理，不补转存没到的文件")
        self._update(ctx, expected=TaskState.NEED_MANUAL)

    async def abandon_transfer(self, task_id: str, *, reason: str | None = None) -> None:
        """取消这次转存任务：停止云下载并将暂存目录（进 115 回收站）清理后忽略任务。由 Worker 执行并读回确认。"""
        ctx = self._require_context(task_id)
        storage = ctx.ns("storage")
        prev_state = ctx.state
        valid_manual = prev_state == TaskState.NEED_MANUAL
        valid_rechecking = prev_state == TaskState.QUEUED and not storage.get("abandon")
        if not (valid_manual or valid_rechecking) or storage.get("phase") != "receiving" \
                or not storage.get("manifest"):
            raise ConflictError("只有转存结果未知且有清单的任务可以取消")
        storage.pop("accept_partial", None)
        storage.pop("auto_recheck_run", None)
        storage["abandon"] = True
        ctx.state = TaskState.QUEUED
        ctx.log(reason or "管理端选择取消任务：停止云下载并清理暂存目录")
        self._update(ctx, expected=prev_state)

    async def supersede_task(self, old_task_id: str, *, new_task_id: str | None = None) -> bool:
        """换源重搜提交新源后自动关闭旧任务：
        - 正在 115 云下载/核验中的旧任务触发 abandon_transfer（停云下载、清暂存并立即移出审片队列）；
        - 待审批旧任务直接置为 SKIPPED 且不记负面偏好样本（用户仍想看这部作品，只是换了源）；
        - 失败或未落地的待人工旧任务直接置为 SKIPPED；
        - 已落地文件（landed）不静默丢弃，返回 False。
        """
        old_id = (old_task_id or "").strip()
        if not old_id or old_id == new_task_id:
            return False
        ctx = self.store.get_task(old_id)
        if not ctx or ctx.state in (TaskState.DONE, TaskState.SKIPPED):
            return False
        storage = ctx.ns("storage")
        note = f"已换源重搜，由新任务 {new_task_id} 接替" if new_task_id else "已换源重搜，旧任务已自动关闭"

        if (
            storage.get("phase") == "receiving"
            and storage.get("manifest")
            and ctx.state in (TaskState.NEED_MANUAL, TaskState.QUEUED)
            and not storage.get("abandon")
        ):
            await self.abandon_transfer(old_id, reason=f"{note}：停止旧云下载并清理暂存目录")
            return True

        if ctx.state == TaskState.PENDING_APPROVAL:
            ctx.state = TaskState.SKIPPED
            ctx.log(note)
            self._update(ctx, expected=TaskState.PENDING_APPROVAL)
            return True

        if ctx.state in (TaskState.FAILED, TaskState.NEED_MANUAL) and not storage.get("landed"):
            previous = ctx.state
            ctx.state = TaskState.SKIPPED
            ctx.log(note)
            self._update(ctx, expected=previous)
            return True

        return False

    async def reconcile_transfer(self, task_id: str) -> None:
        ctx = self._require_unknown_transfer(task_id)
        storage = ctx.ns("storage")
        storage.pop("accept_partial", None)
        storage.pop("abandon", None)
        ctx.state = TaskState.QUEUED
        ctx.log("管理端请求只读核验转存，不重发转存请求")
        self._update(ctx, expected=TaskState.NEED_MANUAL)

    def _require_split_source(self, task_id: str) -> tuple[PipelineContext, str]:
        """校验任务是否支持多正片选文件/按多部电影拆分：返回 (ctx, 'staged' | 'share')。"""
        ctx = self._require_context(task_id)
        storage = ctx.ns("storage")
        if (
            ctx.state == TaskState.NEED_MANUAL
            and storage.get("phase") == "receiving"
            and storage.get("manifest")
        ):
            return ctx, "staged"
        if (
            ctx.state in (TaskState.NEED_MANUAL, TaskState.FAILED)
            and ctx.parsed
            and (ctx.parsed.share_code or "").strip()
            and not storage.get("landed")
        ):
            return ctx, "share"
        raise ConflictError("只有待核验的暂存合集任务或待处理的 115 分享合集任务支持此操作")

    async def select_task_file(
        self,
        task_id: str,
        movie_file: str = "",
        *,
        keep_files: list[str] | None = None,
    ) -> None:
        """网页端在多个正片候选中选定保留文件后，保存选择并立即排队核验/转存整理入库。"""
        kept = list(dict.fromkeys(str(n).strip() for n in (keep_files or []) if str(n or "").strip()))
        chosen = (movie_file or "").strip()
        if not kept and not chosen:
            raise ValueError("请至少选择一个要保留的正片文件")
        ctx, mode = self._require_split_source(task_id)
        prev_state = ctx.state
        storage = ctx.ns("storage")
        if kept:
            storage["selection_hints"] = {"keep_files": kept, "user_selected": True}
            storage.pop("split_file", None)
            storage.pop("split_file_id", None)
            note = f"管理端选定保留 {len(kept)} 个视频文件，开始{'按选定文件转存' if mode == 'share' else '核验'}并整理入库"
        else:
            storage["selection_hints"] = {"movie_file": chosen, "user_selected": True}
            # 候选里有这文件的完整记录时一并持久化 split_file，执行走快速通道不再全量列包；
            # 没有（或改选了别的文件）就清掉旧记录，避免拿旧 file_id 转存错文件。
            cand = next(
                (c for c in storage.get("manual_candidates") or []
                 if isinstance(c, dict) and str(c.get("name") or "") == chosen and c.get("id") is not None),
                None,
            )
            if cand is not None and type(cand.get("size")) is int and cand["size"] > 0:
                storage["split_file"] = {
                    "id": str(cand["id"]),
                    "name": chosen,
                    "size": cand["size"],
                    "sha1": str(cand["sha1"]) if cand.get("sha1") else None,
                }
                storage["split_file_id"] = str(cand["id"])
            else:
                storage.pop("split_file", None)
                storage.pop("split_file_id", None)
            note = f"管理端选定正片文件「{chosen}」，开始{'按选定文件转存' if mode == 'share' else '核验'}并整理入库"
        storage.pop("manual_selection_needed", None)
        storage.pop("accept_partial", None)
        storage.pop("abandon", None)
        if mode == "share":
            storage.pop("manifest", None)
            storage.pop("phase", None)
            ctx.ns("task")["retry_from"] = TaskState.QUEUED.value
            ctx.ns("task")["approved_by_user"] = True
        ctx.state = TaskState.QUEUED
        ctx.log(note)
        self._update(ctx, expected=prev_state, reset_retries=(mode == "share"))

    @staticmethod
    def _split_child_id(parent_task_id: str, file_id: str) -> str:
        """拆包子任务 id 由父任务+文件确定性派生（12 位 hex，与普通任务 id 同格式）：
        双击/并发拆分/中途崩溃重试都落到同一子任务，不产生重复子任务。"""
        return uuid.uuid5(uuid.NAMESPACE_URL, f"reelay:split:{parent_task_id}:{file_id}").hex[:12]

    @staticmethod
    def _split_file_record(file_rec: dict[str, Any]) -> dict[str, Any]:
        """持久化进子任务 storage.split_file 的完整文件记录（执行端快速通道据此跳过全量列包）。"""
        record: dict[str, Any] = {
            "id": str(file_rec["id"]),
            "name": str(file_rec.get("name") or ""),
            "size": file_rec.get("size") if type(file_rec.get("size")) is int else None,
            "sha1": str(file_rec["sha1"]) if file_rec.get("sha1") else None,
        }
        for key in ("hint_name", "vdi"):
            if file_rec.get(key) is not None:
                record[key] = file_rec[key]
        return record

    @staticmethod
    def _natural_sort_key(name: str) -> list[Any]:
        parts = re.split(r"(\d+)", (name or "").lower())
        return [int(p) if p.isdigit() else p for p in parts]

    @staticmethod
    def _accepts_kwarg(fn: Any, kw: str) -> bool:
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return False
        for param in sig.parameters.values():
            if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == kw:
                return True
        return False

    def _sync_storage_cooldown(self, ctx: PipelineContext, *, push: bool = False) -> None:
        """拆包路径的冷却跨进程同步：入口 pull（别进程触发的冷却本进程也要暂停列目录），
        出口 push（本进程触发的冷却写库让 Worker 知道）。同步失败只记日志，不阻断拆包本身。"""
        try:
            storage = self.pipeline.services.storage_for(ctx)
            if push:
                cooldown.push(self.services, storage)
            else:
                cooldown.pull(self.services, storage)
        except Exception as exc:  # noqa: BLE001
            log.warning("拆包路径同步存储冷却失败（%s）：%s", "push" if push else "pull", exc)

    async def _staged_videos_for_split(
        self,
        ctx: PipelineContext,
        *,
        allow_fallback_candidates: bool = False,
        source_mode: str = "staged",
        use_cache: bool = False,
        force_refresh: bool = False,
        on_progress=None,
    ) -> list[dict[str, Any]]:
        """拆包列目录的冷却同步外壳：预览与执行都经这里列 115，入口 pull、出口 push。"""
        self._sync_storage_cooldown(ctx)
        try:
            return await self._staged_videos_for_split_inner(
                ctx,
                allow_fallback_candidates=allow_fallback_candidates,
                source_mode=source_mode,
                use_cache=use_cache,
                force_refresh=force_refresh,
                on_progress=on_progress,
            )
        finally:
            self._sync_storage_cooldown(ctx, push=True)

    async def _staged_videos_for_split_inner(
        self,
        ctx: PipelineContext,
        *,
        allow_fallback_candidates: bool = False,
        source_mode: str = "staged",
        use_cache: bool = False,
        force_refresh: bool = False,
        on_progress=None,
    ) -> list[dict[str, Any]]:
        """获取待拆分任务的视频列表：staged 扫 115 暂存目录，share 只读拉取 115 分享视频清单（支持 5 分钟短期缓存避免分批重扫）。"""
        cache = getattr(self, "_split_videos_cache", None)
        if cache is None:
            cache = {}
            self._split_videos_cache = cache
        cache_key = (str(ctx.task_id), source_mode)
        now_mono = time.monotonic()
        if use_cache and not force_refresh:
            cached = cache.get(cache_key)
            if cached and now_mono - cached[0] < 300.0:
                copied = [dict(v) for v in cached[1]]
                if on_progress is not None:
                    try:
                        on_progress(1, len(copied))
                    except Exception:  # noqa: BLE001
                        pass
                return copied

        storage = self.pipeline.services.storage_for(ctx)
        videos: list[dict[str, Any]] = []
        if source_mode == "share":
            if hasattr(storage, "list_share_videos"):
                try:
                    with self.pipeline.scope(ctx):
                        fn = storage.list_share_videos
                        if on_progress is not None and self._accepts_kwarg(fn, "on_progress"):
                            videos = await fn(ctx, on_progress=on_progress)
                        else:
                            videos = await fn(ctx)
                except Exception as exc:  # noqa: BLE001
                    if not allow_fallback_candidates:
                        raise ValueError(f"读取 115 分享视频清单失败，请稍后重试：{exc}") from None
                    log.warning("预览 115 分享合集拆分时读取分享失败，暂用缓存候选列表：%s", exc)
        elif hasattr(storage, "list_staged_videos"):
            try:
                with self.pipeline.scope(ctx):
                    fn = storage.list_staged_videos
                    if on_progress is not None and self._accepts_kwarg(fn, "on_progress"):
                        videos = await fn(ctx, on_progress=on_progress)
                    else:
                        videos = await fn(ctx)
            except Exception as exc:  # noqa: BLE001
                if not allow_fallback_candidates:
                    raise ValueError(f"读取 115 暂存目录失败，请稍后重试：{exc}") from None
                log.warning("预览合集拆分时扫描暂存目录失败，暂用缓存候选列表：%s", exc)
        elif hasattr(storage, "library"):
            manifest = ctx.ns("storage").get("manifest") or {}
            stage = manifest.get("staging_cid")
            if stage not in (None, ""):
                try:
                    drive = storage.library()
                    scanned_dirs = 0

                    def _walk_library(cid: Any, depth: int = 0) -> list[dict[str, Any]]:
                        nonlocal scanned_dirs
                        if depth > 6:
                            return []
                        scanned_dirs += 1
                        found: list[dict[str, Any]] = []
                        if on_progress is not None:
                            try:
                                on_progress(scanned_dirs, len(found))
                            except Exception:  # noqa: BLE001
                                pass
                        for entry in drive.iterdir(cid):
                            if entry.get("is_dir") or entry.get("is_directory"):
                                found.extend(_walk_library(entry["id"], depth + 1))
                            elif is_video(str(entry.get("name") or "")):
                                found.append(
                                    {
                                        "id": entry["id"],
                                        "name": str(entry.get("name") or ""),
                                        "size": entry.get("size"),
                                        "sha1": entry.get("sha1"),
                                        "is_dir": False,
                                    }
                                )
                        return found

                    with self.pipeline.scope(ctx):
                        videos = await asyncio.to_thread(_walk_library, stage)
                except Exception as exc:  # noqa: BLE001
                    if not allow_fallback_candidates:
                        raise ValueError(f"读取暂存目录失败：{exc}") from None
                    log.warning("通过 library() 扫描暂存目录失败：%s", exc)

        if not videos and allow_fallback_candidates:
            cands = (ctx.meta.get("storage") or {}).get("manual_candidates") or []
            videos = [
                {
                    **({"id": c["id"]} if c.get("id") is not None else {}),
                    "name": str(c.get("name") or ""),
                    "size": c.get("size") if type(c.get("size")) is int else None,
                    "is_dir": False,
                }
                for c in cands
                if isinstance(c, dict) and c.get("name")
            ]

        videos = [v for v in videos if v.get("name")]
        videos.sort(key=lambda v: self._natural_sort_key(str(v.get("name") or "")))
        if videos:
            if len(cache) > 64:
                cache.clear()
            cache[cache_key] = (now_mono, [dict(v) for v in videos])
        return videos

    async def _route_movie_target(
        self,
        ctx: PipelineContext,
        parsed: ParsedResource,
    ) -> dict[str, Any]:
        """通过已注册的 before_save 钩子（如 LibraryRouter）算出该部电影的保存目录与二级分类子目录，避免核心层直接依赖插件。"""
        temp_ctx = PipelineContext(
            raw=ctx.raw,
            task_id=f"{ctx.task_id}-route",
            source_rule=dict(ctx.source_rule),
            parsed=parsed,
            save_dir_alias=ctx.save_dir_alias,
            save_dir_cid=ctx.save_dir_cid,
        )
        await self.pipeline.run_hooks("before_save", temp_ctx)
        lib_ns = temp_ctx.meta.get("library") or {}
        alias = temp_ctx.save_dir_alias or ctx.save_dir_alias or ctx.source_rule.get("save_to") or self.pipeline.cfg["defaults"]["save_to"]
        if alias not in self.pipeline.save_dirs:
            alias = ctx.save_dir_alias or self.pipeline.cfg["defaults"]["save_to"]
        cid = str(self.pipeline.save_dirs.get(alias) or ctx.save_dir_cid or "")
        rel = str(lib_ns.get("relative_category") or "")
        preview = f"{alias}/{rel}" if rel else str(alias)
        return {
            "alias": str(alias),
            "cid": cid,
            "category_path": lib_ns.get("category_path"),
            "relative_category": rel,
            "note": lib_ns.get("note"),
            "preview": self.pipeline.display_target(preview),
        }

    async def _identify_split_videos(
        self,
        ctx: PipelineContext,
        videos: list[dict[str, Any]],
        *,
        overrides: dict[str, dict[str, Any]] | None = None,
        scan_only: bool = False,
    ) -> list[dict[str, Any]]:
        """对一批待拆分视频执行本地快速解析或并发 TMDB 补全并计算目标入库路径。"""
        override_map = overrides if isinstance(overrides, dict) else {}
        with self.pipeline.scope(ctx):
            language = str(runtime.get("tmdb.language", "zh-CN") or "zh-CN")
            timeout = float(runtime.get("tmdb.timeout", 10) or 10)

        sem = asyncio.Semaphore(6)

        async def _identify_one(video: dict[str, Any], ai_hint: dict[str, Any] | None = None) -> dict[str, Any]:
            fname = str(video.get("name") or "")
            hint_name = str(video.get("hint_name") or "").strip() or None
            ov = override_map.get(fname) if isinstance(override_map.get(fname), dict) else {}
            title_ov = str(ov.get("title") or "").strip() or None
            if title_ov is None and ai_hint and float(ai_hint.get("confidence") or 0) >= ai_identify.MIN_CONFIDENCE:
                title_ov = str(ai_hint.get("title") or "").strip() or None
            raw_year = ov.get("year")
            year_ov: int | None = None
            if isinstance(raw_year, int) and not isinstance(raw_year, bool):
                year_ov = raw_year
            elif isinstance(raw_year, str) and raw_year.strip().isdigit():
                year_ov = int(raw_year.strip())
            if year_ov is None and title_ov and ai_hint and type(ai_hint.get("year")) is int:
                year_ov = ai_hint["year"]
            raw_tmdb = ov.get("tmdbid")
            tmdb_ov: int | None = None
            if isinstance(raw_tmdb, int) and not isinstance(raw_tmdb, bool) and raw_tmdb > 0:
                tmdb_ov = raw_tmdb
            elif isinstance(raw_tmdb, str) and raw_tmdb.strip().isdigit() and int(raw_tmdb.strip()) > 0:
                tmdb_ov = int(raw_tmdb.strip())

            def _run_sync() -> dict[str, Any]:
                with self.pipeline.scope(ctx):
                    return collection_split.identify_movie_file(
                        fname,
                        title_override=title_ov,
                        year_override=year_ov,
                        tmdbid_override=tmdb_ov,
                        hint_name=hint_name,
                        skip_tmdb=scan_only,
                        language=language,
                        timeout=timeout,
                    )

            if scan_only:
                info = _run_sync()
            else:
                async with sem:
                    info = await asyncio.to_thread(_run_sync)

            temp_parsed = ParsedResource(
                is_media=True,
                media_type="movie",
                title=info.get("title") or info.get("guessed_title") or "",
                year=info.get("year"),
                resolution=info.get("resolution"),
                release=info.get("release") or {},
                genre_ids=list(info.get("genre_ids") or []),
                origin_country=list(info.get("origin_country") or []),
            )
            routed = await self._route_movie_target(ctx, temp_parsed)
            return {
                "file_id": str(video["id"]) if video.get("id") is not None else None,
                "file_name": fname,
                "size": video.get("size") if type(video.get("size")) is int else None,
                "selected": not bool(info.get("is_extra")),
                "is_extra": bool(info.get("is_extra")),
                "guessed_title": info.get("guessed_title") or "",
                "guessed_year": info.get("guessed_year"),
                "resolution": info.get("resolution"),
                "matched": bool(info.get("matched")),
                "title": info.get("title") or "",
                "original_title": info.get("original_title") or "",
                "year": info.get("year"),
                "tmdbid": info.get("tmdbid"),
                "poster_path": info.get("poster_path"),
                "rating": info.get("rating"),
                "genre_ids": list(info.get("genre_ids") or []),
                "origin_country": list(info.get("origin_country") or []),
                "collection_name": info.get("collection_name") or "",
                "target_preview": routed["preview"],
                "candidates": list(info.get("candidates") or []),
                "note": info.get("note") or "",
                "error": info.get("error"),
                "dirty": bool(info.get("dirty")),
                "ai_assisted": bool(ai_hint and title_ov),
                "ai_title": str((ai_hint or {}).get("title") or ""),
                "ai_year": (ai_hint or {}).get("year"),
                "ai_confidence": (ai_hint or {}).get("confidence"),
            }

        if scan_only:
            return list(await asyncio.gather(*(_identify_one(v) for v in videos)))

        # 脏标题以 AI 解析为主路径：先本地快析分流，干净标题规则直查 TMDB 省调用，
        # 脏标题批量 AI 提取片名/年份后再经 TMDB 校验；干净但未命中的再走一轮 AI 兜底。
        scanned = [collection_split.parse_movie_filename(str(v.get("name") or "")) for v in videos]
        def _has_override(v: dict[str, Any]) -> bool:
            ov = override_map.get(str(v.get("name") or ""))
            return isinstance(ov, dict) and bool(str(ov.get("title") or "").strip() or ov.get("tmdbid"))
        dirty_idx = [i for i, (v, p) in enumerate(zip(videos, scanned, strict=True))
                     if p.get("dirty") and not p.get("is_extra") and not _has_override(v)]
        ai_hints: dict[str, dict[str, Any]] = {}
        if dirty_idx:
            state = runtime.PluginState(self.store, ai_identify.CACHE_PLUGIN)
            with self.pipeline.scope(ctx):
                ai_hints = await ai_identify.identify_titles(
                    [str(videos[i].get("name") or "") for i in dirty_idx],
                    state=state, task_id=ctx.task_id,
                    context=f"合集拆分：{ctx.parsed.title if ctx.parsed else ''}")
        results = list(await asyncio.gather(*(
            _identify_one(v, ai_hints.get(str(v.get("name") or ""))) for v in videos)))
        retry_idx = [i for i, (v, r) in enumerate(zip(videos, results, strict=True))
                     if not r.get("matched") and not r.get("is_extra")
                     and not _has_override(v) and str(v.get("name") or "") not in ai_hints]
        if retry_idx:
            state = runtime.PluginState(self.store, ai_identify.CACHE_PLUGIN)
            with self.pipeline.scope(ctx):
                more = await ai_identify.identify_titles(
                    [str(videos[i].get("name") or "") for i in retry_idx],
                    state=state, task_id=ctx.task_id,
                    context=f"合集拆分未命中兜底：{ctx.parsed.title if ctx.parsed else ''}")
            if more:
                redone = await asyncio.gather(*(
                    _identify_one(videos[i], more.get(str(videos[i].get("name") or "")))
                    for i in retry_idx))
                for i, item in zip(retry_idx, redone, strict=True):
                    if item.get("matched") or item.get("ai_assisted"):
                        results[i] = item
        return results

    def _split_jobs_store(self) -> dict[str, dict[str, Any]]:
        jobs = getattr(self, "_split_preview_jobs", None)
        if jobs is None:
            jobs = {}
            self._split_preview_jobs = jobs
        return jobs

    @staticmethod
    def _serialize_split_job(job: dict[str, Any]) -> dict[str, Any]:
        items = list(job.get("items") or [])
        return {
            "task_id": str(job["task_id"]),
            "mode": str(job.get("mode") or "staged"),
            "phase": str(job.get("phase") or "scanning"),
            "scanned_dirs": int(job.get("scanned_dirs") or 0),
            "found_videos": int(job.get("found_videos") or 0),
            "matched_done": int(job.get("matched_done") or 0),
            "matched_total": int(job.get("matched_total") or 0),
            "total": len(items),
            "matched_count": sum(1 for it in items if it.get("matched")),
            "updated_at": float(job.get("updated_at") or time.time()),
            "error": job.get("error"),
            "items": items,
        }

    def _drop_split_preview_job(self, task_id: str) -> None:
        jobs = self._split_jobs_store()
        old = jobs.pop(task_id, None)
        if old:
            bg = old.get("_task")
            if isinstance(bg, asyncio.Task) and not bg.done():
                bg.cancel()

    async def start_split_preview_job(self, task_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
        """启动或复用服务端后台拆包预览任务：大包扫描与 TMDB 匹配均在后台运行，网页切后台断连也不丢进度。"""
        self.pipeline.reload_config()
        ctx, mode = self._require_split_source(task_id)
        jobs = self._split_jobs_store()
        now_mono = time.monotonic()

        # 清理 30 分钟前已结束的旧任务，避免常驻内存膨胀
        if len(jobs) > 24:
            for k in list(jobs.keys()):
                entry = jobs.get(k)
                if not entry or k == task_id:
                    continue
                fin = entry.get("finished_mono")
                if fin is not None and now_mono - fin > 1800.0:
                    jobs.pop(k, None)

        existing = jobs.get(task_id)
        if existing and not force_refresh:
            bg = existing.get("_task")
            phase = existing.get("phase")
            if phase in ("scanning", "matching") and isinstance(bg, asyncio.Task) and not bg.done():
                return self._serialize_split_job(existing)
            fin = existing.get("finished_mono")
            if phase == "done" and fin is not None and now_mono - fin < 1800.0:
                return self._serialize_split_job(existing)

        if existing:
            old_bg = existing.get("_task")
            if isinstance(old_bg, asyncio.Task) and not old_bg.done():
                old_bg.cancel()

        job: dict[str, Any] = {
            "task_id": task_id,
            "mode": mode,
            "phase": "scanning",
            "scanned_dirs": 0,
            "found_videos": 0,
            "matched_done": 0,
            "matched_total": 0,
            "updated_at": time.time(),
            "started_mono": now_mono,
            "finished_mono": None,
            "error": None,
            "items": [],
            "_task": None,
        }
        jobs[task_id] = job
        job["_task"] = asyncio.create_task(self._run_split_preview_job(job, ctx, force_refresh=force_refresh))
        return self._serialize_split_job(job)

    def get_split_preview_job(self, task_id: str) -> dict[str, Any]:
        """获取指定任务的后台拆包预览进度与当前已识别清单。"""
        job = self._split_jobs_store().get(task_id)
        if not job:
            raise NotFoundError("暂无进行中的拆包预览任务，请重新打开预览")
        return self._serialize_split_job(job)

    async def _run_split_preview_job(
        self,
        job: dict[str, Any],
        ctx: PipelineContext,
        *,
        force_refresh: bool = False,
    ) -> None:
        """后台执行 115 目录递归扫描 + 本地快析 + 分批并发 TMDB 匹配，实时刷新 job 状态。"""
        mode = str(job.get("mode") or "staged")

        def _on_progress(dirs_cnt: int, vids_cnt: int) -> None:
            job["scanned_dirs"] = max(int(job.get("scanned_dirs") or 0), int(dirs_cnt))
            job["found_videos"] = max(int(job.get("found_videos") or 0), int(vids_cnt))
            job["updated_at"] = time.time()

        try:
            videos = await self._staged_videos_for_split(
                ctx,
                allow_fallback_candidates=True,
                source_mode=mode,
                use_cache=not force_refresh,
                force_refresh=force_refresh,
                on_progress=_on_progress,
            )
            if not videos:
                raise ValueError(
                    "115 分享内没有可拆分的视频文件，请确认分享是否有效"
                    if mode == "share"
                    else "暂存目录里没有可拆分的视频文件，请先点击「核验」确认文件状态"
                )
            job["found_videos"] = len(videos)
            scanned_items = await self._identify_split_videos(ctx, videos, scan_only=True)
            job["items"] = scanned_items
            job["updated_at"] = time.time()

            need_indices = [idx for idx, it in enumerate(scanned_items) if not it.get("is_extra")]
            if not need_indices:
                job["phase"] = "done"
                job["finished_mono"] = time.monotonic()
                job["updated_at"] = time.time()
                return

            job["phase"] = "matching"
            job["matched_total"] = len(need_indices)
            job["matched_done"] = 0
            job["updated_at"] = time.time()

            batch_size = 60  # 大批量合并 AI 脏标题调用（内部 TMDB 并发仍限 6）
            for start in range(0, len(need_indices), batch_size):
                batch_indices = need_indices[start:start + batch_size]
                batch_videos = [videos[i] for i in batch_indices]
                try:
                    enriched = await self._identify_split_videos(ctx, batch_videos, scan_only=False)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - 单批 TMDB 异常不阻断其余影片
                    log.warning("后台拆包 TMDB 批次匹配失败（已跳过继续）：%s", exc)
                    enriched = []
                if enriched:
                    updated_items = list(job["items"])
                    for idx, item_data in zip(batch_indices, enriched, strict=False):
                        if idx < len(updated_items):
                            updated_items[idx] = item_data
                    job["items"] = updated_items
                job["matched_done"] = min(len(need_indices), start + len(batch_indices))
                job["updated_at"] = time.time()

            job["phase"] = "done"
            job["finished_mono"] = time.monotonic()
            job["updated_at"] = time.time()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            job["phase"] = "error"
            job["error"] = str(exc) or "后台识别合集失败，请稍后重试"
            job["finished_mono"] = time.monotonic()
            job["updated_at"] = time.time()

    async def preview_split_collection(
        self,
        task_id: str,
        *,
        overrides: dict[str, dict[str, Any]] | None = None,
        only_files: list[str] | None = None,
        scan_only: bool = False,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """扫描待拆分合集视频（已落盘暂存目录或 115 分享清单），支持两段式快速清单、单文件重查与分批并发 TMDB 补全。"""
        self.pipeline.reload_config()
        ctx, mode = self._require_split_source(task_id)
        wanted_set = {str(name).strip() for name in (only_files or []) if str(name).strip()}
        videos = await self._staged_videos_for_split(
            ctx,
            allow_fallback_candidates=True,
            source_mode=mode,
            use_cache=bool(wanted_set) or (not force_refresh),
            force_refresh=force_refresh,
        )
        if not videos:
            raise ValueError(
                "115 分享内没有可拆分的视频文件，请确认分享是否有效"
                if mode == "share"
                else "暂存目录里没有可拆分的视频文件，请先点击「核验」确认文件状态"
            )

        if wanted_set:
            videos = [v for v in videos if str(v.get("name") or "") in wanted_set]
            if not videos:
                raise ValueError("未找到需要重新识别的文件")

        results = await self._identify_split_videos(
            ctx,
            videos,
            overrides=overrides,
            scan_only=scan_only,
        )
        # 若该任务有后台预览缓存，顺手把单文件重查结果同步进去，方便关闭重开后保留用户修正
        if wanted_set and results:
            job = self._split_jobs_store().get(task_id)
            if job and isinstance(job.get("items"), list):
                by_name = {str(r.get("file_name") or ""): r for r in results}
                job["items"] = [by_name.get(str(it.get("file_name") or ""), it) for it in job["items"]]
                job["updated_at"] = time.time()

        return {
            "task_id": task_id,
            "mode": mode,
            "scan_only": scan_only,
            "total": len(results),
            "matched_count": sum(1 for r in results if r["matched"]),
            "items": results,
        }

    async def split_collection_files(self, task_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        """将多部电影合集拆分为独立子任务（暂存合集零重下原地整理；115 分享合集按勾选单文件独立转存整理）并关闭父任务。"""
        self.pipeline.reload_config()
        if not isinstance(items, list) or not items:
            raise ValueError("请至少勾选一部要拆分入库的电影")
        ctx, mode = self._require_split_source(task_id)
        prev_state = ctx.state
        parent_storage = ctx.ns("storage")
        parent_manifest = parent_storage.get("manifest") if mode == "staged" else None
        if mode == "staged" and (not isinstance(parent_manifest, dict) or parent_manifest.get("staging_cid") in (None, "")):
            raise ConflictError("该任务缺少暂存目录信息，无法拆分入库")

        staged_videos = await self._staged_videos_for_split(
            ctx,
            allow_fallback_candidates=False,
            source_mode=mode,
            use_cache=True,
        )
        if not staged_videos:
            raise ValueError(
                "115 分享内未找到可拆分的视频文件，请确认分享是否有效"
                if mode == "share"
                else "115 暂存目录内未找到可拆分的视频文件，请先核验文件状态"
            )

        by_id = {str(v["id"]): v for v in staged_videos if v.get("id") is not None}
        by_name = {str(v["name"]): v for v in staged_videos if v.get("name")}

        selected_specs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        seen_file_ids: set[str] = set()
        for raw_item in items:
            if not isinstance(raw_item, dict):
                continue
            fid = str(raw_item.get("file_id") or "").strip()
            fname = str(raw_item.get("file_name") or "").strip()
            file_rec = by_id.get(fid) if fid else None
            if file_rec is None and fname:
                file_rec = by_name.get(fname)
            if file_rec is None or file_rec.get("id") is None:
                raise ValueError(f"未找到文件「{fname or fid}」，请刷新预览后重试")
            key = str(file_rec["id"])
            if key in seen_file_ids:
                continue
            seen_file_ids.add(key)
            selected_specs.append((raw_item, file_rec))

        if not selected_specs:
            raise ValueError("请至少勾选一部有效的视频文件")

        with self.pipeline.scope(ctx):
            language = str(runtime.get("tmdb.language", "zh-CN") or "zh-CN")
            timeout = float(runtime.get("tmdb.timeout", 10) or 10)
            provider_name = str(parent_storage.get("provider") or runtime.storage_name(ctx, self.pipeline.task_config(ctx)) or "p115")

        parent_code = (ctx.parsed.link_code() if ctx.parsed else None) or f"task:{ctx.task_id}"
        parent_share_code = (ctx.parsed.share_code if ctx.parsed else None) or ""
        parent_receive_code = ctx.parsed.receive_code if ctx.parsed else None
        sem = asyncio.Semaphore(4)

        async def _prepare_child_meta(raw_item: dict[str, Any], file_rec: dict[str, Any]) -> dict[str, Any]:
            fname = str(file_rec.get("name") or "")
            user_title = str(raw_item.get("title") or "").strip()
            raw_year = raw_item.get("year")
            user_year: int | None = None
            if isinstance(raw_year, int) and not isinstance(raw_year, bool) and 1900 <= raw_year <= 2100:
                user_year = raw_year
            elif isinstance(raw_year, str) and raw_year.strip().isdigit():
                val = int(raw_year.strip())
                if 1900 <= val <= 2100:
                    user_year = val
            raw_tmdb = raw_item.get("tmdbid")
            user_tmdb: int | None = None
            if isinstance(raw_tmdb, int) and not isinstance(raw_tmdb, bool) and raw_tmdb > 0:
                user_tmdb = raw_tmdb
            elif isinstance(raw_tmdb, str) and raw_tmdb.strip().isdigit() and int(raw_tmdb.strip()) > 0:
                user_tmdb = int(raw_tmdb.strip())

            parsed_fn = collection_split.parse_movie_filename(fname)

            def _fetch_sync() -> dict[str, Any]:
                with self.pipeline.scope(ctx):
                    if user_tmdb is not None:
                        return collection_split.identify_movie_file(
                            fname,
                            title_override=user_title or None,
                            year_override=user_year,
                            tmdbid_override=user_tmdb,
                            language=language,
                            timeout=timeout,
                        )
                    if user_title:
                        # 用户在预览里已明确确认自定义片名（未绑 tmdbid），尊重用户输入，不再强行覆盖片名
                        return {
                            "file_name": fname,
                            "guessed_title": parsed_fn["title"],
                            "guessed_year": parsed_fn["year"],
                            "resolution": parsed_fn["resolution"],
                            "release": parsed_fn["release"],
                            "matched": False,
                            "title": user_title,
                            "original_title": "",
                            "year": user_year if user_year is not None else parsed_fn["year"],
                            "tmdbid": None,
                            "poster_path": None,
                            "backdrop_path": None,
                            "overview": "",
                            "rating": None,
                            "genre_ids": [],
                            "origin_country": [],
                            "languages": [],
                            "cast": [],
                            "collection_id": None,
                            "collection_name": "",
                        }
                    return collection_split.identify_movie_file(
                        fname,
                        language=language,
                        timeout=timeout,
                    )

            async with sem:
                meta = await asyncio.to_thread(_fetch_sync)
            # 若用户手动改写了片名且同时保留了 tmdbid，以 TMDB 规范名为准除非用户改了不同片名
            if user_title and not meta.get("matched"):
                meta["title"] = user_title
            if user_year is not None and not meta.get("year"):
                meta["year"] = user_year
            return meta

        # 幂等：子任务 id 确定性派生，已存在的（上次拆分中途崩溃/双击/并发）直接跳过并计入结果，
        # 绝不 save_task 覆盖——upsert 会把已推进的子任务状态重置。save_task 本身无 CAS，
        # 并发窗口内两路同时查不到时仍可能先后写入同一 id，但不会产生重复子任务。
        existing_children: dict[str, PipelineContext] = {}
        for _, file_rec in selected_specs:
            child_id = self._split_child_id(ctx.task_id, str(file_rec["id"]))
            found = self.store.get_task(child_id)
            if found is None:
                continue
            if str((found.meta.get("task") or {}).get("split_from") or "") != ctx.task_id:
                raise ConflictError(f"拆分子任务 id 冲突（{child_id}），请稍后重试")
            existing_children[str(file_rec["id"])] = found

        new_specs = [spec for spec in selected_specs if str(spec[1]["id"]) not in existing_children]
        prepared_metas = await asyncio.gather(
            *(_prepare_child_meta(raw_item, file_rec) for raw_item, file_rec in new_specs))
        meta_by_fid = {
            str(file_rec["id"]): meta
            for (_, file_rec), meta in zip(new_specs, prepared_metas, strict=True)
        }

        created_summary: list[dict[str, Any]] = []
        created_ids: list[str] = []
        existing_count = 0

        for _, file_rec in selected_specs:
            fid = str(file_rec["id"])
            fname = str(file_rec.get("name") or "")
            existing = existing_children.get(fid)
            if existing is not None:
                existing_count += 1
                created_ids.append(existing.task_id)
                created_summary.append(
                    {
                        "task_id": existing.task_id,
                        "file_id": fid,
                        "file_name": fname,
                        "title": (existing.parsed.title if existing.parsed else None) or "",
                        "year": existing.parsed.year if existing.parsed else None,
                        "tmdbid": (existing.meta.get("tmdb") or {}).get("tmdbid"),
                        "state": existing.state.value,
                        "target_preview": (existing.meta.get("library") or {}).get("preview") or "",
                        "existing": True,
                    }
                )
                continue
            meta = meta_by_fid[fid]
            final_title = str(meta.get("title") or meta.get("guessed_title") or "").strip()
            final_year = meta.get("year")
            child_share_code = parent_share_code if mode == "share" else f"{parent_code}#split:{fid}"

            raw_fields: dict[str, Any] = {}
            if meta.get("tmdbid"):
                raw_fields["tmdbid"] = int(meta["tmdbid"])
                raw_fields["metadata_source"] = "TMDB"
            for field in (
                "poster_path",
                "backdrop_path",
                "original_title",
                "overview",
                "rating",
                "languages",
                "cast",
                "collection_id",
                "collection_name",
            ):
                if meta.get(field):
                    raw_fields[field] = meta[field]

            child_parsed = ParsedResource(
                is_media=True,
                media_type="movie",
                title=final_title or None,
                year=final_year,
                resolution=meta.get("resolution") or (ctx.parsed.resolution if ctx.parsed else None),
                release=dict(meta.get("release") or {}),
                genre_ids=list(meta.get("genre_ids") or []),
                origin_country=list(meta.get("origin_country") or []),
                share_code=child_share_code,
                receive_code=parent_receive_code if mode == "share" else None,
                raw_fields=raw_fields,
            )
            routed = await self._route_movie_target(ctx, child_parsed)

            child_raw = RawMessage(
                source=ctx.raw.source,
                msg_id=f"split-{ctx.task_id}-{fid}",
                text=f"合集拆分：{final_title or fname}" + (f" ({final_year})" if final_year else "") + f"\n文件：{fname}",
                urls=list(ctx.raw.urls) if mode == "share" else [],
                extra={
                    "split_from": ctx.task_id,
                    "split_file_id": fid,
                    "direct_save": True,
                },
            )
            child_ctx = PipelineContext(
                raw=child_raw,
                task_id=self._split_child_id(ctx.task_id, fid),
                source_rule=dict(ctx.source_rule),
                parsed=child_parsed,
                save_dir_alias=routed["alias"],
                save_dir_cid=routed["cid"],
            )
            if meta.get("matched") and meta.get("tmdbid"):
                child_ctx.ns("tmdb").update(
                    matched=True,
                    tmdbid=int(meta["tmdbid"]),
                    kind="movie",
                    score=float(meta.get("score") or 1.0),
                )
            else:
                child_ctx.ns("tmdb")["matched"] = False

            lib_ns = child_ctx.ns("library")
            if routed.get("category_path"):
                lib_ns["category_path"] = routed["category_path"]
                lib_ns["relative_category"] = routed["relative_category"]
            lib_ns["preview"] = routed["preview"]
            if routed.get("note"):
                lib_ns["note"] = routed["note"]

            child_storage = child_ctx.ns("storage")
            child_storage["provider"] = provider_name
            # 选择上下文持久化成一等公民：完整文件记录 + 兼容存量的 split_file_id/selection_hints，
            # 执行/重试走快速通道，不再全量列包重新筛选。
            child_storage["split_file"] = self._split_file_record(file_rec)
            child_storage["split_file_id"] = fid
            child_task_ns = child_ctx.ns("task")
            child_task_ns["approved_by_user"] = True
            child_task_ns["split_from"] = ctx.task_id

            if mode == "share":
                # 115 分享合集：按单文件精准选定后直接排队独立转存 + 整理，互不撞去重锁
                child_storage["selection_hints"] = {"movie_file": fname, "user_selected": True}
                child_task_ns["retry_from"] = TaskState.QUEUED.value
                if final_title:
                    child_ctx.state = TaskState.QUEUED
                    child_ctx.log(
                        f"从 115 分享合集 {ctx.task_id} 拆分创建：文件「{fname}」→「{final_title}」"
                        + (f" ({final_year})" if final_year else "")
                        + f"，目标位置：{routed['preview']}，已排队按单文件转存并整理"
                    )
                else:
                    child_ctx.state = TaskState.NEED_MANUAL
                    child_ctx.log(f"从 115 分享合集 {ctx.task_id} 拆分创建：文件「{fname}」缺少片名，请补充片名后重试")
            else:
                assert parent_manifest is not None
                to_cid_val: int | str = int(routed["cid"]) if str(routed["cid"]).isdecimal() else routed["cid"]
                child_manifest = {
                    "to_cid": to_cid_val,
                    "staging_cid": parent_manifest["staging_cid"],
                    "staging_parent_cid": parent_manifest.get("staging_parent_cid"),
                    "files": [file_rec],
                    "episodes": [],
                    "season": None,
                    "pairs": [],
                }
                child_storage["phase"] = "stored"
                child_storage["manifest"] = child_manifest
                child_storage["landed"] = [file_rec]
                child_storage["identity"] = {
                    "provider": provider_name,
                    "cid": routed["cid"],
                    "share_code": child_share_code,
                    "work": works.of(child_parsed, child_ctx.meta.get("tmdb")),
                    "title": child_parsed.title,
                    "season": None,
                    "episodes": [],
                    "pairs": [],
                }
                child_storage["pending_dedup_commit"] = True
                child_ctx.result = {"storage_verified": True, "verified": False, "via": "collection_split"}
                child_task_ns["retry_from"] = TaskState.STORED.value
                if final_title:
                    child_ctx.state = TaskState.STORED
                    child_ctx.log(
                        f"从合集任务 {ctx.task_id} 拆分创建（零重下）：文件「{fname}」→「{final_title}」"
                        + (f" ({final_year})" if final_year else "")
                        + f"，目标位置：{routed['preview']}，已排队原地整理入库"
                    )
                else:
                    child_ctx.state = TaskState.NEED_MANUAL
                    child_ctx.log(f"从合集任务 {ctx.task_id} 拆分创建：文件「{fname}」缺少片名，请补充片名后重新整理")

            # 用户主动勾选拆分入库：若该电影此前在「不再接收」中，自动移出
            blocked = ignored.match(self.store.ignored_works(), child_parsed, child_ctx.meta.get("tmdb", {}))
            if blocked and blocked.get("id") is not None:
                self.store.remove_ignored_work(int(blocked["id"]))
                child_ctx.log(f"合集拆分主动入库，已自动移出「不再接收」名单：《{blocked['title']}》")

            self.store.save_task(child_ctx)
            created_ids.append(child_ctx.task_id)
            created_summary.append(
                {
                    "task_id": child_ctx.task_id,
                    "file_id": fid,
                    "file_name": fname,
                    "title": final_title,
                    "year": final_year,
                    "tmdbid": meta.get("tmdbid"),
                    "state": child_ctx.state.value,
                    "target_preview": routed["preview"],
                    "existing": False,
                }
            )

        if mode == "staged":
            # 清理父任务的云下载记录（不删暂存目录中的已下载文件，由最后一部子电影整理完后自动清理）
            storage_provider = self.pipeline.services.storage_for(ctx)
            if hasattr(storage_provider, "drop_cloud_records"):
                self._sync_storage_cooldown(ctx)
                try:
                    with self.pipeline.scope(ctx):
                        await storage_provider.drop_cloud_records(ctx)
                finally:
                    self._sync_storage_cooldown(ctx, push=True)

        for key in ("manual_candidates", "manual_selection_needed", "auto_recheck", "selection_hints", "abandon"):
            parent_storage.pop(key, None)
        parent_storage["phase"] = "split"
        parent_storage["split_children"] = created_ids
        titles_preview = "、".join(c["title"] or c["file_name"] for c in created_summary[:4])
        more = f" 等 {len(created_summary)} 部" if len(created_summary) > 4 else ""
        ctx.state = TaskState.SKIPPED
        ctx.log(
            f"已按多部电影拆分为 {len(created_summary)} 个独立{' 115 分享转存' if mode == 'share' else '（零重下）入库'}任务："
            f"{titles_preview}{more}"
        )
        self._update(ctx, expected=prev_state)
        self.store.release_resource(ctx.task_id)
        self._drop_split_preview_job(task_id)

        return {
            "ok": True,
            "parent_task_id": task_id,
            "created_count": len(created_summary),
            "existing_count": existing_count,
            "children": created_summary,
        }

    def patch_parsed(self, task_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        ctx = self._require_context(task_id)
        self._require_editable(ctx)
        storage = ctx.ns("storage")
        if (
            storage.get("manifest")
            and storage.get("phase") != "stored"
            and not (ctx.state == TaskState.NEED_MANUAL and storage.get("manual_selection_needed"))
        ):
            raise ConflictError("转存结果未核验，不能修改解析结果")
        validate_resource(patch)
        if "ed2k" in patch:
            raise ValueError("电驴链接按消息原文识别，不能修改")
        if "magnet" in patch:
            raise ValueError("磁力链接按消息原文识别，不能修改")
        if (storage.get("landed") or storage.get("manifest")) and set(patch) & {"share_code", "receive_code", "links"}:
            raise ConflictError("已进入转存或云下载的任务不能修改分享标识")
        before = asdict(ctx.parsed or ParsedResource())
        values = dict(before)
        values.update(patch)
        # 从剧集/动漫修正为电影时，自动清除残留的季号与集号，防止整理/筛选阶段继续按剧集索要集号
        if values.get("media_type") == "movie":
            if "season" not in patch:
                values["season"] = None
            if "episodes" not in patch:
                values["episodes"] = []
        ctx.parsed = ParsedResource(**validate_resource(values))
        if patch.get("is_ad"):
            ctx.ns("parse")["ad_by_user"] = True  # 随后重新匹配 TMDB 时不撤销人工判断；重新解析时随 parse 一起清掉
        if any(before.get(key) != getattr(ctx.parsed, key) for key in ("title", "year", "media_type")):
            # 片名或类型改了，原来的 TMDB 匹配（含 tmdbid、海报）不再可信；随后按新片名重新匹配
            ctx.meta.pop("tmdb", None)
            for key in ("tmdbid", "poster_path", "backdrop_path", "rating", "languages", "cast", "original_title",
                        "overview"):
                ctx.parsed.raw_fields.pop(key, None)
        share_changed = any(before.get(key) != getattr(ctx.parsed, key) for key in ("share_code", "receive_code", "links"))
        identity_changed = any(before.get(key) != getattr(ctx.parsed, key) for key in ("title", "year", "media_type"))
        qual_or_ep_changed = any(before.get(key) != getattr(ctx.parsed, key) for key in ("resolution", "season", "episodes"))
        media_type_changed = before.get("media_type") != getattr(ctx.parsed, "media_type", None)
        if share_changed or identity_changed or qual_or_ep_changed:
            ctx.meta.pop("external_library", None)
            task_ns = ctx.ns("task")
            cur_round = int(task_ns.get("approval_round") or 0)
            if ctx.state == TaskState.PENDING_APPROVAL and (share_changed or cur_round > 0):
                # 授权对象（分享链接）变更或已进入二次确认轮次后再改识别信息：作废旧轮次卡片/动作
                task_ns["approval_round"] = cur_round + 1
                task_ns["generation"] = int(task_ns.get("generation") or 0) + 1
            if not storage.get("landed") and (share_changed or identity_changed):
                task_ns.pop("approved_by_user", None)
        if ctx.state == TaskState.NEED_MANUAL and identity_changed:
            # 待人工离线/暂存任务改完片名或类型后，清除旧的筛选提示与陈旧报错；类型切换时同步清理目录以便按新类型落盘
            storage.pop("selection_hints", None)
            if media_type_changed and not storage.get("landed"):
                ctx.save_dir_alias = None
                ctx.save_dir_cid = None
        if share_changed:
            ctx.meta.pop("share", None)
            # 分享换了，旧分享的已选文件记录作废，执行端不能拿旧 file_id 走快速通道
            storage.pop("split_file", None)
            storage.pop("split_file_id", None)
        ctx.ns("organize").pop("plan", None)
        ctx.log("管理端修正了解析结果")
        self._update(ctx, expected=ctx.state)
        after = asdict(ctx.parsed)
        changes = {key: [before[key], after[key]] for key in MEDIA_SCHEMA["properties"]
                   if key in after and before.get(key) != after[key]}
        if changes:
            # result 是修正后的完整识别结果，作为同来源后续解析的示例与本地评测的标准答案。
            self._record(ctx, "correct", {"changes": changes, "result": {
                key: after[key] for key in MEDIA_SCHEMA["properties"] if key in after}})
        return self.get_task(task_id)

    async def correct_parsed(self, task_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        """修正识别结果，待审批与待人工任务随后按修正后的片名重新核对 TMDB 并更新元数据（不调用 LLM）。"""
        self.patch_parsed(task_id, patch)
        await self.pipeline.refresh_task(task_id)
        return self.get_task(task_id)

    async def preview_link(
        self,
        text: str,
        *,
        urls: list[str] | None = None,
        use_ai: bool | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """粘贴链接（115 分享 / 电驴 / 磁力 / 资源站链接）即时预识别。

        明确区分是否配置 AI：已配置 AI 时默认启用 AI 深度识别（可传 use_ai=False 切仅规则）；
        未配置 AI 时自动走确定性规则 + TMDB 补全，绝不报错阻断。
        """
        self.pipeline.reload_config()
        cleaned_text = (text or "").strip()
        cleaned_urls = [u.strip() for u in (urls or []) if isinstance(u, str) and u.strip()]
        if not cleaned_text and not cleaned_urls:
            raise ValueError("请粘贴 115 分享、电驴、磁力或资源站链接")

        combined_text = cleaned_text or "\n".join(cleaned_urls)
        effective_text = combined_text
        effective_urls = list(cleaned_urls)

        temp_raw = RawMessage(source="手动提交", msg_id="preview-tmp", text=effective_text, urls=effective_urls)
        temp_ctx = PipelineContext(
            raw=temp_raw,
            task_id="preview-tmp",
            source_rule=dict(self.pipeline.rule_for("手动提交")),
            save_dir_alias=self.pipeline.cfg["defaults"]["save_to"],
            save_dir_cid=str(self.pipeline.save_dirs.get(self.pipeline.cfg["defaults"]["save_to"]) or ""),
        )
        storage = self.pipeline.services.storage_for(temp_ctx)

        has_builtin = bool(
            parse_115_url(effective_text, effective_urls)[1]
            or parse_ed2k(effective_text, effective_urls)
            or parse_magnet(effective_text, effective_urls)
        )
        resolved_from_web = False
        if not has_builtin:
            resolved_web = await self._resolve_web_source_url(effective_text, effective_urls)
            if resolved_web is not None:
                effective_text, effective_urls = resolved_web
                resolved_from_web = True
                has_builtin = bool(
                    parse_115_url(effective_text, effective_urls)[1]
                    or parse_ed2k(effective_text, effective_urls)
                    or parse_magnet(effective_text, effective_urls)
                )
        if not has_builtin and not (hasattr(storage, "extract_links") and storage.extract_links(effective_text, effective_urls)):
            raise ValueError("未在内容中识别到 115 分享、电驴、磁力或支持的资源站链接")

        # 115 分享链接：只读拉取根目录名与视频清单（不占空间、不转存），让裸链接也能自动识别
        share_info: dict[str, Any] | None = None
        _, share_code, recv_code = parse_115_url(effective_text, effective_urls)
        if share_code and hasattr(storage, "preview_share") and getattr(storage, "ready", lambda: True)():
            def _read_share_sync() -> dict[str, Any]:
                with self.pipeline.scope(temp_ctx):
                    return storage.preview_share(share_code, recv_code)

            try:
                share_info = await asyncio.wait_for(asyncio.to_thread(_read_share_sync), timeout=12.0)
            except Exception as exc:  # noqa: BLE001 - 读取分享异常不阻断预览，允许继续按文案或手填
                log.warning("预览读取 115 分享失败（%s）：%s", share_code, exc)
                share_info = {"ok": False, "unavailable": None, "root_names": [], "files": [], "total_size": 0}

        with self.pipeline.scope(temp_ctx):
            result = await link_preview.analyze_pasted_link(
                effective_text,
                urls=effective_urls,
                share_info=share_info,
                use_ai=use_ai,
                overrides=overrides,
                cfg=self.pipeline.cfg,
            )

        if resolved_from_web and result.get("link_kind") == "unknown":
            result["link_kind"] = "web"

        temp_parsed = ParsedResource(
            is_media=True,
            media_type=result.get("media_type") or "movie",
            title=result.get("title") or None,
            year=result.get("year"),
            season=result.get("season"),
            episodes=list(result.get("episodes") or []),
            resolution=result.get("resolution"),
            genre_ids=list(result.get("genre_ids") or []),
            origin_country=list(result.get("origin_country") or []),
        )
        routed = await self._route_movie_target(temp_ctx, temp_parsed)
        result["target_preview"] = routed["preview"]
        result["resolved_from_web"] = resolved_from_web
        return result

    async def submit_message(
        self,
        text: str,
        *,
        urls: list[str] | None = None,
        save_dir_alias: str | None = None,
        source: str = "手动提交",
        extra: dict[str, Any] | None = None,
        auto_approve: bool = False,
        replace_task_id: str | None = None,
        overrides: dict[str, Any] | None = None,
        use_ai: bool | None = None,
    ) -> dict[str, Any]:
        """网页端提交包含 115 分享 / 电驴 / 磁力链接的消息。

        - ``auto_approve=False``（默认，送审片）：走完识别、TMDB 与分享读取并进入待确认列表；
        - ``auto_approve=True``（聚合搜片或粘贴预览确认直存 115）：跳过审片，直接进入 QUEUED 队列交由 Worker 转存 115。
        - ``overrides``（可选）：用户在粘贴预览卡确认/微调过的片名、年份、类型、季集与 tmdbid，直接作为结构化数据保留，绝不丢弃。
        """
        self.pipeline.reload_config()
        cleaned_text = (text or "").strip()
        cleaned_urls = [u.strip() for u in (urls or []) if isinstance(u, str) and u.strip()]
        if not cleaned_text and not cleaned_urls:
            raise ValueError("请粘贴包含资源链接的内容")
        if save_dir_alias:
            self._validate_alias(save_dir_alias)
        combined_text = cleaned_text or "\n".join(cleaned_urls)
        merged_extra = {"manual_submit": True, **(extra or {})}
        if auto_approve:
            merged_extra["direct_save"] = True

        # 若前端预览卡已确认或微调了元数据，打包进 structured_media，确保识别结果与预览所见 100% 一致
        ov = overrides if isinstance(overrides, dict) else {}
        if ov and "structured_media" not in merged_extra:
            ov_title = str(ov.get("title") or "").strip()
            if ov_title:
                sm: dict[str, Any] = {
                    "title": ov_title,
                    "source_label": (source or "手动提交").strip() or "手动提交",
                }
                if ov.get("media_type") in ("movie", "tv", "anime"):
                    sm["media_type"] = ov["media_type"]
                raw_y = ov.get("year")
                if isinstance(raw_y, int) and not isinstance(raw_y, bool) and 1900 <= raw_y <= 2100:
                    sm["year"] = raw_y
                elif isinstance(raw_y, str) and raw_y.strip().isdigit() and 1900 <= int(raw_y.strip()) <= 2100:
                    sm["year"] = int(raw_y.strip())
                raw_s = ov.get("season")
                if sm.get("media_type") != "movie":
                    if isinstance(raw_s, int) and not isinstance(raw_s, bool) and 0 <= raw_s <= 100:
                        sm["season"] = raw_s
                    elif isinstance(raw_s, str) and raw_s.strip().isdigit():
                        sm["season"] = int(raw_s.strip())
                    if isinstance(ov.get("episodes"), list):
                        eps = sorted({int(e) for e in ov["episodes"] if isinstance(e, int) and 1 <= e <= 2000})
                        if eps:
                            sm["episodes"] = eps
                for k in ("original_title", "resolution", "poster", "overview"):
                    val = str(ov.get(k) or "").strip()
                    if val:
                        sm[k] = val
                if ov.get("poster_path") and not sm.get("poster"):
                    sm["poster"] = str(ov["poster_path"]).strip()
                merged_extra["structured_media"] = sm

        raw = RawMessage(
            source=(source or "手动提交").strip() or "手动提交",
            msg_id=f"manual-{uuid.uuid4().hex[:12]}",
            text=combined_text,
            urls=cleaned_urls,
            extra=merged_extra,
        )
        ctx = PipelineContext(raw=raw)
        storage = self.pipeline.services.storage_for(ctx)
        has_builtin = bool(
            parse_115_url(combined_text, cleaned_urls)[1]
            or parse_ed2k(combined_text, cleaned_urls)
            or parse_magnet(combined_text, cleaned_urls)
            or any(host in content.lower() for content in (combined_text, *cleaned_urls)
                   for host in ("telegra.ph/", "graph.org/"))
        )
        has_custom = bool(hasattr(storage, "extract_links") and storage.extract_links(combined_text, cleaned_urls))
        if not has_builtin and not has_custom:
            resolved_web = await self._resolve_web_source_url(combined_text, cleaned_urls)
            if resolved_web is not None:
                web_text, web_urls = resolved_web
                raw.text = web_text
                raw.urls = web_urls
                has_builtin = bool(
                    parse_115_url(web_text, web_urls)[1]
                    or parse_ed2k(web_text, web_urls)
                    or parse_magnet(web_text, web_urls)
                )
        if not has_builtin and not has_custom:
            raise ValueError("未在内容中识别到 115 分享、电驴或磁力链接")
        accepted = await self.pipeline.accept(ctx)
        if accepted is None:
            raise ConflictError("提交消息重复，请重试")
        # 手动提交走独立规则，避免被全局过滤/仅订阅策略静默丢弃
        ctx.source_rule = {
            **ctx.source_rule,
            "approval_mode": "auto" if auto_approve else "manual",
            "decision": "default",
            "subscriptions_only": False,
            **({"parser": "regex"} if use_ai is False else {}),
        }
        if save_dir_alias:
            ctx.save_dir_alias = save_dir_alias
            ctx.ns("library")["pinned"] = save_dir_alias
        self.store.save_task(ctx)
        await self.pipeline.process_received(ctx)
        fresh = self.store.get_task(ctx.task_id)
        if fresh and fresh.parsed and fresh.parsed.has_link():
            # 纯哈希裸磁力无片名时直存 115：写入占位名放行云下载，落地拿到真实文件名后再识别整理
            if auto_approve and not (fresh.parsed.title or "").strip() and fresh.parsed.magnet:
                h = str(fresh.parsed.magnet[0].get("hash") or "")[:8]
                fresh.parsed.title = f"磁力资源-{h or fresh.task_id[:6]}"
                fresh.parsed.media_type = fresh.parsed.media_type or "movie"
                fresh.ns("task")["auto_identify_on_land"] = True
                fresh.log("纯哈希裸磁力无片名：先送入 115 云下载，待落地拿到真实文件名后处理")
            # 用户主动通过聚合搜片或手动粘贴提交该作品：若原本在「不再接收」中，自动恢复接收，避免后续新集被静默吞掉
            blocked = ignored.match(self.store.ignored_works(), fresh.parsed, fresh.meta.get("tmdb", {}))
            if blocked and blocked.get("id") is not None:
                self.store.remove_ignored_work(int(blocked["id"]))
                fresh.ns("task")["auto_unignored"] = blocked["title"]
                fresh.log(f"主动提交该作品，已自动移出「不再接收」名单：《{blocked['title']}》")
            if auto_approve:
                if fresh.state not in (
                    TaskState.QUEUED,
                    TaskState.SAVING,
                    TaskState.STORED,
                    TaskState.ORGANIZING,
                    TaskState.DONE,
                ):
                    fresh.state = TaskState.QUEUED
                    fresh.ns("task")["approved_by_user"] = True
                    fresh.ns("library")["preview"] = self.pipeline.display_target(self.pipeline.target_preview(fresh))
                    fresh.log("已确认直存 115：跳过审片，直接加入转存队列")
                    self.store.save_task(fresh)
                elif blocked or fresh.ns("task").get("auto_identify_on_land"):
                    self.store.save_task(fresh)
            elif fresh.state in (TaskState.SKIPPED, TaskState.REJECTED):
                fresh.state = TaskState.PENDING_APPROVAL
                fresh.ns("library")["preview"] = self.pipeline.display_target(self.pipeline.target_preview(fresh))
                fresh.log("手动提交：保留在待确认列表供人工决定")
                self.store.save_task(fresh)
            elif blocked:
                self.store.save_task(fresh)
        if replace_task_id and replace_task_id.strip():
            try:
                await self.supersede_task(replace_task_id.strip(), new_task_id=ctx.task_id)
            except Exception as exc:  # noqa: BLE001 - 旧任务已变态或已删除时不影响新源入队
                log.warning("换源重搜自动关闭旧任务 %s 失败：%s", replace_task_id, exc)
        return self.get_task(ctx.task_id)

    async def _resolve_web_source_url(self, text: str, urls: list[str]) -> tuple[str, list[str]] | None:
        """通过扩展声明的 resolve_web_url 能力解析资源站下载页链接（如 btbtla.com/tdown/...）。"""
        seen: set[int] = set()
        for obj in self.pipeline.reg.instances():
            if id(obj) in seen:
                continue
            method_name = (getattr(obj, "provides", None) or {}).get("resolve_web_url")
            if not method_name:
                continue
            seen.add(id(obj))
            fn = getattr(obj, method_name, None)
            if fn is None:
                continue
            with self.pipeline.scope():
                res = await asyncio.to_thread(fn, text, urls)
            if isinstance(res, tuple) and len(res) == 2 and res[0] and res[1]:
                return str(res[0]), [str(u) for u in res[1]]
        return None

    def _validate_manual_input(self, text: Any, urls: list[str] | None = None) -> tuple[str, list[str]]:
        """校验手动投递文本并抽取可被当前默认存储识别的链接（支持 115 分享 / ed2k / magnet），避免写入无链接脏任务。"""
        if not isinstance(text, str):
            raise ValueError("投递内容必须是文本")
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("请输入包含有效链接的资源文本或链接")
        if len(cleaned) > 16000:
            raise ValueError("投递内容不能超过 16000 个字符")
        extracted_urls = list(dict.fromkeys([
            *(u.strip() for u in (urls or ()) if isinstance(u, str) and u.strip()),
            *re.findall(r"(?:https?://[^\s<>\"'\]）)]+|ed2k://\|file\|[^\s<>\"']+|magnet:\?[^\s<>\"']+)", cleaned, re.I),
        ]))
        storage_name = self.pipeline.cfg["defaults"]["storage"]
        storage = self.pipeline.reg.providers.get("storage", {}).get(storage_name)
        if hasattr(storage, "extract_links"):
            extracted = storage.extract_links(cleaned, extracted_urls) or {}
            has_link = False
            if isinstance(extracted, dict):
                own = extracted.get("links")
                if not isinstance(own, dict):
                    own = {storage_name: {k: v for k, v in extracted.items() if k != "links" and v}}
                links = {k: v for k, v in own.items() if v and (not isinstance(v, dict) or any(v.values()))}
                has_link = bool(links)
            if not has_link:
                raise ValueError("未检测到有效的分享链接")
        else:
            _, share_code, _ = parse_rules.parse_115_url(cleaned, extracted_urls)
            ed2k = [] if share_code else parse_rules.parse_ed2k(cleaned, extracted_urls)
            magnet = [] if (share_code or ed2k) else parse_rules.parse_magnet(cleaned, extracted_urls)
            if not share_code and not ed2k and not magnet:
                raise ValueError("未检测到有效的 115 分享、ed2k 或磁力链接")
        return cleaned, extracted_urls

    def validate_manual_text(self, text: Any, *, urls: list[str] | None = None) -> tuple[str, list[str]]:
        """对外公开的手动投递输入校验（供 Agent 工具与 Bot 复核链接有效性）。"""
        self.pipeline.reload_config()
        return self._validate_manual_input(text, urls)

    def has_manual_link(self, text: str | None, *, urls: list[str] | None = None) -> bool:
        """快速判断文本或附加链接中是否包含当前默认存储可受理的有效资源链接。"""
        body = (text or "").strip()
        if not body and urls:
            body = "\n".join(u for u in urls if isinstance(u, str) and u.strip())
        if not body:
            return False
        try:
            self._validate_manual_input(body, urls)
            return True
        except ValueError:
            return False

    async def submit_manual(
        self,
        text: str,
        *,
        save_dir_alias: str | None = None,
        auto_approve: bool = False,
        urls: list[str] | None = None,
    ) -> dict[str, Any]:
        """Bot / MCP / 对话助手手动投递资源链接或消息：校验后走统一入库识别链路。"""
        self.pipeline.reload_config()
        cleaned, extracted_urls = self._validate_manual_input(text, urls)
        alias: str | None = None
        if save_dir_alias is not None:
            if not isinstance(save_dir_alias, str):
                raise ValueError("保存目录别名必须是字符串")
            alias = save_dir_alias.strip() or None
        record = await self.submit_message(
            cleaned,
            urls=extracted_urls,
            save_dir_alias=alias,
            source="manual",
            auto_approve=auto_approve,
        )
        return {"ok": True, "task_id": record["task_id"], "state": record["state"]}
