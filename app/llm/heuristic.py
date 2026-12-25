"""Deterministic heuristic parser for natural-language travel requests.

This is the offline fallback used by the mock LLM. It only extracts what the
user explicitly wrote; missing critical values stay missing so the workflow can
ask for clarification. It never infers dates, traveler counts, or budget basis.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from app.models.travel import BudgetBasis, TravelPace, TravelRequestDraft
from app.services.cities import MOCK_CATALOG_ALIASES, canonical_city

_CN_NUMERALS = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}

_INTEREST_ALIASES: list[tuple[tuple[str, ...], str]] = [
    (("动漫", "anime", "comic", "二次元"), "动漫"),
    (("美食", "food", "cuisine", "gastronomy", "好吃"), "美食"),
    (("自然", "nature", "风景", "户外", "outdoor", "hiking"), "自然"),
    (("历史", "history", "historic", "文化"), "历史"),
    (("购物", "shopping", "shop"), "购物"),
    (("夜景", "night view", "nightlife", "night"), "夜景"),
    (("温泉", "onsen", "hot spring"), "温泉"),
    (("亲子", "family", "kids", "children"), "亲子"),
    (("建筑", "architecture", "building"), "建筑"),
    (("博物馆", "museum"), "博物馆"),
    (("主题公园", "theme park", "amusement"), "主题公园"),
    (("摄影", "photo", "photography"), "摄影"),
]

_ORIGIN_RE = re.compile(r"从(?P<origin>[^，,。；;\s]{1,12}?)出发")
_ORIGIN_LABEL_RE = re.compile(r"出发地[:：]\s*(?P<origin>[^，,。；;\s]+)")
_ORIGIN_EN_RE = re.compile(r"\bfrom\s+(?P<origin>[A-Za-z\u4e00-\u9fa5 ]{1,20}?)\s+to\b", re.IGNORECASE)

_DATE_RE = re.compile(r"(?P<y>\d{4})\s*[年\-/.]\s*(?P<m>\d{1,2})\s*[月\-/.]\s*(?P<d>\d{1,2})\s*日?")
_DAYS_RE = re.compile(r"(?P<days>\d+|[一二两三四五六七八九十])\s*(?:天|晚|days?|nights?)", re.IGNORECASE)
_TRAVELERS_RE = re.compile(
    r"(?P<count>\d+|[一二两三四五六七八九十])\s*(?:人|位|名|adults?|travelers?|people|persons?)",
    re.IGNORECASE,
)
_BUDGET_WORD_RE = re.compile(
    r"(?:预算|budget|费用)[^\d]{0,14}(?P<amount>\d[\d,]*(?:\.\d+)?)", re.IGNORECASE
)
_BUDGET_UNIT_RE = re.compile(
    r"(?P<amount>\d[\d,]*(?:\.\d+)?)\s*(?:元|块|CNY|RMB|人民币|日元|円|JPY|美元|USD|欧元|EUR)",
    re.IGNORECASE,
)
_INTEREST_RE = re.compile(
    r"(?:喜欢|爱好|兴趣|interested\s+in|love|prefer)\s*[:：]?\s*(?P<body>[^。；;\n]+)",
    re.IGNORECASE,
)
_REQUIREMENT_RE = re.compile(
    r"(?:要求|约束|注意事项|constraints?|requirements?)\s*[:：]\s*(?P<body>[^\n]+)", re.IGNORECASE
)
_DESTINATION_HINT_RE = re.compile(
    r"(?:去|到|目的地\s*[:：]?|destinations?\s*[:：]?)\s*(?P<name>[A-Za-z\u4e00-\u9fa5]+?)\s*(?:旅行|旅游|玩|度假|自由行|出差|,|，|。|$)",
    re.IGNORECASE,
)


def _cn_to_int(token: str) -> int | None:
    token = token.strip()
    if token.isdigit():
        return int(token)
    return _CN_NUMERALS.get(token)


def _extract_cities(text: str) -> list[str]:
    positions: dict[str, tuple[int, str]] = {}
    lowered = text.lower()
    for alias, canonical in MOCK_CATALOG_ALIASES.items():
        alias_lower = alias.lower()
        if alias_lower.isascii():
            match = re.search(rf"(?<![a-z]){re.escape(alias_lower)}(?![a-z])", lowered)
            position = match.start() if match else -1
        else:
            position = lowered.find(alias_lower)
        if position >= 0:
            existing = positions.get(canonical)
            if existing is None or position < existing[0]:
                positions[canonical] = (position, canonical)
    if not positions and ("关西" in text or "kansai" in lowered):
        return ["Osaka", "Kyoto"]
    ordered = [item[1] for item in sorted(positions.values(), key=lambda pair: pair[0])]
    if ordered:
        return ordered
    # Unknown destinations: let the provider report "no data" instead of fabricating.
    match = _DESTINATION_HINT_RE.search(text)
    if match:
        name = match.group("name")
        for alias in ("日本", "japan"):
            if name.lower() == alias:
                return []
        if name:
            return [canonical_city(name)]
    return []


def _extract_dates(text: str) -> list[date]:
    dates: list[date] = []
    for match in _DATE_RE.finditer(text):
        try:
            value = date(int(match.group("y")), int(match.group("m")), int(match.group("d")))
        except ValueError:
            continue
        if value not in dates:
            dates.append(value)
    return dates


def _extract_days(text: str) -> int | None:
    without_dates = _DATE_RE.sub(" ", text)
    match = _DAYS_RE.search(without_dates)
    if not match:
        return None
    return _cn_to_int(match.group("days"))


def _extract_travelers(text: str) -> int | None:
    without_dates = _DATE_RE.sub(" ", text)
    # Avoid treating "2人" inside a per-person price phrase as a traveler count? It is still explicit.
    match = _TRAVELERS_RE.search(without_dates)
    if not match:
        return None
    return _cn_to_int(match.group("count"))


def _extract_budget(text: str) -> tuple[Decimal | None, str | None, BudgetBasis | None]:
    match = _BUDGET_WORD_RE.search(text) or _BUDGET_UNIT_RE.search(text)
    amount: Decimal | None = None
    if match:
        try:
            amount = Decimal(match.group("amount").replace(",", ""))
        except InvalidOperation:
            amount = None
    lowered = text.lower()
    currency: str | None = None
    if "日元" in text or "円" in text or "jpy" in lowered:
        currency = "JPY"
    elif "美元" in text or "usd" in lowered or "$" in text:
        currency = "USD"
    elif "欧元" in text or "eur" in lowered:
        currency = "EUR"
    elif "元" in text or "块" in text or "人民币" in text or "cny" in lowered or "rmb" in lowered:
        currency = "CNY"
    basis: BudgetBasis | None = None
    if "人均" in text or "每人" in text or "每位" in text or "/人" in text or "/位" in text:
        basis = BudgetBasis.PER_PERSON
    elif "per person" in lowered or "per-person" in lowered or "pp" in lowered:
        basis = BudgetBasis.PER_PERSON
    elif "总预算" in text or "总共" in text or "一共" in text or "总计" in text or "合计" in text:
        basis = BudgetBasis.TOTAL
    elif "total" in lowered or "whole group" in lowered:
        basis = BudgetBasis.TOTAL
    return amount, currency, basis


def _normalize_interest(token: str) -> str:
    cleaned = token.strip(" \t，,。.、和及与")
    lowered = cleaned.lower()
    for aliases, canonical in _INTEREST_ALIASES:
        for alias in aliases:
            if alias in lowered:
                return canonical
    noise_markers = (
        "relaxed",
        "pace",
        "chill",
        "packed",
        "intensive",
        "希望",
        "行程",
        "预算",
        "要求",
        "出发",
        "返回",
    )
    if any(marker in lowered for marker in noise_markers):
        return ""
    if not cleaned or len(cleaned) > 12 or " " in cleaned:
        return ""
    return cleaned


def _extract_interests(text: str) -> list[str]:
    match = _INTEREST_RE.search(text)
    body = ""
    if match:
        body = match.group("body")
        # Stop at a clause that starts a new requirement preference.
        body = re.split(r"[，,]\s*(?:希望|要求|并且|同时|预算|日期|行程)", body)[0]
    interests: list[str] = []
    if body:
        parts = re.split(r"[、，,/]|以及|和|及|\band\b|&", body)
        for part in parts:
            normalized = _normalize_interest(part)
            if normalized and normalized not in interests:
                interests.append(normalized)
    if not interests:
        lowered = text.lower()
        for aliases, canonical in _INTEREST_ALIASES:
            if any(alias in lowered for alias in aliases):
                if canonical not in interests:
                    interests.append(canonical)
    return interests


def _extract_pace(text: str) -> TravelPace | None:
    lowered = text.lower()
    relaxed_markers = ("轻松", "不要太赶", "不要太满", "不赶", "悠闲", "慢节奏", "放松", "relaxed", "chill", "leisurely")
    intensive_markers = ("紧凑", "特种兵", "高强度", "intensive", "packed", "fast-paced")
    relaxed = any(marker in lowered for marker in relaxed_markers)
    intensive = any(marker in lowered for marker in intensive_markers)
    if relaxed and not intensive:
        return TravelPace.RELAXED
    if intensive and not relaxed:
        return TravelPace.INTENSIVE
    return None


def _extract_origin(text: str) -> str | None:
    for pattern in (_ORIGIN_RE, _ORIGIN_LABEL_RE, _ORIGIN_EN_RE):
        match = pattern.search(text)
        if match:
            return match.group("origin").strip()
    return None


def _extract_requirements(text: str) -> list[str]:
    match = _REQUIREMENT_RE.search(text)
    if not match:
        return []
    body = match.group("body").strip().rstrip("。.")
    parts = [part.strip(" ，,") for part in re.split(r"[；;]", body) if part.strip(" ，,")]
    return parts


def _extract_transport_preferences(text: str) -> list[str]:
    lowered = text.lower()
    mapping = [
        (("地铁", "metro", "subway"), "地铁"),
        (("公交", "bus"), "公交"),
        (("步行", "walk"), "步行"),
        (("自驾", "租车", "drive", "rental"), "自驾"),
        (("出租车", "打车", "taxi"), "出租车"),
        (("火车", "rail", "train"), "火车"),
    ]
    return [label for markers, label in mapping if any(marker in lowered for marker in markers)]


def _extract_accommodation_preferences(text: str) -> list[str]:
    lowered = text.lower()
    mapping = [
        (("酒店", "hotel"), "酒店"),
        (("民宿", "airbnb", "guesthouse"), "民宿"),
        (("青旅", "hostel"), "青旅"),
    ]
    return [label for markers, label in mapping if any(marker in lowered for marker in markers)]


def parse_request_heuristic(text: str) -> TravelRequestDraft:
    """Extract a TravelRequestDraft from text using deterministic rules."""
    text = text or ""
    cities = _extract_cities(text)
    dates = _extract_dates(text)
    days = _extract_days(text)
    start_date = dates[0] if dates else None
    end_date = dates[1] if len(dates) >= 2 else None
    if start_date is not None and end_date is None and days:
        end_date = start_date + timedelta(days=max(1, days) - 1)
    amount, currency, basis = _extract_budget(text)
    interests = _extract_interests(text)
    requirements = _extract_requirements(text)
    return TravelRequestDraft(
        origin=_extract_origin(text),
        destinations=cities or None,
        start_date=start_date,
        end_date=end_date,
        travelers=_extract_travelers(text),
        total_budget=amount,
        currency=currency,
        budget_basis=basis,
        interests=interests or None,
        travel_pace=_extract_pace(text),
        transport_preferences=_extract_transport_preferences(text) or None,
        accommodation_preferences=_extract_accommodation_preferences(text) or None,
        requirements=requirements or None,
    )
