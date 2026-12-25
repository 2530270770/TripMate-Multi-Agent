"""Synthetic fixture catalog for the mock travel-data provider.

All rows are demo fixtures (data_origin=MOCK). They are NOT live provider data:
prices, hours, ratings, coordinates, and descriptions are synthetic or
approximate and must be labelled as mock wherever displayed.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from app.models.travel import DataOrigin, Place

MOCK_SOURCE_NAME = "TripMate mock fixture catalog (synthetic, not live data)"
MOCK_WEATHER_SOURCE = "TripMate mock weather generator (synthetic, not a forecast)"
MOCK_ROUTE_SOURCE = "TripMate mock route estimator (straight-line approximation)"
MOCK_INFO_SOURCE = "TripMate mock destination info (synthetic)"
MOCK_CURRENCY = "CNY"

# city -> list of (id, name, tags, duration_min, cost_cny, opening_hours, rating, lat, lon)
_ATTRACTIONS: dict[str, list[tuple]] = {
    "Osaka": [
        ("osaka_castle", "大阪城", ["历史", "建筑"], 90, 60, "09:00-17:00", 4.6, 34.6873, 135.5259),
        ("usj", "日本环球影城", ["动漫", "亲子", "主题公园"], 210, 450, "09:00-20:00", 4.7, 34.6654, 135.4323),
        ("dotonbori", "道顿堀", ["美食", "夜景", "购物"], 90, 0, None, 4.5, 34.6687, 135.5013),
        ("osaka_aquarium", "海游馆", ["亲子", "自然"], 150, 120, "10:00-20:00", 4.5, 34.6545, 135.4290),
        ("expo_park", "万博纪念公园", ["自然", "亲子"], 120, 0, "09:30-17:00", 4.4, 34.8100, 135.5310),
        ("shinsekai", "新世界", ["历史", "美食"], 60, 0, None, 4.3, 34.6524, 135.5063),
    ],
    "Kyoto": [
        ("kiyomizu", "清水寺", ["历史", "建筑"], 90, 40, "06:00-18:00", 4.7, 34.9949, 135.7850),
        ("fushimi_inari", "伏见稻荷大社", ["历史", "自然"], 90, 0, None, 4.8, 34.9671, 135.7727),
        ("arashiyama", "岚山竹林", ["自然", "历史"], 90, 0, None, 4.6, 35.0170, 135.6713),
        ("kinkakuji", "金阁寺", ["历史", "建筑"], 60, 50, "09:00-17:00", 4.7, 35.0394, 135.7292),
        ("nishiki_market", "锦市场", ["美食", "购物"], 60, 0, "09:00-18:00", 4.4, 35.0050, 135.7649),
        ("gion", "祇园", ["历史", "夜景"], 60, 0, None, 4.5, 35.0037, 135.7750),
    ],
    "Tokyo": [
        ("sensoji", "浅草寺", ["历史", "建筑"], 60, 0, None, 4.6, 35.7148, 139.7967),
        ("skytree", "东京晴空塔", ["夜景", "建筑", "购物"], 90, 150, "08:00-22:00", 4.5, 35.7101, 139.8107),
        ("akihabara", "秋叶原", ["动漫", "购物", "夜景"], 90, 0, None, 4.5, 35.6984, 139.7731),
        ("meiji_jingu", "明治神宫", ["历史", "自然"], 60, 0, None, 4.5, 35.6764, 139.6993),
        ("teamlab_planets", "teamLab Planets", ["动漫", "建筑", "亲子"], 90, 220, "09:00-22:00", 4.6, 35.6491, 139.7897),
        ("shinjuku_gyoen", "新宿御苑", ["自然"], 60, 50, "09:00-17:30", 4.4, 35.6852, 139.7100),
    ],
    "Beijing": [
        ("forbidden_city", "故宫博物院", ["历史", "建筑"], 180, 60, "08:30-17:00", 4.8, 39.9163, 116.3972),
        ("great_wall", "八达岭长城", ["历史", "自然"], 180, 40, "07:30-17:00", 4.7, 40.3597, 116.0200),
        ("summer_palace", "颐和园", ["历史", "自然"], 120, 30, "06:30-18:00", 4.7, 39.9999, 116.2755),
        ("temple_of_heaven", "天坛公园", ["历史", "建筑"], 90, 15, "06:00-22:00", 4.6, 39.8822, 116.4066),
        ("nanluoguxiang", "南锣鼓巷", ["美食", "历史"], 90, 0, None, 4.3, 39.9375, 116.4032),
        ("art_zone_798", "798艺术区", ["建筑", "购物"], 90, 0, None, 4.4, 39.9841, 116.4954),
    ],
    "Shanghai": [
        ("the_bund", "外滩", ["夜景", "建筑"], 60, 0, None, 4.7, 31.2400, 121.4900),
        ("yu_garden", "豫园", ["历史", "建筑"], 90, 40, "09:00-16:30", 4.5, 31.2272, 121.4921),
        ("shanghai_disney", "上海迪士尼乐园", ["亲子", "动漫", "主题公园"], 210, 475, "08:30-20:30", 4.7, 31.1443, 121.6570),
        ("shanghai_museum", "上海博物馆", ["历史", "建筑"], 120, 0, "09:00-17:00", 4.7, 31.2283, 121.4752),
        ("wukang_road", "武康路", ["建筑", "购物"], 90, 0, None, 4.4, 31.2050, 121.4380),
        ("zhujiajiao", "朱家角古镇", ["历史", "美食"], 150, 0, None, 4.4, 31.1080, 121.0560),
    ],
}

# city -> list of (id, name, tags, cost_cny_per_person, opening_hours, rating, lat, lon)
_RESTAURANTS: dict[str, list[tuple]] = {
    "Osaka": [
        ("osaka_ichiran", "一兰拉面 道顿堀店", ["美食", "拉面"], 60, "10:00-22:00", 4.3, 34.6687, 135.5008),
        ("osaka_kanidoraku", "蟹道乐 道顿堀本店", ["美食", "海鲜"], 300, "11:00-22:00", 4.5, 34.6685, 135.5015),
        ("osaka_kuromon", "黑门市场小吃街", ["美食", "市场", "小吃"], 80, "09:00-18:00", 4.2, 34.6655, 135.5060),
        ("osaka_hokkyokusei", "北极星蛋包饭", ["美食", "亲子"], 70, "11:00-21:00", 4.4, 34.6698, 135.4990),
    ],
    "Kyoto": [
        ("kyoto_hanamikoji", "京料理 花见小路", ["美食", "本地菜"], 200, "11:30-22:00", 4.5, 35.0037, 135.7755),
        ("kyoto_nishiki_food", "锦市场小吃", ["美食", "小吃"], 60, "09:00-18:00", 4.3, 35.0050, 135.7649),
        ("kyoto_matcha", "抹茶甜品 茶寮", ["美食", "甜品"], 50, "10:00-19:00", 4.4, 35.0045, 135.7680),
        ("kyoto_ramen", "京都拉面小路", ["美食", "拉面"], 70, "11:00-22:00", 4.2, 34.9858, 135.7588),
    ],
    "Tokyo": [
        ("tokyo_ichiran", "一兰拉面 新宿店", ["美食", "拉面"], 60, "10:00-23:00", 4.3, 35.6938, 139.7040),
        ("tokyo_tsukiji", "筑地寿司 市场店", ["美食", "海鲜"], 150, "10:00-22:00", 4.4, 35.6654, 139.7707),
        ("tokyo_maid_cafe", "秋叶原女仆咖啡厅", ["美食", "动漫"], 100, "11:00-22:00", 4.1, 35.6984, 139.7731),
        ("tokyo_ramen_street", "东京站拉面街", ["美食", "拉面"], 70, "09:00-22:30", 4.2, 35.6812, 139.7671),
    ],
    "Beijing": [
        ("beijing_sijiminfu", "四季民福烤鸭店", ["美食", "本地菜"], 150, "11:00-22:00", 4.6, 39.9163, 116.4100),
        ("beijing_yaojime", "姚记炒肝店", ["美食", "小吃"], 40, "06:30-22:00", 4.2, 39.9400, 116.4000),
        ("beijing_huguosi", "护国寺小吃", ["美食", "小吃"], 35, "06:00-21:30", 4.2, 39.9339, 116.3735),
        ("beijing_zhajiang", "老北京炸酱面馆", ["美食", "本地菜"], 60, "10:30-22:00", 4.3, 39.9280, 116.4010),
    ],
    "Shanghai": [
        ("shanghai_nanxiang", "南翔馒头店", ["美食", "小吃"], 50, "10:00-21:00", 4.3, 31.2272, 121.4921),
        ("shanghai_laozhengxing", "老正兴菜馆", ["美食", "本地菜"], 150, "11:00-21:00", 4.4, 31.2350, 121.4800),
        ("shanghai_yang", "小杨生煎", ["美食", "小吃"], 40, "07:00-22:00", 4.3, 31.2300, 121.4800),
        ("shanghai_laofandian", "上海老饭店", ["美食", "本地菜"], 180, "11:00-21:30", 4.4, 31.2272, 121.4921),
    ],
}

_CITY_COORDS: dict[str, tuple[float, float]] = {
    "Osaka": (34.6937, 135.5023),
    "Kyoto": (35.0116, 135.7681),
    "Tokyo": (35.6762, 139.6503),
    "Beijing": (39.9042, 116.4074),
    "Shanghai": (31.2304, 121.4737),
}


def build_catalog(retrieved_at: datetime | None = None) -> list[Place]:
    """Build the immutable mock place catalog with provenance metadata."""
    retrieved = retrieved_at or datetime.now(timezone.utc)
    places: list[Place] = []
    for city, rows in _ATTRACTIONS.items():
        for pid, name, tags, duration, cost, hours, rating, lat, lon in rows:
            places.append(
                Place(
                    place_id=pid,
                    name=name,
                    city=city,
                    category="attraction",
                    address=None,
                    latitude=lat,
                    longitude=lon,
                    description=f"{name} 是 TripMate 演示用的 Mock 景点条目，描述、时长和费用均为合成数据。",
                    tags=list(tags),
                    estimated_visit_duration_minutes=duration,
                    estimated_cost=Decimal(cost),
                    currency=MOCK_CURRENCY,
                    opening_hours=hours,
                    rating=rating,
                    source_name=MOCK_SOURCE_NAME,
                    source_url=None,
                    retrieved_at=retrieved,
                    data_origin=DataOrigin.MOCK,
                )
            )
    for city, rows in _RESTAURANTS.items():
        for pid, name, tags, cost, hours, rating, lat, lon in rows:
            places.append(
                Place(
                    place_id=pid,
                    name=name,
                    city=city,
                    category="restaurant",
                    address=None,
                    latitude=lat,
                    longitude=lon,
                    description=f"{name} 是 TripMate 演示用的 Mock 餐厅条目，价格和评分为合成数据。",
                    tags=list(tags),
                    estimated_visit_duration_minutes=60,
                    estimated_cost=Decimal(cost),
                    currency=MOCK_CURRENCY,
                    opening_hours=hours,
                    rating=rating,
                    source_name=MOCK_SOURCE_NAME,
                    source_url=None,
                    retrieved_at=retrieved,
                    data_origin=DataOrigin.MOCK,
                )
            )
    return places


def city_coordinates(city: str) -> tuple[float, float] | None:
    return _CITY_COORDS.get(city)


__all__ = ["build_catalog", "city_coordinates"]
