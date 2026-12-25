"""Agent-callable research tools built over a TravelDataProvider adapter."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.harness.tool_registry import ToolRegistry, ToolSpec
from app.models.travel import DestinationInfo, Place, RouteEstimate, WeatherInfo
from app.services.providers import TravelDataProvider

RESEARCH_AGENTS = frozenset({"research", "travel_agent"})


class SearchAttractionsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    destination: str = Field(min_length=1, description="Destination city or region")
    interests: list[str] = Field(default_factory=list, description="Interests to rank candidates by")
    limit: int = Field(default=8, ge=1, le=20, description="Number of candidates; use 8+ for multi-day trips")


class SearchRestaurantsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    destination: str = Field(min_length=1, description="Destination city or region")
    preferences: list[str] = Field(default_factory=list, description="Cuisine or dietary preferences")
    limit: int = Field(default=6, ge=1, le=20, description="Number of candidates; use 6+ for multi-day trips")


class GetPlaceDetailsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    place_id: str = Field(min_length=1, description="Provider/place identifier from a previous search")


class GetWeatherInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location: str = Field(min_length=1)
    start_date: date
    end_date: date

    @model_validator(mode="after")
    def _validate_range(self) -> "GetWeatherInput":
        if self.end_date < self.start_date:
            raise ValueError("end_date must not precede start_date")
        return self


class SearchRouteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: str = Field(min_length=1, description="Origin place id or name")
    destination: str = Field(min_length=1, description="Destination place id or name")
    mode: str = Field(default="transit", description="walking, transit, or driving")


class SearchDestinationInfoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    destination: str = Field(min_length=1)
    query: str | None = Field(default=None, description="Optional focus of the query")


def build_tool_registry(provider: TravelDataProvider) -> ToolRegistry:
    """Register the six research tools, all routed through the provider adapter."""
    registry = ToolRegistry()

    async def search_attractions(args: SearchAttractionsInput) -> list[Place]:
        return await provider.search_attractions(args.destination, args.interests, args.limit)

    async def search_restaurants(args: SearchRestaurantsInput) -> list[Place]:
        return await provider.search_restaurants(args.destination, args.preferences, args.limit)

    async def get_place_details(args: GetPlaceDetailsInput) -> Place | None:
        return await provider.get_place_details(args.place_id)

    async def get_weather(args: GetWeatherInput) -> list[WeatherInfo]:
        return await provider.get_weather(args.location, args.start_date, args.end_date)

    async def search_route(args: SearchRouteInput) -> RouteEstimate:
        return await provider.search_route(args.origin, args.destination, args.mode)

    async def search_destination_info(args: SearchDestinationInfoInput) -> list[DestinationInfo]:
        return await provider.search_destination_info(args.destination, args.query)

    registry.register(
        ToolSpec(
            name="search_attractions",
            description="Search candidate attractions for a destination, ranked by interests. Returns sourced Place records.",
            args_schema=SearchAttractionsInput,
            handler=search_attractions,
            allowed_agents=RESEARCH_AGENTS,
            tags=("research", "places"),
        )
    )
    registry.register(
        ToolSpec(
            name="search_restaurants",
            description="Search candidate restaurants for a destination. Returns sourced Place records.",
            args_schema=SearchRestaurantsInput,
            handler=search_restaurants,
            allowed_agents=RESEARCH_AGENTS,
            tags=("research", "places"),
        )
    )
    registry.register(
        ToolSpec(
            name="get_place_details",
            description="Retrieve details for a place identifier returned by a search tool.",
            args_schema=GetPlaceDetailsInput,
            handler=get_place_details,
            allowed_agents=RESEARCH_AGENTS,
            tags=("research", "places"),
        )
    )
    registry.register(
        ToolSpec(
            name="get_weather",
            description="Retrieve weather information for a location and date range where available.",
            args_schema=GetWeatherInput,
            handler=get_weather,
            allowed_agents=RESEARCH_AGENTS,
            tags=("research", "weather"),
        )
    )
    registry.register(
        ToolSpec(
            name="search_route",
            description="Estimate travel duration/distance between two places for a travel mode.",
            args_schema=SearchRouteInput,
            handler=search_route,
            allowed_agents=RESEARCH_AGENTS,
            tags=("research", "route"),
        )
    )
    registry.register(
        ToolSpec(
            name="search_destination_info",
            description="Retrieve supplementary destination information for a query.",
            args_schema=SearchDestinationInfoInput,
            handler=search_destination_info,
            allowed_agents=RESEARCH_AGENTS,
            tags=("research", "destination"),
        )
    )
    return registry
