"""TripMate Streamlit demo UI.

Run with:
    uv run streamlit run frontend/app.py
Requires the API (`uv run uvicorn app.main:app`) to be reachable (default http://127.0.0.1:8000).
"""

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

import streamlit as st

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from frontend.api_client import (
    DEFAULT_API_BASE,
    TripMateAPIError,
    create_trip,
    fetch_events,
    fetch_versions,
    get_trip,
    patch_trip,
    resume_trip,
    split_list,
    stream_trip_events,
)

_STATUS_LABELS = {
    "running": "运行中",
    "awaiting_clarification": "等待补充信息",
    "awaiting_confirmation": "等待确认",
    "completed": "已完成",
    "failed": "失败",
    "passed": "通过",
    "passed_with_warnings": "通过（有提示）",
    "unresolved_issues": "仍有未解决问题",
    "pending": "待审核",
}
_PACE_LABELS = {"relaxed": "轻松", "moderate": "适中", "intensive": "紧凑"}
_BASIS_LABELS = {"per_person": "人均预算", "total": "总预算（全组）"}
_ORIGIN_LABELS = {
    "provider": "服务商数据",
    "mock": "Mock 演示数据（非实时）",
    "model_estimate": "模型估算",
    "unknown": "未知",
}


def _label(mapping: dict[str, str], value: object) -> str:
    text = str(value)
    return mapping.get(text, text)


def _safe_get_trip(base_url: str, trip_id: str) -> dict | None:
    try:
        return get_trip(base_url, trip_id)
    except TripMateAPIError as exc:
        st.error(str(exc))
        return None
    except Exception as exc:  # network errors
        st.error(f"无法连接 API：{type(exc).__name__}")
        return None


def _submit_new_trip(base_url: str, payload: dict) -> None:
    try:
        st.session_state["trip"] = create_trip(base_url, payload, background=True)
    except TripMateAPIError as exc:
        st.error(str(exc))
    except Exception as exc:
        st.error(f"无法连接 API（{type(exc).__name__}）：请确认 API 已启动，地址为 {base_url}")
    else:
        st.rerun()


def _resume(base_url: str, trip_id: str, answer: object) -> None:
    try:
        st.session_state["trip"] = resume_trip(base_url, trip_id, answer)
    except TripMateAPIError as exc:
        st.error(str(exc))
    except Exception as exc:
        st.error(f"无法连接 API（{type(exc).__name__}）")
    else:
        st.rerun()


def _patch_and_replan(base_url: str, trip_id: str, payload: dict) -> None:
    try:
        st.session_state["trip"] = patch_trip(base_url, trip_id, payload)
    except TripMateAPIError as exc:
        st.error(str(exc))
    except Exception as exc:
        st.error(f"无法连接 API（{type(exc).__name__}）")
    else:
        st.rerun()


def _refresh(base_url: str, trip_id: str) -> None:
    latest = _safe_get_trip(base_url, trip_id)
    if latest is not None:
        st.session_state["trip"] = latest
        st.rerun()


def render_request_form(base_url: str) -> None:
    with st.form("plan_form"):
        st.markdown("#### 1. 输入旅行需求")
        col1, col2 = st.columns(2)
        with col1:
            destinations = st.text_input("目的地（逗号分隔）", "Osaka, Kyoto")
            start_date = st.date_input("开始日期", date(2026, 5, 1))
            travelers = st.number_input("出行人数", min_value=1, max_value=30, value=2, step=1)
        with col2:
            end_date = st.date_input("结束日期", date(2026, 5, 5))
            total_budget = st.number_input("预算金额", min_value=1.0, value=8000.0, step=100.0)
            budget_basis = st.selectbox(
                "预算口径",
                options=["per_person", "total"],
                format_func=lambda value: _BASIS_LABELS.get(value, value),
            )
        col3, col4, col5 = st.columns([1, 1, 1])
        with col3:
            currency = st.text_input("币种", "CNY")
        with col4:
            pace = st.selectbox(
                "出行节奏",
                options=["relaxed", "moderate", "intensive"],
                format_func=lambda value: _PACE_LABELS.get(value, value),
            )
        with col5:
            require_confirmation = st.checkbox("生成后需要我确认", value=False)
        interests = st.text_input("兴趣（逗号分隔）", "动漫, 美食, 自然, 历史")
        requirements = st.text_area("额外要求（每行一条）", "尽量不折返\n包含本地美食")
        with st.expander("更多选项"):
            origin = st.text_input("出发地（可选）", "")
            transport = st.text_input("交通偏好（逗号分隔，可选）", "")
            accommodation = st.text_input("住宿偏好（逗号分隔，可选）", "")
            user_id = st.text_input(
                "用户 ID（可选，用于跨会话偏好记忆）",
                "",
                help="相同的用户 ID 会在不同会话/行程之间召回长期偏好；不会保存日期等一次性信息。",
            )
        submitted = st.form_submit_button("生成行程", type="primary")
    if submitted:
        request_payload = {
            "origin": origin.strip() or None,
            "destinations": split_list(destinations),
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "travelers": int(travelers),
            "total_budget": str(total_budget),
            "currency": currency.strip().upper() or "CNY",
            "budget_basis": budget_basis,
            "interests": split_list(interests),
            "travel_pace": pace,
            "transport_preferences": split_list(transport),
            "accommodation_preferences": split_list(accommodation),
            "requirements": split_list(requirements),
        }
        payload = {"request": request_payload, "require_confirmation": require_confirmation}
        if user_id.strip():
            payload["user_id"] = user_id.strip()
        _submit_new_trip(base_url, payload)


def render_pending(base_url: str, trip: dict) -> None:
    pending = trip.get("pending_input")
    if not pending:
        return
    trip_id = trip["trip_id"]
    st.warning(f"**需要您的输入**：{pending.get('question', '')}")
    if pending.get("type") == "clarification":
        if pending.get("missing_fields"):
            st.caption("缺少字段：" + ", ".join(pending["missing_fields"]))
        with st.form("clarification_form"):
            answer = st.text_area(
                "补充信息（可用自然语言，格式例如：2026-05-01 出发，2026-05-05 返回）"
            )
            submitted = st.form_submit_button("提交补充信息")
        if submitted:
            if not answer.strip():
                st.error("请填写补充信息。")
            else:
                _resume(base_url, trip_id, answer.strip())
    elif pending.get("type") == "confirmation":
        if pending.get("summary"):
            st.info(pending["summary"])
        col1, col2 = st.columns(2)
        with col1:
            if st.button("确认接受该计划", type="primary"):
                _resume(base_url, trip_id, {"approved": True})
        with col2:
            feedback = st.text_input("拒绝原因 / 修改意见（可选）", key="reject_feedback")
            if st.button("拒绝并重新规划"):
                _resume(
                    base_url,
                    trip_id,
                    {"approved": False, "feedback": feedback.strip() or None},
                )


def render_plan(plan: dict, request: dict | None) -> None:
    st.markdown("#### 2. 每日行程")
    if plan.get("summary"):
        st.write(plan["summary"])
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("预计总费用", f"{plan['total_estimated_cost']} {plan['currency']}")
    col2.metric("预算上限（全组）", f"{plan['budget_cap']} {plan['currency']}")
    col3.metric("剩余预算", f"{plan['remaining_budget']} {plan['currency']}")
    col4.metric("审核状态", _label(_STATUS_LABELS, plan.get("review_status")))
    st.caption(
        f"预算口径：{_label(_BASIS_LABELS, plan.get('budget_basis'))}；"
        f"计划版本：v{plan.get('plan_version')}。请查看每条记录的“数据来源/数据性质”；"
        "Mock、模型估算与开放数据都不等于已核验的官方信息。"
    )
    for day in plan.get("daily_itineraries", []):
        with st.expander(f"{day['date']} · {day['city']}（{len(day.get('items', []))} 项）", expanded=True):
            if day.get("notes"):
                st.caption(f"备注：{day['notes']}")
            if not day.get("items"):
                st.write("当日没有安排活动。")
            for item in day.get("items", []):
                place = item["place"]
                start = str(item["start_time"])[:5]
                end = str(item["end_time"])[:5]
                cost = item.get("estimated_cost", "0")
                transport_cost = item.get("transport_cost", "0")
                st.markdown(
                    f"**{start}-{end}｜{place['name']}** — {item['activity_description']}  \n"
                    f"费用：{cost} + 交通 {transport_cost} {item['currency']}｜"
                    f"来源：{place.get('source_name')}（{_label(_ORIGIN_LABELS, place.get('data_origin'))}）｜"
                    f"标签：{', '.join(place.get('tags', [])) or '—'}"
                )
                if item.get("travel_duration_from_previous_minutes") is not None:
                    st.caption(
                        f"从上一站：{item.get('transport_from_previous') or '—'} "
                        f"，约 {item['travel_duration_from_previous_minutes']} 分钟"
                    )
                for warning in item.get("warnings", []):
                    st.caption(f"提示：{warning}")
    st.markdown("#### 3. 费用明细")
    breakdown = plan.get("cost_breakdown", {})
    rows = [
        {"类别": key, "金额": value, "币种": plan.get("currency")}
        for key, value in breakdown.items()
        if key != "total"
    ]
    st.table(rows)
    st.caption(
        "费用估算覆盖行程中的活动、餐饮与本地交通；住宿与城际交通未计入，除非用户另行提供。"
    )


def render_review(plan: dict) -> None:
    st.markdown("#### 4. 审核结果与警告")
    issues = plan.get("issues", [])
    if issues:
        st.table(
            [
                {
                    "级别": _label({}, issue.get("severity")),
                    "类别": issue.get("category"),
                    "日期": issue.get("affected_date") or "—",
                    "问题": issue.get("description"),
                    "建议": issue.get("suggested_fix") or "—",
                }
                for issue in issues
            ]
        )
    else:
        st.success("没有审核问题。")
    warnings = plan.get("warnings", [])
    if warnings:
        with st.expander(f"提示与数据声明（{len(warnings)}）", expanded=False):
            for warning in warnings:
                st.markdown(f"- {warning}")
    review = plan.get("review_status")
    if review == "unresolved_issues":
        st.error("仍有未解决问题：计划已返回，但未通过全部校验，请查看上面的问题列表。")


def render_memory(trip: dict) -> None:
    memory = trip.get("memory") or {}
    recalled = memory.get("recalled") or []
    stored = int(memory.get("stored_count") or 0)
    warnings = memory.get("warnings") or []
    if not recalled and not stored and not warnings:
        return
    with st.expander(
        f"长期偏好记忆（召回 {len(recalled)} 条，本次写入 {stored} 条）",
        expanded=bool(recalled),
    ):
        st.caption("长期偏好仅作为本次规划的参考，当前请求中的日期、预算、人数与明确要求优先。")
        if recalled:
            st.table(
                [
                    {
                        "类型": item.get("memory_type"),
                        "偏好内容": item.get("content"),
                        "相似度": (
                            f"{float(item['score']):.3f}"
                            if isinstance(item.get("score"), (int, float))
                            else "—"
                        ),
                        "来源行程": item.get("source_trip_id") or "—",
                    }
                    for item in recalled
                ]
            )
        else:
            st.write("本次没有召回历史偏好。")
        if stored:
            st.caption(f"已从本次需求写入或更新 {stored} 条长期偏好。")
        for warning in warnings:
            st.warning(warning)


def render_sources(plan: dict) -> None:
    st.markdown("#### 5. 数据来源")
    provenance = plan.get("provenance", [])
    if not provenance:
        st.write("没有来源记录。")
        return
    st.table(
        [
            {
                "类型": ref.get("kind"),
                "对象": ref.get("label") or ref.get("ref_id"),
                "来源": ref.get("source_name"),
                "数据性质": _label(_ORIGIN_LABELS, ref.get("data_origin")),
                "URL": ref.get("source_url") or "—",
            }
            for ref in provenance
        ]
    )


def render_trace(base_url: str, trip: dict) -> None:
    st.markdown("#### 6. 执行轨迹与进度事件")
    trace = trip.get("trace") or {}
    agent_records = trace.get("agent_records") or []
    tool_records = trace.get("tool_records") or []
    with st.expander(f"Agent 执行记录（{len(agent_records)}）", expanded=False):
        if agent_records:
            st.table(
                [
                    {
                        "Agent": record.get("agent_name"),
                        "状态": _label(_STATUS_LABELS, record.get("status")),
                        "步骤": record.get("steps"),
                        "工具调用": record.get("tool_calls"),
                        "耗时(ms)": record.get("duration_ms"),
                        "错误": record.get("error_message") or "—",
                    }
                    for record in agent_records
                ]
            )
        else:
            st.write("暂无记录。")
    with st.expander(f"工具调用记录（{len(tool_records)}）", expanded=False):
        if tool_records:
            st.table(
                [
                    {
                        "工具": record.get("tool_name"),
                        "Agent": record.get("agent_name"),
                        "状态": _label(_STATUS_LABELS, record.get("status")),
                        "尝试": record.get("attempts"),
                        "耗时(ms)": record.get("duration_ms"),
                        "错误": record.get("error_message") or "—",
                    }
                    for record in tool_records
                ]
            )
        else:
            st.write("暂无工具调用。")
    with st.expander("进度事件（SSE 回放）", expanded=False):
        try:
            events = fetch_events(base_url, trip["trip_id"])
        except Exception as exc:
            st.caption(f"事件加载失败：{type(exc).__name__}")
            events = []
        if events:
            st.table(
                [
                    {
                        "ID": event.get("event_id"),
                        "事件": event.get("_event") or event.get("type"),
                        "Agent": event.get("agent") or "—",
                        "消息": event.get("message"),
                    }
                    for event in events
                ]
            )
        else:
            st.write("暂无事件。")
    try:
        versions = fetch_versions(base_url, trip["trip_id"])
    except Exception:
        versions = []
    if versions:
        with st.expander(f"计划版本（{len(versions)}）", expanded=False):
            st.table(
                [
                    {
                        "版本": f"v{version.get('version')}",
                        "创建时间": version.get("created_at"),
                        "审核状态": _label(_STATUS_LABELS, (version.get("plan") or {}).get("review_status")),
                    }
                    for version in versions
                ]
            )


def render_edit_form(base_url: str, trip: dict) -> None:
    request = trip.get("request")
    if not request:
        return
    st.markdown("#### 7. 修改需求并重新规划")
    with st.form("edit_form"):
        col1, col2, col3 = st.columns(3)
        with col1:
            total_budget = st.number_input(
                "预算金额", min_value=1.0, value=float(request.get("total_budget", 8000)), step=100.0
            )
        with col2:
            travelers = st.number_input(
                "出行人数", min_value=1, max_value=30, value=int(request.get("travelers", 2)), step=1
            )
        with col3:
            pace = st.selectbox(
                "出行节奏",
                options=["relaxed", "moderate", "intensive"],
                index=["relaxed", "moderate", "intensive"].index(request.get("travel_pace", "moderate")),
                format_func=lambda value: _PACE_LABELS.get(value, value),
                key="edit_pace",
            )
        feedback = st.text_input("修改意见 / 追加要求（可选）")
        submitted = st.form_submit_button("提交修改并重新规划")
    if submitted:
        payload: dict = {
            "updates": {
                "total_budget": str(total_budget),
                "travelers": int(travelers),
                "travel_pace": pace,
            }
        }
        if feedback.strip():
            payload["feedback"] = feedback.strip()
        _patch_and_replan(base_url, trip["trip_id"], payload)


_LIVE_EVENT_LABELS = {
    "trip_created": "任务已创建，准备启动 Agent",
    "requirements_started": "Supervisor：正在理解旅行需求",
    "requirements_parsed": "Supervisor：需求理解完成",
    "research_branch_started": "Research：正在并行调研",
    "research_branch_completed": "Research：一个调研分支已完成",
    "research_merge_started": "Research：正在汇总调研结果",
    "research_merged": "Research：调研结果已汇总",
    "plan_started": "Planner：正在生成行程",
    "plan_created": "Planner：行程草案已生成",
    "validation_started": "Validator：正在执行规则校验",
    "validation_completed": "Validator：规则校验完成",
    "semantic_review_started": "Reviewer：正在进行语义审核",
    "semantic_review_completed": "Reviewer：语义审核完成",
    "revision_feedback_started": "Supervisor：正在整理审核意见",
    "replanning": "Supervisor：触发重新规划",
    "confirmation_requested": "等待用户确认",
    "workflow_completed": "工作流执行完成",
    "workflow_failed": "工作流执行失败",
}


def render_live_progress(base_url: str, trip: dict) -> None:
    """Consume the persisted SSE stream and show the currently executing workflow stage."""
    trip_id = trip["trip_id"]
    last_event_id = 0
    with st.status("Agent 正在执行，请稍候…", expanded=True) as progress:
        try:
            for event in stream_trip_events(base_url, trip_id, last_event_id=last_event_id):
                raw_id = event.get("event_id") or event.get("_sse_id")
                if raw_id is not None:
                    try:
                        last_event_id = max(last_event_id, int(raw_id))
                    except (TypeError, ValueError):
                        pass
                event_type = event.get("_event") or event.get("type") or "workflow_event"
                label = _LIVE_EVENT_LABELS.get(event_type, event_type)
                agent = event.get("agent")
                progress.update(
                    label=f"{label}" + (f" · {agent}" if agent else ""),
                    state="running",
                    expanded=True,
                )
                message = event.get("message")
                if message:
                    progress.write(message)
                data = event.get("data") or {}
                branch = data.get("branch")
                if branch:
                    progress.caption(f"调研分支：{branch}")
        except Exception as exc:
            progress.update(label="进度连接中断", state="error", expanded=True)
            st.warning(
                f"实时进度连接暂时中断（{type(exc).__name__}）。Agent 可能仍在后台运行；"
                "可点击“刷新”重新获取状态。"
            )
            return

    latest = _safe_get_trip(base_url, trip_id)
    if latest is not None:
        st.session_state["trip"] = latest
        if latest.get("status") != "running":
            st.rerun()
        st.info("工作流仍在运行，刷新页面可重新连接进度流。")


def render_trip(base_url: str) -> None:
    trip = st.session_state.get("trip")
    if not trip:
        st.info("填写上方表单提交一个旅行需求。数据来源与数据性质会显示在生成的计划中。")
        return
    trip_id = trip["trip_id"]
    col1, col2, col3 = st.columns([3, 1, 1])
    with col1:
        st.markdown(
            f"### 当前行程：`{trip_id}`  \n状态：**{_label(_STATUS_LABELS, trip.get('status'))}**"
            f"｜计划版本：v{trip.get('plan_version', 0)}"
        )
    with col2:
        if st.button("刷新"):
            _refresh(base_url, trip_id)
    with col3:
        if st.button("开始新旅行"):
            st.session_state.pop("trip", None)
            st.rerun()
    if trip.get("error"):
        st.error(trip["error"])
    if trip.get("status") == "running":
        render_live_progress(base_url, trip)
        # Refresh the local snapshot after the SSE stream closes.
        trip = st.session_state.get("trip", trip)
    render_memory(trip)
    render_pending(base_url, trip)
    plan = trip.get("plan")
    if plan:
        render_plan(plan, trip.get("request"))
        render_review(plan)
        render_sources(plan)
    elif trip.get("status") == "awaiting_clarification":
        st.info("需求尚不完整，请在上方补充信息。")
    elif trip.get("status") == "failed":
        st.error("规划失败，请查看错误信息或重新提交需求。")
    render_trace(base_url, trip)
    render_edit_form(base_url, trip)


def main() -> None:
    st.set_page_config(page_title="TripMate · Multi-Agent 旅行规划", page_icon="🧭", layout="wide")
    st.title("🧭 TripMate — Multi-Agent 旅行规划")
    st.caption(
        "LangGraph 多 Agent 协作 + 确定性预算/时间校验 + 有界重规划 + Human-in-the-loop。"
        "数据来源以计划中每条记录的 source_name / data_origin 标注为准（可能为 Mock 演示或真实开放数据）；"
        "Mock、模型估算与开放数据都不等于已核验的官方信息。"
    )
    with st.sidebar:
        st.header("连接设置")
        default_base = os.environ.get("TRIPMATE_API_URL", DEFAULT_API_BASE)
        api_base = st.text_input(
            "API 地址",
            value=st.session_state.get("api_base", default_base),
            help="TripMate 后端 API 地址；由当前运行的实例提供。",
        )
        st.session_state["api_base"] = api_base
        st.divider()
        st.markdown(
            "**使用提示**\n\n"
            "- 在左侧确认或修改 API 地址。\n"
            "- 提交后会立即创建行程，页面通过 SSE 展示 Supervisor、Research、Planner、Reviewer 等阶段的实时进度。\n"
            "- 数据是 Mock、开放数据还是模型估算，以计划中的来源标注为准。"
        )
        st.caption("预算、时间冲突与可重试次数均由确定性代码处理；LLM 只负责语义与规划。")
    render_request_form(api_base)
    render_trip(api_base)


if __name__ == "__main__":
    main()
