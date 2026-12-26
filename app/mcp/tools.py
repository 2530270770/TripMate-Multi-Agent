"""Expose discovered MCP tools through the TripMate Agent Harness.

MCP tool input schemas are converted to strict Pydantic argument models so
every MCP invocation still passes through ``ToolExecutor`` validation,
authorization, timeout, retry, and tracing. Results from the four Amap tools
are normalized into TripMate's evidence-bearing models where a mapping is
well-defined (weather -> WeatherInfo, input tips -> Place).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, timezone
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, create_model

from app.harness.tool_registry import ToolSpec
from app.mcp.client import MCPToolInfo
from app.models.execution import utcnow
from app.models.travel import DataOrigin, Place, WeatherInfo

logger = logging.getLogger("tripmate.mcp.tools")

AMAP_MCP_SOURCE_NAME = "高德地图 (Amap MCP)"
MCP_WEATHER_TOOL = "maps_weather"
MCP_GEO_TOOL = "maps_geo"
MCP_REGEO_TOOL = "maps_regeocode"
MCP_INPUT_TIPS_TOOL = "maps_input_tips"
AMAP_MCP_TOOL_NAMES = frozenset(
    {MCP_WEATHER_TOOL, MCP_GEO_TOOL, MCP_REGEO_TOOL, MCP_INPUT_TIPS_TOOL}
)

_MODEL_CACHE: dict[tuple[str, str], type[BaseModel]] = {}


# --------------------------------------------------------------------------- JSON Schema -> Pydantic


def _literal_type(values: list[Any]) -> Any:
    try:
        return Literal[tuple(values)]  # type: ignore[return-value]
    except Exception:
        return str


def _is_nullable(schema: dict[str, Any]) -> bool:
    if schema.get("nullable") is True:
        return True
    schema_type = schema.get("type")
    if isinstance(schema_type, list) and "null" in schema_type:
        return True
    for key in ("anyOf", "oneOf"):
        options = schema.get(key)
        if isinstance(options, list) and any(
            isinstance(option, dict) and option.get("type") == "null" for option in options
        ):
            return True
    return False


def _json_type(schema: dict[str, Any], depth: int = 0) -> Any:
    """Best-effort JSON Schema type mapping; unknown shapes degrade to ``Any``."""
    if not isinstance(schema, dict) or depth > 6:
        return Any
    enum_values = schema.get("enum")
    if isinstance(enum_values, list) and enum_values:
        return _literal_type(enum_values)
    for key in ("anyOf", "oneOf"):
        options = schema.get(key)
        if isinstance(options, list):
            variants = [
                option
                for option in options
                if not (isinstance(option, dict) and option.get("type") == "null")
            ]
            if len(variants) == 1:
                return _json_type(variants[0], depth + 1)
            mapped: list[Any] = []
            for option in variants[:5]:
                candidate = _json_type(option, depth + 1)
                if candidate is not Any and candidate not in mapped:
                    mapped.append(candidate)
            if not mapped:
                return Any
            if len(mapped) == 1:
                return mapped[0]
            try:
                return Union[tuple(mapped)]  # type: ignore[valid-type]
            except Exception:
                return Any
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        non_null = [value for value in schema_type if value != "null"]
        if len(non_null) == 1:
            return _json_type({**schema, "type": non_null[0]}, depth + 1)
        return Any
    if schema_type == "string":
        return str
    if schema_type == "integer":
        return int
    if schema_type == "number":
        return float
    if schema_type == "boolean":
        return bool
    if schema_type == "array":
        items = schema.get("items")
        if isinstance(items, dict):
            return list[_json_type(items, depth + 1)]  # type: ignore[valid-type]
        return list[Any]
    if schema_type == "object" or "properties" in schema:
        return dict[str, Any]
    return Any


def args_model_from_schema(tool_name: str, schema: dict[str, Any] | None) -> type[BaseModel]:
    """Build (and cache) a strict Pydantic model from an MCP tool input schema."""
    schema = schema if isinstance(schema, dict) else {}
    cache_key = (tool_name, json.dumps(schema, sort_keys=True, ensure_ascii=False, default=str))
    cached = _MODEL_CACHE.get(cache_key)
    if cached is not None:
        return cached
    properties = schema.get("properties")
    properties = properties if isinstance(properties, dict) else {}
    required = set(schema.get("required") or [])
    fields: dict[str, Any] = {}
    for index, (raw_name, raw_schema) in enumerate(properties.items()):
        prop = raw_schema if isinstance(raw_schema, dict) else {}
        safe_name = (
            raw_name
            if isinstance(raw_name, str) and raw_name.isidentifier() and not raw_name.startswith("_")
            else f"field_{index}"
        )
        annotation = _json_type(prop)
        nullable = _is_nullable(prop)
        field_kwargs: dict[str, Any] = {}
        if prop.get("description"):
            field_kwargs["description"] = str(prop["description"])
        if safe_name != raw_name:
            field_kwargs["alias"] = raw_name
        if raw_name in required:
            if nullable and annotation is not Any:
                annotation = Optional[annotation]
            fields[safe_name] = (annotation, Field(..., **field_kwargs))
        else:
            default = prop.get("default") if "default" in prop else None
            if not isinstance(default, (str, int, float, bool)) and default is not None:
                default = None
            optional_type = Any if annotation is Any else Optional[annotation]
            fields[safe_name] = (optional_type, Field(default, **field_kwargs))
    extra = "allow" if schema.get("additionalProperties") is True or not properties else "forbid"
    safe_model_name = re.sub(r"[^0-9A-Za-z_]", "_", tool_name) or "MCPTool"
    if not safe_model_name[0].isalpha():
        safe_model_name = f"Tool_{safe_model_name}"
    model = create_model(
        f"{safe_model_name}Args",
        __config__=ConfigDict(extra=extra, populate_by_name=True),
        **fields,
    )
    _MODEL_CACHE[cache_key] = model
    return model


# --------------------------------------------------------------------------- result normalization


def _parse_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return utcnow()
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return utcnow()


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _coordinate_pair(value: Any) -> tuple[float | None, float | None]:
    """Accept either {'longitude','latitude'} or Amap's 'lon,lat' string."""
    if isinstance(value, dict):
        longitude = _number(value.get("longitude", value.get("lon")))
        latitude = _number(value.get("latitude", value.get("lat")))
        return longitude, latitude
    if isinstance(value, str) and "," in value:
        parts = value.split(",")
        if len(parts) == 2:
            return _number(parts[0]), _number(parts[1])
    return None, None


def _weather_list(data: Any, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    city = str(arguments.get("city") or data.get("city") or "").strip()
    if not city:
        return []
    casts: Any = data.get("casts")
    if not isinstance(casts, list):
        forecasts = data.get("forecasts")
        if isinstance(forecasts, list) and forecasts and isinstance(forecasts[0], dict):
            casts = forecasts[0].get("casts")
            city = city or str(forecasts[0].get("city") or "")
    if not isinstance(casts, list):
        return []
    source_name = str(data.get("source") or AMAP_MCP_SOURCE_NAME)
    retrieved_at = _parse_datetime(data.get("retrieved_at"))
    weather: list[dict[str, Any]] = []
    for cast in casts:
        if not isinstance(cast, dict):
            continue
        date_text = cast.get("date") or cast.get("date_text")
        if not isinstance(date_text, str):
            continue
        try:
            day = date.fromisoformat(date_text[:10])
        except ValueError:
            continue
        day_weather = cast.get("day_weather") or cast.get("dayweather")
        night_weather = cast.get("night_weather") or cast.get("nightweather")
        condition: str | None
        if day_weather and night_weather and day_weather != night_weather:
            condition = f"白天 {day_weather} / 夜间 {night_weather}"
        else:
            condition = day_weather or night_weather or None
        min_temp = _number(cast.get("night_temp_c", cast.get("nighttemp")))
        max_temp = _number(cast.get("day_temp_c", cast.get("daytemp")))
        if min_temp is not None and max_temp is not None and min_temp > max_temp:
            min_temp, max_temp = max_temp, min_temp
        weather.append(
            WeatherInfo(
                location=city,
                date=day,
                condition=condition,
                min_temperature_c=min_temp,
                max_temperature_c=max_temp,
                precipitation_probability=None,
                source_name=source_name,
                source_url=None,
                retrieved_at=retrieved_at,
                data_origin=DataOrigin.PROVIDER,
            ).model_dump(mode="json")
        )
    return weather


def _input_tips_list(data: Any, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    if isinstance(data, list):
        tips = data
        wrapper: dict[str, Any] = {}
    elif isinstance(data, dict):
        tips = data.get("tips")
        wrapper = data
    else:
        return []
    if not isinstance(tips, list):
        return []
    requested_city = str(arguments.get("city") or "").strip()
    source_name = str(wrapper.get("source") or AMAP_MCP_SOURCE_NAME)
    retrieved_at = _parse_datetime(wrapper.get("retrieved_at"))
    datatype = str(arguments.get("datatype") or "")
    category = "restaurant" if "餐饮" in datatype or "restaurant" in datatype.lower() else "poi"
    places: list[dict[str, Any]] = []
    for tip in tips:
        if not isinstance(tip, dict):
            continue
        name = str(tip.get("name") or "").strip()
        if not name:
            continue
        address_value = tip.get("address")
        if isinstance(address_value, list):
            address = " ".join(str(part) for part in address_value if part)
        else:
            address = str(address_value).strip() if address_value else None
        city = requested_city or str(tip.get("city") or "").strip() or "未知"
        tip_id = str(tip.get("id") or "").strip()
        if not tip_id:
            digest = hashlib.sha1(f"{city}|{name}|{address or ''}".encode("utf-8")).hexdigest()
            tip_id = f"tip-{digest[:16]}"
        longitude, latitude = _coordinate_pair(tip.get("location"))
        places.append(
            Place(
                place_id=f"amap:{tip_id}",
                name=name,
                city=city,
                category=category,
                address=address or None,
                latitude=latitude,
                longitude=longitude,
                description=None,
                tags=[],
                estimated_visit_duration_minutes=None,
                estimated_cost=None,
                currency=None,
                opening_hours=None,
                rating=None,
                source_name=source_name,
                source_url=None,
                retrieved_at=retrieved_at,
                data_origin=DataOrigin.PROVIDER,
            ).model_dump(mode="json")
        )
    return places


def normalize_mcp_result(tool_name: str, data: Any, arguments: dict[str, Any]) -> Any:
    """Map MCP results into internal models where the mapping is well-defined."""
    if tool_name == MCP_WEATHER_TOOL:
        return _weather_list(data, arguments)
    if tool_name == MCP_INPUT_TIPS_TOOL:
        return _input_tips_list(data, arguments)
    return data


# --------------------------------------------------------------------------- ToolSpec construction


def build_mcp_tool_specs(
    client: Any,
    tools: list[MCPToolInfo] | tuple[MCPToolInfo, ...],
    *,
    allowed_agents: frozenset[str] | None,
    supported_names: frozenset[str] = AMAP_MCP_TOOL_NAMES,
    timeout_seconds: float | None = None,
) -> list[ToolSpec]:
    """Wrap discovered MCP tools as Harness ``ToolSpec`` objects."""
    specs: list[ToolSpec] = []
    for info in tools:
        if info.name not in supported_names:
            continue
        args_model = args_model_from_schema(info.name, info.input_schema)

        async def handler(args: BaseModel, _info: MCPToolInfo = info) -> Any:
            arguments = args.model_dump(exclude_none=True, by_alias=True)
            raw = await client.call_tool(_info.name, arguments)
            return normalize_mcp_result(_info.name, raw, arguments)

        description = info.description.strip() or f"Amap MCP tool {info.name}"
        specs.append(
            ToolSpec(
                name=info.name,
                description=description,
                args_schema=args_model,
                handler=handler,
                allowed_agents=allowed_agents,
                timeout_seconds=timeout_seconds,
                tags=("mcp", "amap"),
            )
        )
    return specs


__all__ = [
    "AMAP_MCP_SOURCE_NAME",
    "AMAP_MCP_TOOL_NAMES",
    "args_model_from_schema",
    "build_mcp_tool_specs",
    "normalize_mcp_result",
]
