"""Supervisor Agent: requirement parsing, completeness, clarification handling."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.agents.base import make_run_id
from app.harness.agent_executor import AgentExecutor
from app.harness.context_manager import ContextManager
from app.llm.prompts import PARSE_SYSTEM_PROMPT
from app.llm.protocol import TASK_PARSE
from app.models.execution import AgentExecutionRecord
from app.models.travel import TravelRequest, TravelRequestDraft
from app.services.requirements import (
    RequirementCheck,
    check_draft,
    draft_from_dict,
    merge_drafts,
)


class RequirementParseResult(BaseModel):
    """Result of parsing/validating requirements (deterministic check owns completeness)."""

    ok: bool = True
    check: RequirementCheck
    draft: TravelRequestDraft | None = None
    records: list[AgentExecutionRecord] = Field(default_factory=list)
    error: str | None = None


class SupervisorAgent:
    name = "supervisor"

    def __init__(self, executor: AgentExecutor, *, max_context_chars: int = 24000) -> None:
        self.executor = executor
        self.max_context_chars = max_context_chars

    def validate_structured(self, request: TravelRequest) -> RequirementParseResult:
        """Structured input is already validated by Pydantic; no LLM parsing needed."""
        return RequirementParseResult(
            ok=True,
            check=RequirementCheck(request=request),
            draft=TravelRequestDraft.model_validate(request.model_dump()),
        )

    async def _parse_draft(
        self, text: str, run_id: str
    ) -> tuple[TravelRequestDraft | None, AgentExecutionRecord | None, str | None]:
        context = ContextManager(max_chars=self.max_context_chars).set_task({"user_request": text})
        result = await self.executor.run_structured(
            agent_name=self.name,
            task_channel=TASK_PARSE,
            system_prompt=PARSE_SYSTEM_PROMPT,
            input_text=context.to_prompt_text(),
            schema=TravelRequestDraft,
            run_id=run_id,
            max_steps=3,
        )
        if not result.ok or not isinstance(result.output, TravelRequestDraft):
            detail = result.error_message or result.status.value
            return None, result.record, f"需求解析未成功（{result.status.value}）：{detail}"
        return result.output, result.record, None

    async def parse(self, text: str, *, run_id: str | None = None) -> RequirementParseResult:
        """Parse natural-language requirements and check completeness deterministically."""
        run_id = run_id or make_run_id("parse", self.name)
        draft, record, error = await self._parse_draft(text, run_id)
        records = [record] if record is not None else []
        if error is not None or draft is None:
            return RequirementParseResult(
                ok=False,
                check=RequirementCheck(request=None, errors=[error or "需求解析失败。"], question=None),
                records=records,
                error=error or "需求解析失败。",
            )
        check = check_draft(draft)
        return RequirementParseResult(ok=True, check=check, draft=draft, records=records)

    async def apply_clarification(
        self,
        *,
        draft: TravelRequestDraft,
        answer: str | dict[str, Any],
        original_text: str | None,
        run_id: str | None = None,
    ) -> RequirementParseResult:
        """Merge a user's clarification answer into the existing draft, never discarding known fields."""
        run_id = run_id or make_run_id("clarify", self.name)
        records: list[AgentExecutionRecord] = []
        if isinstance(answer, dict):
            try:
                merged = draft_from_dict(answer, draft)
            except (ValidationError, ValueError) as exc:
                base_check = check_draft(draft)
                detail = str(exc)[:300]
                return RequirementParseResult(
                    ok=True,
                    check=RequirementCheck(
                        request=None,
                        missing_fields=base_check.missing_fields,
                        errors=[f"补充信息无法解析：{detail}"],
                        question=(
                            f"补充信息无法解析：{detail}。请使用规范字段名重新提供："
                            f"{'、'.join(base_check.missing_fields) or '缺少的信息'}。"
                        ),
                    ),
                    draft=draft,
                    records=records,
                )
        elif isinstance(answer, str) and answer.strip():
            combined = f"{original_text or ''}\n补充信息：{answer.strip()}"
            parsed, record, error = await self._parse_draft(combined, run_id)
            if record is not None:
                records.append(record)
            if error is not None or parsed is None:
                return RequirementParseResult(
                    ok=False,
                    check=RequirementCheck(request=None, errors=[error or "补充信息解析失败。"], question=None),
                    draft=draft,
                    records=records,
                    error=error or "补充信息解析失败。",
                )
            merged = merge_drafts(draft, parsed)
        else:
            base_check = check_draft(draft)
            return RequirementParseResult(
                ok=True,
                check=RequirementCheck(
                    request=None,
                    missing_fields=base_check.missing_fields,
                    errors=["补充信息为空。"],
                    question="请提供缺少的信息后再继续。",
                ),
                draft=draft,
                records=records,
            )
        check = check_draft(merged)
        return RequirementParseResult(ok=True, check=check, draft=merged, records=records)

    async def parse_structured_or_text(
        self,
        *,
        request: TravelRequest | None,
        text: str | None,
        run_id: str | None = None,
    ) -> RequirementParseResult:
        if request is not None:
            return self.validate_structured(request)
        if not text or not text.strip():
            return RequirementParseResult(
                ok=False,
                check=RequirementCheck(request=None, errors=["没有提供旅行需求。"], question=None),
                error="没有提供旅行需求。",
            )
        return await self.parse(text, run_id=run_id)
