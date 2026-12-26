"""Research Agent: tool-calling branches that return typed, provenance-bearing data."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, ValidationError

from app.agents.base import make_run_id
from app.harness.agent_executor import AgentExecutor
from app.harness.context_manager import ContextManager
from app.llm.prompts import RESEARCH_SYSTEM_PROMPT
from app.llm.protocol import TASK_RESEARCH
from app.models.execution import AgentExecutionRecord, ToolExecutionResult
from app.models.travel import (
    DestinationInfo,
    Place,
    ResearchBundle,
    RouteEstimate,
    TravelRequest,
    WeatherInfo,
)
from app.services.cities import canonical_city

BRANCH_TOOLS: dict[str, tuple[str, ...]] = {
    "attractions": ("search_attractions", "get_place_details", "maps_input_tips"),
    "restaurants": ("search_restaurants", "get_place_details", "maps_input_tips"),
    "context": (
        "get_weather",
        "search_destination_info",
        "search_route",
        "maps_weather",
        "maps_geo",
        "maps_regeocode",
    ),
}

BRANCH_INSTRUCTIONS: dict[str, str] = {
    "attractions": (
        "Search candidate attractions for every destination in original_constraints. "
        "If maps_input_tips is available, also query it per destination with the exact destination "
        "city and attraction keywords to enrich candidates."
    ),
    "restaurants": (
        "Search candidate restaurants for every destination in original_constraints. "
        "If maps_input_tips is available, also query it per destination with the exact destination "
        "city and local-food keywords to enrich candidates."
    ),
    "context": (
        "Fetch weather and supplementary destination info for every destination, and search intercity routes "
        "between each consecutive destination pair when the provider supports the requested mode. "
        "If Amap MCP tools are available, use maps_weather for destination weather, maps_geo to resolve "
        "addresses to coordinates, and maps_regeocode to verify coordinates."
    ),
}


class ResearchBranchResult(BaseModel):
    branch: str
    ok: bool = True
    places: list[Place] = Field(default_factory=list)
    weather: list[WeatherInfo] = Field(default_factory=list)
    destination_info: list[DestinationInfo] = Field(default_factory=list)
    routes: list[RouteEstimate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    agent_records: list[AgentExecutionRecord] = Field(default_factory=list)
    tool_records: list[ToolExecutionResult] = Field(default_factory=list)
    error: str | None = None


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))


def _normalize_place_text(value: str) -> str:
    return re.sub(r"\W+", "", value.casefold())


def merge_research_branches(branches: list[ResearchBranchResult]) -> ResearchBundle:
    """Deterministic merge of parallel branch outputs; partial failures become warnings."""
    attractions: list[Place] = []
    restaurants: list[Place] = []
    weather: list[WeatherInfo] = []
    destination_info: list[DestinationInfo] = []
    routes: list[RouteEstimate] = []
    warnings: list[str] = []
    seen_places: set[tuple[str, str, str, str]] = set()
    seen_weather: set[tuple[str, str]] = set()
    seen_info: set[tuple[str, str]] = set()
    seen_routes: set[tuple[str, str, str]] = set()

    for branch in branches:
        warnings.extend(branch.warnings)
        for place in branch.places:
            identities = {("id", place.place_id, "", "")}
            if place.address:
                identities.add((
                    "address",
                    canonical_city(place.city).casefold(),
                    _normalize_place_text(place.name),
                    _normalize_place_text(place.address),
                ))
            if identities & seen_places:
                seen_places.update(identities)
                continue
            seen_places.update(identities)
            if branch.branch == "restaurants" or place.category == "restaurant":
                restaurants.append(place)
            else:
                attractions.append(place)
        for item in branch.weather:
            key = (item.location, item.date.isoformat())
            if key not in seen_weather:
                seen_weather.add(key)
                weather.append(item)
        for info in branch.destination_info:
            key = (info.destination, info.summary)
            if key not in seen_info:
                seen_info.add(key)
                destination_info.append(info)
        for route in branch.routes:
            key = (route.origin_name, route.destination_name, route.mode)
            if key not in seen_routes:
                seen_routes.add(key)
                routes.append(route)
    return ResearchBundle(
        attractions=attractions,
        restaurants=restaurants,
        weather=weather,
        destination_info=destination_info,
        routes=routes,
        warnings=_unique(warnings),
    )


class ResearchAgent:
    name = "research"

    def __init__(self, executor: AgentExecutor, *, max_context_chars: int = 24000, max_steps: int = 4) -> None:
        self.executor = executor
        self.max_context_chars = max_context_chars
        self.max_steps = max_steps

    async def gather(
        self, *, branch: str, request: TravelRequest, run_id: str | None = None
    ) -> ResearchBranchResult:
        if branch not in BRANCH_TOOLS:
            raise ValueError(f"unknown research branch '{branch}'")
        run_id = run_id or make_run_id("research", self.name)
        context = (
            ContextManager(original_constraints=request, max_chars=self.max_context_chars)
            .set_task({"branch": branch, "instruction": BRANCH_INSTRUCTIONS[branch]})
        )
        result = await self.executor.run_tools(
            agent_name=self.name,
            task_channel=TASK_RESEARCH,
            system_prompt=RESEARCH_SYSTEM_PROMPT,
            input_text=context.to_prompt_text(),
            allowed_tools=BRANCH_TOOLS[branch],
            run_id=run_id,
            max_steps=self.max_steps,
        )
        branch_result = ResearchBranchResult(
            branch=branch,
            ok=result.ok,
            agent_records=[result.record],
            tool_records=list(result.tool_results),
            error=None if result.ok else (result.error_message or result.status.value),
        )
        warnings: list[str] = []
        failures: set[str] = set()
        for tool_result in result.tool_results:
            if not tool_result.ok:
                failures.add(tool_result.tool_name)
                warnings.append(
                    f"工具 {tool_result.tool_name} 调用失败（{tool_result.status.value}）："
                    f"{tool_result.error_message or tool_result.error_type or '未知错误'}"
                )
                continue
            try:
                self._collect(tool_result, branch_result)
            except (ValidationError, TypeError, ValueError) as exc:
                warnings.append(f"工具 {tool_result.tool_name} 的返回数据无法校验：{type(exc).__name__}")
        if result.ok and not result.tool_results:
            warnings.append(f"{branch} 调研没有调用任何工具，可能缺少候选数据。")
        destinations = list(request.destinations)
        if branch == "attractions":
            for destination in destinations:
                if not any(self._matches(destination, place.city) for place in branch_result.places):
                    if "search_attractions" not in failures:
                        warnings.append(f"未找到目的地 {destination} 的候选景点数据。")
        elif branch == "restaurants":
            for destination in destinations:
                if not any(self._matches(destination, place.city) for place in branch_result.places):
                    if "search_restaurants" not in failures:
                        warnings.append(f"未找到目的地 {destination} 的候选餐厅数据。")
        else:
            for destination in destinations:
                if not any(self._matches(destination, info.location) for info in branch_result.weather):
                    if "get_weather" not in failures:
                        warnings.append(f"未找到目的地 {destination} 的天气数据。")
                if not any(
                    self._matches(destination, info.destination) for info in branch_result.destination_info
                ):
                    if "search_destination_info" not in failures:
                        warnings.append(f"未找到目的地 {destination} 的目的地补充信息。")
        if not result.ok:
            warnings.append(
                f"{branch} 调研 Agent 未正常完成（{result.status.value}）："
                f"{result.error_message or result.error_type or '未知错误'}"
            )
        branch_result.warnings = _unique(warnings)
        return branch_result

    @staticmethod
    def _matches(destination: str, value: str) -> bool:
        from app.services.cities import city_matches

        return city_matches(destination, value) or value.lower() == destination.lower()

    @staticmethod
    def _collect(tool_result: ToolExecutionResult, target: ResearchBranchResult) -> None:
        data = tool_result.data
        name = tool_result.tool_name
        if name in {"search_attractions", "search_restaurants", "maps_input_tips"}:
            if not isinstance(data, list):
                raise TypeError("expected a list of places")
            target.places.extend(Place.model_validate(item) for item in data)
        elif name == "get_place_details":
            if isinstance(data, dict):
                target.places.append(Place.model_validate(data))
        elif name in {"get_weather", "maps_weather"}:
            if not isinstance(data, list):
                raise TypeError("expected a list of weather records")
            target.weather.extend(WeatherInfo.model_validate(item) for item in data)
        elif name == "search_destination_info":
            if not isinstance(data, list):
                raise TypeError("expected a list of destination info records")
            target.destination_info.extend(DestinationInfo.model_validate(item) for item in data)
        elif name == "search_route":
            if isinstance(data, dict):
                target.routes.append(RouteEstimate.model_validate(data))

    async def gather_attractions(self, request: TravelRequest, *, run_id: str | None = None) -> ResearchBranchResult:
        return await self.gather(branch="attractions", request=request, run_id=run_id)

    async def gather_restaurants(self, request: TravelRequest, *, run_id: str | None = None) -> ResearchBranchResult:
        return await self.gather(branch="restaurants", request=request, run_id=run_id)

    async def gather_context(self, request: TravelRequest, *, run_id: str | None = None) -> ResearchBranchResult:
        return await self.gather(branch="context", request=request, run_id=run_id)
