"""Local CLI for TripMate.

Examples:
    uv run python -m app.cli demo
    uv run python -m app.cli plan "2026-05-01 到 2026-05-05 去大阪、京都旅行，2人，人均预算8000元，喜欢动漫、美食、自然、历史，行程轻松一点"
    uv run python -m app.cli plan --interactive "计划去大阪旅行5天，2人，人均预算8000元，喜欢美食"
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
from app.models.itinerary import TravelPlan
from app.models.travel import BudgetBasis, TravelPace, TravelRequest
from app.orchestration.graph import build_travel_graph
from app.orchestration.state import make_initial_state


def demo_request() -> TravelRequest:
    return TravelRequest(
        destinations=["Osaka", "Kyoto"],
        start_date=date(2026, 5, 1),
        end_date=date(2026, 5, 5),
        travelers=2,
        total_budget=Decimal("8000"),
        currency="CNY",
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
        "error": state.get("error"),
        "trace": {
            "agents": state.get("agent_records", []),
            "tools": state.get("tool_records", []),
        },
    }


def _print_state(state: dict[str, Any], *, as_json: bool) -> int:
    if as_json:
        print(json.dumps(_state_json(state), ensure_ascii=False, indent=2, default=str))
        return 0
    status = state.get("status")
    if status == "awaiting_clarification":
        final = state.get("final_response") or {}
        print(f"需要补充信息：{final.get('question') or state.get('clarification_question')}")
        if final.get("missing_fields"):
            print("缺少字段：" + ", ".join(final["missing_fields"]))
        return 0
    if status == "failed":
        print(f"规划失败：{state.get('error') or (state.get('final_response') or {}).get('error')}")
        return 1
    if state.get("plan"):
        plan = TravelPlan.model_validate(state["plan"])
        print(format_plan(plan))
        print()
        print(format_trace(state.get("agent_records", []), state.get("tool_records", [])))
        return 0
    print("未生成行程计划。")
    return 1


async def _run_graph_plan(query: str, *, interactive: bool, as_json: bool, settings: Settings) -> int:
    core = build_core(settings)
    suite = build_agent_suite(core)
    deps = build_workflow_dependencies(core, suite)
    graph = build_travel_graph(deps)
    text = query
    state: dict[str, Any] = {}
    while True:
        initial = make_initial_state(session_id=uuid4().hex, user_request=text)
        state = await graph.ainvoke(initial, {"recursion_limit": 100})
        if state.get("status") == "awaiting_clarification" and interactive:
            final = state.get("final_response") or {}
            print(final.get("question") or state.get("clarification_question") or "请补充信息。")
            answer = input("> ").strip()
            if not answer:
                break
            text = f"{text}\n补充信息：{answer}"
            continue
        break
    return _print_state(state, as_json=as_json)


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


async def _run_demo(*, as_json: bool, settings: Settings) -> int:
    core = build_core(settings)
    suite = build_agent_suite(core)
    deps = build_workflow_dependencies(core, suite)
    graph = build_travel_graph(deps)
    initial = make_initial_state(session_id=uuid4().hex, structured_request=demo_request())
    state = await graph.ainvoke(initial, {"recursion_limit": 100})
    return _print_state(state, as_json=as_json)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="TripMate local CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    plan_parser = sub.add_parser("plan", help="Plan a trip from a natural-language request (LangGraph workflow)")
    plan_parser.add_argument("query", help="Natural-language travel request")
    plan_parser.add_argument("--interactive", action="store_true", help="Ask follow-up questions on stdin")
    plan_parser.add_argument("--json", action="store_true", help="Print JSON instead of text")
    plan_parser.add_argument(
        "--single",
        action="store_true",
        help="Use the M1 single-agent pipeline instead of the LangGraph workflow",
    )
    demo_parser = sub.add_parser("demo", help="Run the built-in structured demo request (LangGraph workflow)")
    demo_parser.add_argument("--json", action="store_true", help="Print JSON instead of text")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    if args.command == "plan":
        if args.single:
            return asyncio.run(_run_single_plan(args.query, interactive=args.interactive, as_json=args.json, settings=settings))
        return asyncio.run(_run_graph_plan(args.query, interactive=args.interactive, as_json=args.json, settings=settings))
    if args.command == "demo":
        return asyncio.run(_run_demo(as_json=args.json, settings=settings))
    return 2


if __name__ == "__main__":
    sys.exit(main())
