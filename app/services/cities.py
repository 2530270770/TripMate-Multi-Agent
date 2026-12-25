"""Destination name normalization shared by parser, mock provider, and planner."""

from __future__ import annotations

# alias (lower-case) -> canonical English city name used by the mock catalog
_CITY_ALIASES: dict[str, str] = {
    "大阪": "Osaka",
    "osaka": "Osaka",
    "京都": "Kyoto",
    "kyoto": "Kyoto",
    "东京": "Tokyo",
    "東京": "Tokyo",
    "tokyo": "Tokyo",
    "北京": "Beijing",
    "beijing": "Beijing",
    "上海": "Shanghai",
    "shanghai": "Shanghai",
    "成都": "Chengdu",
    "chengdu": "Chengdu",
    "西安": "Xian",
    "xian": "Xian",
    "xi'an": "Xian",
    "杭州": "Hangzhou",
    "hangzhou": "Hangzhou",
    "苏州": "Suzhou",
    "suzhou": "Suzhou",
    "广州": "Guangzhou",
    "guangzhou": "Guangzhou",
    "深圳": "Shenzhen",
    "shenzhen": "Shenzhen",
    "三亚": "Sanya",
    "sanya": "Sanya",
    "香港": "Hong Kong",
    "hong kong": "Hong Kong",
    "hongkong": "Hong Kong",
    "台北": "Taipei",
    "taipei": "Taipei",
    "大理": "Dali",
    "dali": "Dali",
    "丽江": "Lijiang",
    "lijiang": "Lijiang",
}

# Chinese aliases of the supported mock catalog entries (used by the heuristic parser)
MOCK_CATALOG_ALIASES: dict[str, str] = {
    "大阪": "Osaka",
    "osaka": "Osaka",
    "京都": "Kyoto",
    "kyoto": "Kyoto",
    "东京": "Tokyo",
    "東京": "Tokyo",
    "tokyo": "Tokyo",
    "北京": "Beijing",
    "beijing": "Beijing",
    "上海": "Shanghai",
    "shanghai": "Shanghai",
}


def canonical_city(name: str | None) -> str:
    """Return the canonical English name when known, otherwise the stripped input."""
    if name is None:
        return ""
    cleaned = name.strip()
    return _CITY_ALIASES.get(cleaned.lower(), cleaned)


def city_matches(destination: str, place_city: str) -> bool:
    """Loose city comparison that tolerates aliases and case differences."""
    left = canonical_city(destination).lower()
    right = canonical_city(place_city).lower()
    return bool(left) and left == right


def supported_cities() -> set[str]:
    return {name for name in _CITY_ALIASES.values()}
