"""Local CLI for TripMate.

Examples:
    uv run python -m app.cli demo
    uv run python -m app.cli plan "2026-12-28 到 2027-01-01 去大阪、京都旅行，2人，人均预算80000日元，喜欢动漫、美食、自然、历史，行程轻松一点"
    uv run python -m app.cli plan --interactive "计划去大阪旅行5天，2人，人均预算80000日元，喜欢美食"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

from app.bootstrap import build_agent_suite, build_core, build_workflow_dependencies
from app.core.config import Settings, get_settings
from app.mcp.runtime import AmapMCPRuntime
from app.memory.bootstrap import create_memory_service
from app.memory.models import validate_user_id
from app.models.itinerary import TravelPlan
from app.models.travel import BudgetBasis, TravelPace, TravelRequest
from app.orchestration.graph import build_travel_graph
from app.orchestration.runner import WorkflowRunner, WorkflowRunResult
from app.storage.checkpoint import create_checkpointer


def demo_request() -> TravelRequest:
    return TravelRequest(
        destinations=["Osaka", "Kyoto"],
        start_date=date(2026, 12, 28),
        end_date=date(2027, 1, 1),
        travelers=2,
        total_budget=Decimal("80000"),
        currency="JPY",
        budget_basis=BudgetBasis.PER_PERSON,
        interests=["动漫", "美食", "自然", "历史"],
        travel_pace=TravelPace.RELAXED,
        requirements=["尽量不折返", "包含本地美食"],
    )


def format_plan(plan: TravelPlan) -> str:
    lines: list[str] = []
    lines.append(f"行程概要：{plan.summary or ''}")
    lines.append(f"预算口径：{plan.budget_basis.value}；预算上限（全组）：{plan.budget_cap} {plan.currency}")
    lines.append("")
    for day in plan.daily_itineraries:
        lines.append(f"== {day.date.isoformat()} · {day.city} ==")
        if day.notes:
            lines.append(f"  备注：{day.notes}")
        for item in day.items:
            transport = ""
            if item.travel_duration_from_previous_minutes is not None:
                transport = (
                    f"（交通：{item.transport_from_previous or '—'}，"
                    f"约 {item.travel_duration_from_previous_minutes} 分钟）"
                )
            lines.append(
                f"  {item.start_time.strftime('%H:%M')}-{item.end_time.strftime('%H:%M')} "
                f"{item.place.name}｜{item.activity_description}{transport}｜"
                f"预计 {item.estimated_cost + item.transport_cost} {item.currency}｜"
                f"来源：{item.place.data_origin.value}"
            )
            for warning in item.warnings:
                lines.append(f"    提示：{warning}")
        lines.append(f"  当日预计费用：{day.daily_cost_estimate} {plan.currency}")
        lines.append("")
    lines.append("费用明细：")
    for key, value in plan.cost_breakdown.as_dict().items():
        lines.append(f"  {key}: {value} {plan.currency}")
    lines.append(f"  总计: {plan.total_estimated_cost} {plan.currency}；剩余预算: {plan.remaining_budget} {plan.currency}")
    lines.append(f"审核状态：{plan.review_status.value}")
    if plan.issues:
        lines.append("审核问题：")
        for issue in plan.issues:
            lines.append(f"  [{issue.severity.value}/{issue.category.value}] {issue.description}")
            if issue.suggested_fix:
                lines.append(f"    建议：{issue.suggested_fix}")
    if plan.warnings:
        lines.append("提示：")
        for warning in plan.warnings:
            lines.append(f"  - {warning}")
    if plan.provenance:
        lines.append("数据来源：")
        for ref in plan.provenance:
            lines.append(
                f"  - {ref.kind}: {ref.label or ref.ref_id} | {ref.source_name} | {ref.data_origin.value}"
            )
    return "\n".join(lines)


def _record_value(record: Any, key: str, default: Any = None) -> Any:
    if hasattr(record, key):
        return getattr(record, key)
    if isinstance(record, dict):
        return record.get(key, default)
    return default


def format_trace(agent_records: list[Any], tool_records: list[Any]) -> str:
    lines = ["执行轨迹："]
    for record in agent_records:
        status = _record_value(record, "status")
        status_text = status.value if hasattr(status, "value") else str(status)
        lines.append(
            f"  agent={_record_value(record, 'agent_name')} status={status_text} "
            f"steps={_record_value(record, 'steps')} tool_calls={_record_value(record, 'tool_calls')} "
            f"duration_ms={_record_value(record, 'duration_ms')}"
        )
    for tool in tool_records:
        status = _record_value(tool, "status")
        status_text = status.value if hasattr(status, "value") else str(status)
        lines.append(
            f"  tool={_record_value(tool, 'tool_name')} status={status_text} "
            f"attempts={_record_value(tool, 'attempts')} duration_ms={_record_value(tool, 'duration_ms')}"
        )
    return "\n".join(lines)


def _state_json(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "session_id": state.get("session_id"),
        "status": state.get("status"),
        "travel_request": state.get("travel_request"),
        "plan": state.get("plan"),
        "review": state.get("combined_review"),
        "final_response": state.get("final_response"),
        "user_memory": state.get("user_memory"),
        "error": state.get("error"),
        "trace": {
            "agents": state.get("agent_records", []),
            "tools": state.get("tool_records", []),
        },
    }


def format_memory(state: dict[str, Any]) -> str:
    memory = state.get("user_memory") or {}
    if not isinstance(memory, dict):
        return ""
    recalled = memory.get("recalled") or []
    stored = int(memory.get("stored_count") or 0)
    warnings = memory.get("warnings") or []
    if not recalled and not stored and not warnings:
        return ""
    lines = ["长期偏好记忆："]
    for item in recalled:
        lines.append(f"- [召回/{item.get('memory_type')}] {item.get('content')}")
    if stored:
        lines.append(f"- 本次写入 {stored} 条偏好")
    for warning in warnings:
        lines.append(f"- 提示：{warning}")
    return "\n".join(lines)


def _print_run_result(result: WorkflowRunResult, *, as_json: bool) -> int:
    if as_json:
        print(
            json.dumps(
                {
                    "session_id": result.session_id,
                    "status": result.status,
                    "pending": result.pending.model_dump(mode="json") if result.pending else None,
                    "state": _state_json(result.state),
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )
        return 0 if result.status != "failed" else 1
    pending = result.pending
    if pending is not None:
        print(f"需要用户输入：{pending.question}")
        if pending.missing_fields:
            print("缺少字段：" + ", ".join(pending.missing_fields))
        if pending.summary:
            print(f"计划摘要：{pending.summary}")
        if pending.type == "confirmation":
            print("使用 --interactive 确认/修改，或通过恢复接口提交 {\"approved\": true/false}")
        return 0
    if result.state.get("status") == "failed":
        print(f"规划失败：{result.state.get('error') or (result.state.get('final_response') or {}).get('error')}")
        return 1
    if result.state.get("plan"):
        plan = TravelPlan.model_validate(result.state["plan"])
        print(format_plan(plan))
        memory_text = format_memory(result.state)
        if memory_text:
            print()
            print(memory_text)
        print()
        print(format_trace(result.state.get("agent_records", []), result.state.get("tool_records", [])))
        return 0
    print("未生成行程计划。")
    return 1


async def _drive_pending(
    runner: WorkflowRunner,
    result: WorkflowRunResult,
    *,
    session_id: str,
    interactive: bool,
) -> WorkflowRunResult:
    """Interactively answer clarification/confirmation interrupts via resume."""
    while interactive and result.pending is not None:
        pending = result.pending
        if pending.type == "clarification":
            print(pending.question)
            answer = input("> ").strip()
            if not answer:
                break
            result = await runner.resume(session_id=session_id, answer=answer)
        elif pending.type == "confirmation":
            print(pending.question)
            if pending.summary:
                print(pending.summary)
            decision = input("确认接受该计划？[y/N]: ").strip().lower()
            if decision in {"y", "yes", "ok", "确认", "同意", "好的", "好"}:
                result = await runner.resume(session_id=session_id, answer={"approved": True})
            else:
                feedback = input("请说明希望如何修改（可留空）: ").strip()
                result = await runner.resume(
                    session_id=session_id,
                    answer={"approved": False, "feedback": feedback or None},
                )
        else:
            break
    return result


async def _run_graph(
    settings: Settings,
    *,
    interactive: bool,
    as_json: bool,
    confirm: bool,
    user_request: str | None = None,
    structured_request: TravelRequest | None = None,
    user_id: str | None = None,
) -> int:
    core = build_core(settings)
    runtime = AmapMCPRuntime(settings)
    memory_service = None
    handle = await create_checkpointer(settings)
    try:
        mcp_status = await runtime.start(core.registry)
        if mcp_status.warning:
            print(f"[MCP] {mcp_status.warning}", file=sys.stderr)
        memory_service = create_memory_service(settings)
        suite = build_agent_suite(core)
        deps = build_workflow_dependencies(core, suite, memory=memory_service)
        graph = build_travel_graph(deps, checkpointer=handle.saver)
        runner = WorkflowRunner(
            graph,
            default_require_confirmation=settings.require_confirmation or confirm,
        )
        session_id = uuid4().hex
        result = await runner.start(
            session_id=session_id,
            user_id=user_id,
            user_request=user_request,
            structured_request=structured_request,
        )
        result = await _drive_pending(runner, result, session_id=session_id, interactive=interactive)
        return _print_run_result(result, as_json=as_json)
    finally:
        if memory_service is not None:
            await memory_service.aclose()
        await runtime.aclose()
        await handle.aclose()


async def _run_graph_plan(
    query: str,
    *,
    interactive: bool,
    as_json: bool,
    settings: Settings,
    confirm: bool,
    user_id: str | None = None,
) -> int:
    return await _run_graph(
        settings,
        interactive=interactive,
        as_json=as_json,
        confirm=confirm,
        user_request=query,
        user_id=user_id,
    )


async def _run_single_plan(query: str, *, interactive: bool, as_json: bool, settings: Settings) -> int:
    """M1 single-agent pipeline (no LangGraph), retained for comparison/debugging."""
    core = build_core(settings)
    suite = build_agent_suite(core)
    text = query
    result = await suite.travel_agent.plan_request(text=text)
    while result.needs_clarification and interactive and result.clarification is not None:
        print(result.clarification.question or "请补充缺少的信息。")
        answer = input("> ").strip()
        if not answer:
            break
        text = f"{text}\n补充信息：{answer}"
        result = await suite.travel_agent.plan_request(text=text)
    if as_json:
        print(json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2, default=str))
        return 0 if result.ok else 1
    if result.needs_clarification and result.clarification is not None:
        print(f"需要补充信息：{result.clarification.question}")
        if result.clarification.missing_fields:
            print("缺少字段：" + ", ".join(result.clarification.missing_fields))
    elif not result.ok:
        print(f"规划失败：{result.error}")
    elif result.plan is not None:
        print(format_plan(result.plan))
        print()
        print(format_trace(result.agent_records, result.tool_records))
    return 0 if result.ok else 1


async def _run_demo(
    *, as_json: bool, settings: Settings, interactive: bool, confirm: bool, user_id: str | None = None
) -> int:
    return await _run_graph(
        settings,
        interactive=interactive,
        as_json=as_json,
        confirm=confirm,
        structured_request=demo_request(),
        user_id=user_id,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="TripMate local CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    plan_parser = sub.add_parser("plan", help="Plan a trip from a natural-language request (LangGraph workflow)")
    plan_parser.add_argument("query", help="Natural-language travel request")
    plan_parser.add_argument("--interactive", action="store_true", help="Ask follow-up questions on stdin")
    plan_parser.add_argument("--json", action="store_true", help="Print JSON instead of text")
    plan_parser.add_argument("--confirm", action="store_true", help="Require confirmation before finalizing")
    plan_parser.add_argument(
        "--user-id",
        help="Stable user identifier for cross-session long-term preference memory",
    )
    plan_parser.add_argument(
        "--single",
        action="store_true",
        help="Use the M1 single-agent pipeline instead of the LangGraph workflow",
    )
    demo_parser = sub.add_parser("demo", help="Run the built-in structured demo request (LangGraph workflow)")
    demo_parser.add_argument("--json", action="store_true", help="Print JSON instead of text")
    demo_parser.add_argument("--interactive", action="store_true", help="Answer confirmation prompts on stdin")
    demo_parser.add_argument("--confirm", action="store_true", help="Require confirmation before finalizing")
    demo_parser.add_argument(
        "--user-id",
        help="Stable user identifier for cross-session long-term preference memory",
    )
    return parser


def _configure_stdio() -> None:
    """Use UTF-8 for redirected output and tolerate characters the console cannot encode."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            continue


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        user_id = validate_user_id(getattr(args, "user_id", None))
    except ValueError as exc:
        parser.error(str(exc))
    settings = get_settings()
    if args.command == "plan":
        if args.single:
            if user_id:
                parser.error("--user-id is only supported by the LangGraph workflow (remove --single).")
            return asyncio.run(_run_single_plan(args.query, interactive=args.interactive, as_json=args.json, settings=settings))
        return asyncio.run(
            _run_graph_plan(
                args.query,
                interactive=args.interactive,
                as_json=args.json,
                settings=settings,
                confirm=args.confirm,
                user_id=user_id,
            )
        )
    if args.command == "demo":
        return asyncio.run(
            _run_demo(
                as_json=args.json,
                settings=settings,
                interactive=args.interactive,
                confirm=args.confirm,
                user_id=user_id,
            )
        )
    return 2


if __name__ == "__main__":
    sys.exit(main())
