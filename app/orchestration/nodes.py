"""LangGraph node implementations: parse, parallel research, plan, review, bounded replanning."""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from langgraph.types import interrupt
from pydantic import ValidationError

from app.agents.research import ResearchBranchResult, merge_research_branches
from app.models.itinerary import TravelPlan
from app.models.review import (
    IssueCategory,
    IssueSeverity,
    ReviewIssue,
    ReviewResult,
    combine_reviews,
)
from app.models.travel import ResearchBundle, TravelRequest, TravelRequestDraft
from app.orchestration.dependencies import WorkflowDependencies
from app.orchestration.state import TravelState
from app.services.planning import finalize_plan, summarize_plan

logger = logging.getLogger("tripmate.workflow")

_APPROVE_WORDS = {
    "approve",
    "approved",
    "yes",
    "y",
    "ok",
    "okay",
    "confirm",
    "confirmed",
    "同意",
    "确认",
    "通过",
    "好",
    "好的",
}


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))


def _parse_confirmation_answer(answer: Any) -> tuple[bool, str | None]:
    if isinstance(answer, bool):
        return answer, None
    if isinstance(answer, dict):
        approved_value = answer.get("approved", answer.get("decision", answer.get("confirm")))
        if isinstance(approved_value, str):
            approved = approved_value.strip().lower() in _APPROVE_WORDS
        else:
            approved = bool(approved_value)
        feedback = answer.get("feedback") or answer.get("comment") or answer.get("message")
        feedback_text = str(feedback).strip() if feedback is not None else ""
        return approved, feedback_text or None
    if isinstance(answer, str):
        text = answer.strip()
        if text.lower() in _APPROVE_WORDS:
            return True, None
        return False, text or None
    return False, None


class WorkflowNodes:
    def __init__(self, deps: WorkflowDependencies) -> None:
        self.deps = deps

    # ------------------------------------------------------------------ helpers
    def _emit(
        self,
        state: TravelState,
        event_type: str,
        message: str,
        data: dict[str, Any] | None = None,
        agent: str | None = None,
    ) -> None:
        self.deps.emit(
            trip_id=state.get("trip_id") or state.get("session_id") or "",
            type=event_type,
            message=message,
            data=data,
            agent=agent,
        )

    @staticmethod
    def _apply_requirement_warnings(plan: TravelPlan, state: TravelState) -> None:
        for warning in state.get("requirement_warnings") or []:
            if warning not in plan.warnings:
                plan.warnings.append(warning)
        memory = state.get("user_memory")
        if isinstance(memory, dict):
            for warning in memory.get("warnings") or []:
                if isinstance(warning, str) and warning not in plan.warnings:
                    plan.warnings.append(warning)

    @staticmethod
    def _memory_state(state: TravelState) -> dict[str, Any]:
        raw = state.get("user_memory")
        if not isinstance(raw, dict):
            return {"recalled": [], "stored_count": 0, "warnings": []}
        return {
            "recalled": list(raw.get("recalled") or []),
            "stored_count": int(raw.get("stored_count") or 0),
            "warnings": list(raw.get("warnings") or []),
        }

    async def _recall_memory(self, state: TravelState, request: TravelRequest) -> dict[str, Any]:
        """Recall long-term preferences without blocking planning on memory failures."""
        user_id = state.get("user_id")
        memory_service = self.deps.memory
        if not user_id or memory_service is None:
            return {}
        memory = self._memory_state(state)
        try:
            result = await memory_service.recall(user_id=user_id, request=request)
        except Exception as exc:  # defensive: a memory bug must not fail planning
            logger.warning("memory recall raised", exc_info=True)
            recalled: list[Any] = []
            warnings = [f"长期偏好记忆检索失败（{type(exc).__name__}），本次规划未使用历史偏好。"]
        else:
            recalled = [
                item.model_dump(mode="json") if hasattr(item, "model_dump") else item
                for item in result.items
            ]
            warnings = list(result.warnings)
        memory["recalled"] = recalled
        memory["warnings"] = _unique(warnings)
        event_type = "memory_recall_failed" if warnings and not recalled else "memory_recalled"
        self._emit(
            state,
            event_type,
            "Long-term preferences recalled" if recalled else "Long-term memory not used for this run",
            {"recalled": len(recalled), "warnings": warnings},
            "supervisor",
        )
        return {"user_memory": memory}

    async def _remember_memory(
        self, state: TravelState, request: TravelRequest
    ) -> tuple[dict[str, Any], list[str]]:
        """Persist preferences from a completed plan; return patch and user-facing warnings."""
        user_id = state.get("user_id")
        memory_service = self.deps.memory
        if not user_id or memory_service is None:
            return {}, []
        memory = self._memory_state(state)
        feedback = [item for item in state.get("user_feedback") or [] if isinstance(item, str) and item.strip()]
        try:
            result = await memory_service.remember(
                user_id=user_id,
                request=request,
                trip_id=state.get("trip_id") or state.get("session_id"),
                feedback=feedback,
                draft=state.get("draft"),
            )
        except Exception as exc:  # defensive: a memory bug must not change the plan outcome
            logger.warning("memory write raised", exc_info=True)
            stored_count = 0
            warnings = [f"长期偏好记忆写入失败（{type(exc).__name__}），本次偏好未保存。"]
        else:
            stored_count = int(result.stored_count)
            warnings = list(result.warnings)
        memory["stored_count"] = int(memory.get("stored_count") or 0) + stored_count
        memory["warnings"] = _unique([*(memory.get("warnings") or []), *warnings])
        if warnings:
            self._emit(
                state,
                "memory_write_failed",
                "Long-term memory update failed",
                {"stored": stored_count, "warnings": warnings},
                "supervisor",
            )
        elif stored_count:
            self._emit(
                state,
                "memory_updated",
                "Long-term preferences updated",
                {"stored": stored_count},
                "supervisor",
            )
        return {"user_memory": memory}, warnings

    # ------------------------------------------------------------------ requirements
    async def parse_requirements(self, state: TravelState) -> dict[str, Any]:
        self._emit(state, "requirements_started", "正在理解旅行需求", {}, "supervisor")
        session_id = state.get("session_id") or uuid4().hex
        structured = state.get("structured_request")
        request: TravelRequest | None = None
        if isinstance(structured, dict):
            try:
                request = TravelRequest.model_validate(structured)
            except ValidationError as exc:
                message = f"结构化的旅行需求无效：{exc.errors()[0].get('msg', 'invalid') if exc.errors() else 'invalid'}"
                self._emit(state, "workflow_failed", "Structured request validation failed", {"error": message})
                return {
                    "status": "running",
                    "error": message,
                    "clarification_question": None,
                    "missing_fields": [],
                }
        try:
            parsed = await self.deps.supervisor.parse_structured_or_text(
                request=request,
                text=state.get("user_request"),
                run_id=f"{session_id}:supervisor:parse:{uuid4().hex[:6]}",
            )
        except Exception as exc:  # keep workflow state machine alive with an explicit error
            logger.exception("requirement parsing failed")
            message = f"需求解析过程异常（{type(exc).__name__}）。"
            return {
                "status": "running",
                "error": message,
                "clarification_question": None,
                "missing_fields": [],
            }
        records = [record.model_dump(mode="json") for record in parsed.records]
        patch: dict[str, Any] = {
            "status": "running",
            "error": None,
            "travel_request": None,
            "draft": parsed.draft.model_dump(mode="json") if parsed.draft is not None else None,
            "missing_fields": list(parsed.check.missing_fields),
            "clarification_question": parsed.check.question,
            "requirement_warnings": list(parsed.check.warnings),
            "agent_records": records,
        }
        if not parsed.ok:
            patch["error"] = parsed.error or "需求解析失败。"
            self._emit(state, "workflow_failed", "Requirement parsing failed", {"error": patch["error"]}, "supervisor")
        elif parsed.check.request is not None:
            patch["travel_request"] = parsed.check.request.model_dump(mode="json")
            patch.update(await self._recall_memory(state, parsed.check.request))
            self._emit(
                state,
                "requirements_parsed",
                "Travel requirements validated",
                {"destinations": parsed.check.request.destinations, "duration_days": parsed.check.request.duration_days},
                "supervisor",
            )
        else:
            self._emit(
                state,
                "clarification_required",
                "Missing required travel information",
                {"missing_fields": patch["missing_fields"]},
                "supervisor",
            )
        return patch

    async def clarify(self, state: TravelState) -> dict[str, Any]:
        question = state.get("clarification_question") or "请补充缺少的旅行信息。"
        missing_fields = list(state.get("missing_fields") or [])
        pending = {
            "type": "clarification",
            "question": question,
            "missing_fields": missing_fields,
        }
        if not self.deps.hitl_enabled:
            # No checkpointer: cannot suspend/resume, so expose the question and finish.
            self._emit(
                state,
                "clarification_required",
                question,
                {"missing_fields": missing_fields, "pending_input": pending},
                "supervisor",
            )
            return {
                "status": "awaiting_clarification",
                "final_response": {
                    "status": "awaiting_clarification",
                    "question": question,
                    "missing_fields": missing_fields,
                    "pending_input": pending,
                },
            }

        # M4: suspend the graph with LangGraph's interrupt; resume re-enters this node
        # and returns the user's answer.
        self._emit(
            state,
            "clarification_waiting",
            question,
            {"missing_fields": missing_fields, "pending_input": pending},
            "supervisor",
        )
        answer = interrupt(pending)
        session_id = state.get("session_id") or "trip"
        draft = TravelRequestDraft.model_validate(state.get("draft") or {})
        try:
            parsed = await self.deps.supervisor.apply_clarification(
                draft=draft,
                answer=answer,
                original_text=state.get("user_request"),
                run_id=f"{session_id}:supervisor:clarify:{uuid4().hex[:6]}",
            )
        except Exception as exc:
            logger.exception("clarification handling failed")
            message = f"补充信息处理过程异常（{type(exc).__name__}）。"
            return {
                "status": "running",
                "error": message,
                "clarification_question": None,
                "missing_fields": [],
            }
        patch: dict[str, Any] = {
            "status": "running",
            "error": None,
            "agent_records": [record.model_dump(mode="json") for record in parsed.records],
            "draft": parsed.draft.model_dump(mode="json") if parsed.draft is not None else state.get("draft"),
            "missing_fields": list(parsed.check.missing_fields),
            "clarification_question": parsed.check.question,
            "requirement_warnings": list(parsed.check.warnings),
            "travel_request": None,
        }
        if not parsed.ok:
            patch["error"] = parsed.error or "补充信息解析失败。"
            self._emit(
                state,
                "workflow_failed",
                "Clarification could not be parsed",
                {"error": patch["error"]},
                "supervisor",
            )
            return patch
        if parsed.check.request is not None:
            patch["travel_request"] = parsed.check.request.model_dump(mode="json")
            patch.update(await self._recall_memory(state, parsed.check.request))
            self._emit(
                state,
                "requirements_parsed",
                "Travel requirements validated after clarification",
                {
                    "destinations": parsed.check.request.destinations,
                    "duration_days": parsed.check.request.duration_days,
                },
                "supervisor",
            )
        else:
            self._emit(
                state,
                "clarification_required",
                parsed.check.question or question,
                {"missing_fields": patch["missing_fields"]},
                "supervisor",
            )
        return patch

    # ------------------------------------------------------------------ research
    async def research_start(self, state: TravelState) -> dict[str, Any]:
        return {}

    async def _research_branch(self, state: TravelState, branch: str) -> dict[str, Any]:
        self._emit(
            state,
            "research_branch_started",
            f"开始执行 {branch} 调研",
            {"branch": branch},
            "research",
        )
        session_id = state.get("session_id") or "trip"
        request_data = state.get("travel_request")
        if not request_data:
            fallback = ResearchBranchResult(
                branch=branch,
                ok=False,
                warnings=[f"缺少已验证的旅行需求，跳过 {branch} 调研分支。"],
                error="missing_request",
            )
            return {"research_branches": [fallback.model_dump(mode="json")]}
        try:
            request = TravelRequest.model_validate(request_data)
            result = await self.deps.research.gather(
                branch=branch,
                request=request,
                run_id=f"{session_id}:research:{branch}:{uuid4().hex[:6]}",
            )
        except Exception as exc:
            logger.exception("research branch %s failed", branch)
            result = ResearchBranchResult(
                branch=branch,
                ok=False,
                warnings=[f"{branch} 调研分支异常（{type(exc).__name__}），已跳过该分支。"],
                error=type(exc).__name__,
            )
        self._emit(
            state,
            "research_branch_completed",
            f"Research branch '{branch}' completed",
            {
                "branch": branch,
                "ok": result.ok,
                "places": len(result.places),
                "weather": len(result.weather),
                "destination_info": len(result.destination_info),
                "warnings": len(result.warnings),
            },
            "research",
        )
        return {"research_branches": [result.model_dump(mode="json")]}

    async def research_attractions(self, state: TravelState) -> dict[str, Any]:
        return await self._research_branch(state, "attractions")

    async def research_restaurants(self, state: TravelState) -> dict[str, Any]:
        return await self._research_branch(state, "restaurants")

    async def research_context(self, state: TravelState) -> dict[str, Any]:
        return await self._research_branch(state, "context")

    async def merge_research(self, state: TravelState) -> dict[str, Any]:
        self._emit(state, "research_merge_started", "正在汇总并整理调研结果", {}, "research")
        branches = [
            ResearchBranchResult.model_validate(item) for item in state.get("research_branches") or []
        ]
        bundle = merge_research_branches(branches)
        records = [record.model_dump(mode="json") for branch in branches for record in branch.agent_records]
        tools = [tool.model_dump(mode="json") for branch in branches for tool in branch.tool_records]
        self._emit(
            state,
            "research_merged",
            "Research results merged",
            {
                "attractions": len(bundle.attractions),
                "restaurants": len(bundle.restaurants),
                "weather": len(bundle.weather),
                "destination_info": len(bundle.destination_info),
                "warnings": len(bundle.warnings),
                "branches": len(branches),
            },
            "research",
        )
        return {
            "research": bundle.model_dump(mode="json"),
            "agent_records": records,
            "tool_records": tools,
        }

    # ------------------------------------------------------------------ planning
    async def plan(self, state: TravelState) -> dict[str, Any]:
        self._emit(state, "plan_started", "正在生成旅行计划", {}, "planner")
        session_id = state.get("session_id") or "trip"
        try:
            request = TravelRequest.model_validate(state.get("travel_request") or {})
            research = ResearchBundle.model_validate(state.get("research") or {})
            feedback = [ReviewIssue.model_validate(item) for item in state.get("feedback") or []]
            previous = TravelPlan.model_validate(state["plan"]) if state.get("plan") else None
        except ValidationError as exc:
            message = f"规划输入无效（{type(exc).__name__}）。"
            return {"plan_error": message, "status": "running"}
        new_version = max(1, int(state.get("plan_version") or 0) + 1)
        recalled_preferences = self._memory_state(state)["recalled"]
        try:
            result = await self.deps.planner.plan(
                request=request,
                research=research,
                feedback=feedback,
                previous_plan=previous,
                recalled_preferences=recalled_preferences,
                plan_version=new_version,
                run_id=f"{session_id}:planner:{new_version}:{uuid4().hex[:6]}",
            )
        except Exception as exc:
            logger.exception("planner node failed")
            return {
                "plan_error": f"行程生成过程异常（{type(exc).__name__}）。",
                "status": "running",
            }
        records = [result.record.model_dump(mode="json")]
        if result.ok and result.plan is not None:
            self._emit(
                state,
                "plan_created",
                f"Plan version {new_version} created",
                {"plan_version": new_version, "replan_count": int(state.get("replan_count") or 0)},
                "planner",
            )
            return {
                "plan": result.plan.model_dump(mode="json"),
                "plan_version": new_version,
                "plan_error": None,
                "agent_records": records,
                "status": "running",
            }
        error = result.error or "行程生成失败。"
        self._emit(state, "plan_failed", "Planner failed to produce a valid plan", {"error": error}, "planner")
        # Keep the best available previous plan, but surface the failed attempt.
        return {
            "plan": state.get("plan"),
            "plan_error": error,
            "agent_records": records,
            "status": "running",
        }

    # ------------------------------------------------------------------ review
    async def deterministic_validate(self, state: TravelState) -> dict[str, Any]:
        self._emit(state, "validation_started", "正在执行预算、时间与行程规则校验", {}, "reviewer")
        plan = TravelPlan.model_validate(state["plan"])
        request = TravelRequest.model_validate(state["travel_request"])
        review = self.deps.reviewer.deterministic_review(plan, request)
        self._emit(
            state,
            "validation_completed",
            "Deterministic validation completed",
            {
                "passed": review.passed,
                "errors": len(review.errors),
                "warnings": len(review.warnings),
                "plan_version": plan.plan_version,
            },
        )
        return {"deterministic_review": review.model_dump(mode="json")}

    async def semantic_review(self, state: TravelState) -> dict[str, Any]:
        self._emit(state, "semantic_review_started", "Reviewer 正在进行语义审核", {}, "reviewer")
        session_id = state.get("session_id") or "trip"
        plan = TravelPlan.model_validate(state["plan"])
        request = TravelRequest.model_validate(state["travel_request"])
        deterministic = ReviewResult.model_validate(state.get("deterministic_review") or {})
        record_dump: list[dict[str, Any]] = []
        try:
            semantic = await self.deps.reviewer.review(
                request=request,
                plan=plan,
                deterministic_review=deterministic,
                run_id=f"{session_id}:reviewer:{plan.plan_version}:{uuid4().hex[:6]}",
            )
            semantic_review = semantic.review
            record_dump.append(semantic.record.model_dump(mode="json"))
        except Exception as exc:
            logger.exception("semantic reviewer node failed")
            semantic_review = ReviewResult(
                passed=False,
                issues=[
                    ReviewIssue(
                        severity=IssueSeverity.ERROR,
                        category=IssueCategory.OTHER,
                        description=f"语义审核过程异常（{type(exc).__name__}），无法完成语义审核。",
                        suggested_fix="检查模型配置或服务可用性后重试；语义审核完成前不能将计划标记为审核通过。",
                    )
                ],
                summary="Semantic review raised an exception; the plan cannot be marked as fully reviewed.",
                reviewer="semantic",
            )
        combined = combine_reviews([deterministic, semantic_review])
        self._emit(
            state,
            "semantic_review_completed",
            "Semantic review completed",
            {
                "passed": semantic_review.passed,
                "issues": len(semantic_review.issues),
                "combined_passed": combined.passed,
            },
            "reviewer",
        )
        return {
            "semantic_review": semantic_review.model_dump(mode="json"),
            "combined_review": combined.model_dump(mode="json"),
            "agent_records": record_dump,
        }

    async def revision_feedback(self, state: TravelState) -> dict[str, Any]:
        self._emit(state, "revision_feedback_started", "正在整理审核意见并准备重规划", {}, "supervisor")
        combined = ReviewResult.model_validate(state.get("combined_review") or {})
        ordered = sorted(
            combined.issues,
            key=lambda issue: 0
            if issue.severity is IssueSeverity.ERROR
            else 1
            if issue.severity is IssueSeverity.WARNING
            else 2,
        )
        feedback = [
            issue.model_dump(mode="json") for issue in ordered if issue.severity is not IssueSeverity.INFO
        ][:12]
        attempts = int(state.get("replan_count") or 0) + 1
        self._emit(
            state,
            "replanning",
            f"Replanning attempt {attempts}",
            {"attempt": attempts, "issues": len(feedback)},
            "supervisor",
        )
        return {
            "feedback": feedback,
            "replan_count": attempts,
            "plan_error": None,
            "status": "running",
        }

    # ------------------------------------------------------------------ human confirmation
    async def confirm_plan(self, state: TravelState) -> dict[str, Any]:
        plan = TravelPlan.model_validate(state["plan"])
        combined = ReviewResult.model_validate(state.get("combined_review") or {})
        projected_status = "passed_with_warnings" if combined.warnings else "passed"
        pending = {
            "type": "confirmation",
            "question": "是否确认接受该行程计划？如需修改，请说明反馈。",
            "plan_version": plan.plan_version,
            "summary": summarize_plan(plan),
            "review_status": projected_status,
        }
        if not self.deps.hitl_enabled:
            # Confirmation requires a checkpointer; without HITL the plan proceeds.
            return {"confirm_decision": "approved"}
        self._emit(
            state,
            "confirmation_requested",
            "Waiting for user confirmation",
            {"plan_version": plan.plan_version, "pending_input": pending},
            "supervisor",
        )
        answer = interrupt(pending)
        approved, feedback = _parse_confirmation_answer(answer)
        if approved:
            self._emit(
                state,
                "confirmation_approved",
                "User approved the plan",
                {"plan_version": plan.plan_version},
                "supervisor",
            )
            return {
                "confirm_decision": "approved",
                "user_feedback": [feedback] if feedback else [],
            }
        description = f"用户未确认当前计划：{feedback}" if feedback else "用户未确认当前计划。"
        issue = ReviewIssue(
            severity=IssueSeverity.ERROR,
            category=IssueCategory.PREFERENCE,
            description=description[:500],
            suggested_fix="根据用户反馈修订行程；如无具体反馈，请确认用户期望的节奏或活动调整。",
        )
        review = ReviewResult(
            passed=False,
            issues=[*combined.issues, issue],
            summary=combined.summary,
            reviewer=combined.reviewer,
            model=combined.model,
            checked_at=combined.checked_at,
        )
        self._emit(
            state,
            "confirmation_rejected",
            "User rejected the plan",
            {"plan_version": plan.plan_version, "feedback": feedback},
            "supervisor",
        )
        return {
            "confirm_decision": "rejected",
            "combined_review": review.model_dump(mode="json"),
            "user_feedback": [feedback] if feedback else [],
        }

    # ------------------------------------------------------------------ finalize
    def _completed_patch(
        self, state: TravelState, plan: TravelPlan, review: ReviewResult, *, error: str | None = None
    ) -> dict[str, Any]:
        return {
            "plan": plan.model_dump(mode="json"),
            "combined_review": review.model_dump(mode="json"),
            "status": "completed",
            "error": error,
            "final_response": {
                "status": "completed",
                "summary": summarize_plan(plan),
                "plan_version": plan.plan_version,
                "replan_attempts": int(state.get("replan_count") or 0),
                "review_status": plan.review_status.value,
                "warnings": list(plan.warnings),
                "unresolved_errors": len(review.errors),
            },
        }

    async def finalize(self, state: TravelState) -> dict[str, Any]:
        plan = TravelPlan.model_validate(state["plan"])
        request = TravelRequest.model_validate(state["travel_request"])
        review = ReviewResult.model_validate(state.get("combined_review") or {})
        self._apply_requirement_warnings(plan, state)
        final_plan = finalize_plan(plan, review)
        memory_patch, memory_warnings = await self._remember_memory(state, request)
        for warning in memory_warnings:
            if warning not in final_plan.warnings:
                final_plan.warnings.append(warning)
        patch = self._completed_patch(state, final_plan, review)
        patch.update(memory_patch)
        self._emit(
            state,
            "plan_finalized",
            "Plan finalized",
            {
                "plan_version": final_plan.plan_version,
                "review_status": final_plan.review_status.value,
                "replan_attempts": int(state.get("replan_count") or 0),
            },
            "supervisor",
        )
        self._emit(state, "workflow_completed", "Workflow completed", {"status": "completed"}, "supervisor")
        return patch

    async def finalize_with_warnings(self, state: TravelState) -> dict[str, Any]:
        error = state.get("plan_error") or state.get("error")
        plan_data = state.get("plan")
        plan = TravelPlan.model_validate(plan_data) if plan_data else None
        review_data = state.get("combined_review")
        if review_data:
            review = ReviewResult.model_validate(review_data)
        else:
            review = ReviewResult(
                passed=False,
                issues=[
                    ReviewIssue(
                        severity=IssueSeverity.ERROR,
                        category=IssueCategory.OTHER,
                        description="审核结果缺失，无法确认行程计划通过。",
                        suggested_fix="恢复审核状态并重新运行 Reviewer；不能跳过必需的审核环节。",
                    )
                ],
                summary="Workflow finished without a review result; approval is blocked.",
                reviewer="workflow",
            )
        if error:
            description = f"未能在重规划上限内完成计划：{error}" if state.get("plan") else error
            if not any(issue.description == description for issue in review.issues):
                review = ReviewResult(
                    passed=False,
                    issues=[
                        *review.issues,
                        ReviewIssue(
                            severity=IssueSeverity.ERROR,
                            category=IssueCategory.OTHER,
                            description=description[:500],
                            suggested_fix="检查模型/工具错误后重试，或补充需求信息后重新规划。",
                        ),
                    ],
                    summary=review.summary or "Planning did not finish cleanly.",
                    reviewer=review.reviewer,
                    model=review.model,
                    checked_at=review.checked_at,
                )
        if plan is None:
            message = error or "没有可用的行程计划。"
            self._emit(state, "workflow_failed", message, {"error": message}, "supervisor")
            return {
                "status": "failed",
                "error": message,
                "combined_review": review.model_dump(mode="json"),
                "final_response": {
                    "status": "failed",
                    "error": message,
                    "replan_attempts": int(state.get("replan_count") or 0),
                    "issues": [issue.model_dump(mode="json") for issue in review.issues],
                },
            }
        self._apply_requirement_warnings(plan, state)
        attempts = int(state.get("replan_count") or 0)
        final_plan = finalize_plan(
            plan, review, unresolved_after_attempts=attempts if review.errors else None
        )
        memory_patch: dict[str, Any] = {}
        memory_warnings: list[str] = []
        request_data = state.get("travel_request")
        if request_data:
            memory_patch, memory_warnings = await self._remember_memory(
                state, TravelRequest.model_validate(request_data)
            )
            for warning in memory_warnings:
                if warning not in final_plan.warnings:
                    final_plan.warnings.append(warning)
        patch = self._completed_patch(state, final_plan, review, error=error)
        patch.update(memory_patch)
        self._emit(
            state,
            "plan_finalized",
            "Plan finalized with unresolved issues" if review.errors else "Plan finalized",
            {
                "plan_version": final_plan.plan_version,
                "review_status": final_plan.review_status.value,
                "unresolved_errors": len(review.errors),
                "replan_attempts": attempts,
            },
            "supervisor",
        )
        self._emit(
            state,
            "workflow_completed",
            "Workflow completed with warnings" if review.errors else "Workflow completed",
            {"status": "completed", "unresolved_errors": len(review.errors)},
            "supervisor",
        )
        return patch


__all__ = ["WorkflowNodes"]
