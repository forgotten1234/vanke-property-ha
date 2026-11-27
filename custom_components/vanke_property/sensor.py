"""只读传感器：账号 / 房产 / 车位 / 每类费用的本期金额、面积用量、单价、折扣与逐月记录。

任何时刻都不发起支付，只读取账单数据。
"""
from __future__ import annotations

import logging
from typing import Any, Callable

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .billing import QUANTITY_LABEL
from .const import BILL_CATEGORIES, DOMAIN, NAME
from .coordinator import VankeCoordinator

_LOGGER = logging.getLogger(__name__)

ValueFn = Callable[[dict[str, Any]], Any]
AttrsFn = Callable[[dict[str, Any]], dict[str, Any]]

CATEGORY_ICON = {
    "property": "mdi:home-city",
    "water": "mdi:water",
    "sewage": "mdi:water-pump",
    "electricity": "mdi:flash",
    "gas": "mdi:fire",
    "carport": "mdi:car",
    "other": "mdi:receipt-text",
}


def _mask(mobile: str | None) -> str:
    if not mobile or len(mobile) < 7:
        return mobile or ""
    return f"{mobile[:3]}****{mobile[-4:]}"


def _house(data: dict[str, Any], code: str) -> dict[str, Any]:
    for house in data.get("houses", []):
        if house.get("code") == code:
            return house
    return {}


def _carport(data: dict[str, Any], code: str) -> dict[str, Any]:
    for carport in data.get("carports", []):
        if carport.get("parking_code") == code:
            return carport
    return {}


def _cat_slot(house: dict[str, Any], category: str) -> dict[str, Any]:
    return (house.get("categories") or {}).get(category) or {}


def _first_quantity(record: dict[str, Any]) -> float | None:
    """取最新账期的面积/数量；最新账期没有就回溯历史月份。"""
    for month in record.get("months", []) or []:
        for item in month.get("items", []) or []:
            if item.get("quantity") is not None:
                return item["quantity"]
    return None


def _carport_area(data: dict[str, Any], code: str) -> float | None:
    carport = _carport(data, code)
    for item in (carport.get("latest") or {}).get("items", []) or []:
        if item.get("quantity") is not None:
            return item["quantity"]
    quantity = _first_quantity(carport)
    if quantity is not None:
        return quantity
    manual = carport.get("manual_area")
    return float(manual) if manual else None


class VankeSensor(CoordinatorEntity[VankeCoordinator], SensorEntity):
    """通用传感器：值由 value_fn 从 coordinator.data 计算。"""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: VankeCoordinator,
        entry: ConfigEntry,
        *,
        key: str,
        name: str,
        value_fn: ValueFn,
        attrs_fn: AttrsFn | None = None,
        money: bool = True,
        unit: str | None = None,
        icon: str | None = None,
        state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT,
        device_info: DeviceInfo | None = None,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._value_fn = value_fn
        self._attrs_fn = attrs_fn
        self._device_info = device_info
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_name = name
        if icon:
            self._attr_icon = icon
        if money:
            self._attr_device_class = SensorDeviceClass.MONETARY
            self._attr_native_unit_of_measurement = "CNY"
            self._attr_suggested_display_precision = 2
            self._attr_state_class = SensorStateClass.TOTAL
        else:
            self._attr_native_unit_of_measurement = unit
            self._attr_state_class = state_class

    @property
    def device_info(self) -> DeviceInfo:
        if self._device_info is not None:
            return self._device_info
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            name=f"{NAME} {_mask(self.coordinator.client.mobile)}",
            manufacturer=NAME,
            model="住这儿账号",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://www.4009515151.com",
        )

    @property
    def native_value(self) -> Any:
        try:
            value = self._value_fn(self.coordinator.data or {})
        except (KeyError, TypeError, AttributeError):
            return None
        if self.device_class == SensorDeviceClass.MONETARY:
            try:
                return round(float(value or 0), 2)
            except (TypeError, ValueError):
                return None
        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._attrs_fn is None:
            return {}
        try:
            return self._attrs_fn(self.coordinator.data or {})
        except (KeyError, TypeError, AttributeError):
            return {}


# --------------------------------------------------------------------------- 设备信息


def _house_device_info(entry: ConfigEntry, house: dict[str, Any]) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}_{house['code']}")},
        name=house.get("readable_name") or house["code"],
        manufacturer=NAME,
        model="房产",
        via_device=(DOMAIN, entry.entry_id),
        suggested_area=house.get("project_name") or None,
    )


def _carport_device_info(entry: ConfigEntry, carport: dict[str, Any]) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}_{carport['parking_code']}")},
        name=carport.get("parking_name") or carport["parking_code"],
        manufacturer=NAME,
        model="车位",
        via_device=(DOMAIN, entry.entry_id),
        suggested_area=carport.get("project_name") or None,
    )


# --------------------------------------------------------------------------- 属性


def _compact_months(months: list[dict[str, Any]], limit: int | None = None) -> list[dict[str, Any]]:
    """账单月份压缩成属性（去掉冗余字段，避免属性过大）。"""
    out = []
    for month in months[: limit or len(months)]:
        out.append(
            {
                "cycle": month["cycle"],
                "total": month["total"],
                "paid": month["paid"],
                "unpaid": month["unpaid"],
                "items": [
                    {
                        "name": item["name"],
                        "category": item["category"],
                        "amount": item["amount"],
                        "quantity": item["quantity"],
                        "unit_price": item["unit_price"],
                        "discount": item["discount"],
                        "status": item["status"],
                    }
                    for item in month["items"]
                ],
            }
        )
    return out


def _house_attrs(code: str) -> AttrsFn:
    def _fn(data: dict[str, Any]) -> dict[str, Any]:
        house = _house(data, code)
        return {
            "serv_code": code,
            "project_code": house.get("project_code"),
            "project_name": house.get("project_name"),
            "city_name": house.get("city_name"),
            "owner": house.get("owner_cust_name"),
            "identity": house.get("identity"),
            "is_main": house.get("is_main"),
            "unpaid_cycles": house.get("unpaid_cycles"),
            "latest_cycle": (house.get("latest") or {}).get("cycle"),
            "cycle_count": house.get("cycle_count"),
            "orders": [
                {
                    "order_no": order.get("main_order_no"),
                    "amount": order.get("pay_amount"),
                    "status": order.get("status"),
                }
                for order in house.get("orders", [])
            ],
            "unpaid_items": house.get("bill_list", []),
            "updated_at": data.get("updated_at"),
        }

    return _fn


def _category_attrs(code: str, category: str) -> AttrsFn:
    def _fn(data: dict[str, Any]) -> dict[str, Any]:
        house = _house(data, code)
        slot = _cat_slot(house, category)
        return {
            "账单名称": slot.get("names", []),
            "本期账期": slot.get("cycle"),
            "本期金额": slot.get("amount"),
            "未缴金额": slot.get("unpaid"),
            "累计金额": slot.get("total_all"),
            "计费面积或用量": slot.get("quantity"),
            "单价": slot.get("unit_price"),
            "折扣及调整": slot.get("discount"),
            "阶梯计费": slot.get("tiered"),
            "明细": slot.get("items", []),
            "月度记录": slot.get("months", []),
        }

    return _fn


# --------------------------------------------------------------------------- 构建


def _account_entities(
    coordinator: VankeCoordinator, entry: ConfigEntry
) -> list[VankeSensor]:
    def _attrs(data: dict[str, Any]) -> dict[str, Any]:
        user = data.get("user", {}) or {}
        return {
            "mobile": _mask(data.get("mobile")),
            "user_id": user.get("id"),
            "nickname": user.get("nickname"),
            "main_project_code": user.get("mainProjectCode"),
            "house_count": len(data.get("houses", [])),
            "carport_count": len(data.get("carports", [])),
            "houses": [
                {
                    "code": house.get("code"),
                    "name": house.get("readable_name"),
                    "total_charge": house.get("total_charge"),
                    "payable": house.get("payable"),
                    "balance": house.get("balance"),
                }
                for house in data.get("houses", [])
            ],
            "prepay_account": data.get("prepay", {}),
            "prepay_bills": data.get("prepay_bills", {}),
            "updated_at": data.get("updated_at"),
        }

    return [
        VankeSensor(
            coordinator, entry,
            key="account_unpaid_total", name="全部欠费合计",
            value_fn=lambda d: d.get("total_unpaid", 0.0),
            attrs_fn=_attrs,
        ),
        VankeSensor(
            coordinator, entry,
            key="account_payable_total", name="全部可缴合计",
            value_fn=lambda d: d.get("total_payable", 0.0),
        ),
        VankeSensor(
            coordinator, entry,
            key="account_balance_total", name="预存余额合计",
            value_fn=lambda d: d.get("total_balance", 0.0),
        ),
        VankeSensor(
            coordinator, entry,
            key="account_carport_unpaid", name="车位欠费合计",
            value_fn=lambda d: d.get("total_carport_unpaid", 0.0),
        ),
    ]


def _detail_entities(
    coordinator: VankeCoordinator,
    entry: ConfigEntry,
    *,
    kind: str,
    code: str,
    categories: dict[str, dict[str, Any]],
    dev: DeviceInfo,
    fetcher: Callable[[dict[str, Any], str], dict[str, Any]],
    prefix: str,
    include_unpaid: bool,
) -> list[VankeSensor]:
    """为一套房产/车位生成「每类费用 × 面积用量/单价/折扣/金额」实体。"""
    entities: list[VankeSensor] = []
    for category, slot in categories.items():
        label = BILL_CATEGORIES.get(category, BILL_CATEGORIES["other"])[0]
        icon = CATEGORY_ICON.get(category, "mdi:receipt-text")
        qty_label, qty_unit = QUANTITY_LABEL.get(category, QUANTITY_LABEL["other"])
        cat_attrs = _category_attrs(code, category)

        def get(d: dict[str, Any], key: str, default: Any = None, cat=category) -> Any:
            return _cat_slot(fetcher(d, code), cat).get(key, default)

        if include_unpaid:
            entities.append(
                VankeSensor(
                    coordinator, entry,
                    key=f"{prefix}_cat_{category}", name=f"{label}欠费",
                    value_fn=lambda d, g=get: g(d, "unpaid", 0.0),
                    attrs_fn=cat_attrs, icon=icon, device_info=dev,
                )
            )

        entities.append(
            VankeSensor(
                coordinator, entry,
                key=f"{prefix}_amount_{category}", name=f"{label}本期金额",
                value_fn=lambda d, g=get: g(d, "amount", 0.0),
                attrs_fn=cat_attrs, icon=icon, device_info=dev,
            )
        )
        entities.append(
            VankeSensor(
                coordinator, entry,
                key=f"{prefix}_qty_{category}", name=f"{label}{qty_label}",
                value_fn=lambda d, g=get: g(d, "quantity"),
                attrs_fn=lambda d, g=get: {
                    "账期": g(d, "cycle"),
                    "单价": g(d, "unit_price"),
                    "金额": g(d, "amount"),
                    "折扣及调整": g(d, "discount"),
                },
                money=False, unit=qty_unit or None, icon=icon,
                state_class=SensorStateClass.MEASUREMENT, device_info=dev,
            )
        )
        price_unit = f"元/{qty_unit}" if qty_unit else "元"
        entities.append(
            VankeSensor(
                coordinator, entry,
                key=f"{prefix}_price_{category}", name=f"{label}单价",
                value_fn=lambda d, g=get: g(d, "unit_price"),
                attrs_fn=lambda d, g=get: {
                    "账期": g(d, "cycle"),
                    "计价单位": price_unit,
                    "阶梯计费": g(d, "tiered"),
                    "说明": "多项阶梯价时不显示单一单价，见明细"
                    if g(d, "tiered")
                    else None,
                },
                money=False, unit=price_unit, icon="mdi:cash",
                state_class=SensorStateClass.MEASUREMENT, device_info=dev,
            )
        )
        entities.append(
            VankeSensor(
                coordinator, entry,
                key=f"{prefix}_discount_{category}", name=f"{label}折扣及调整",
                value_fn=lambda d, g=get: g(d, "discount", 0.0),
                attrs_fn=lambda d, g=get: {
                    "账期": g(d, "cycle"),
                    "说明": "负数为减免金额",
                },
                icon="mdi:ticket-percent", device_info=dev,
            )
        )
    return entities


def _house_entities(
    coordinator: VankeCoordinator, entry: ConfigEntry, house: dict[str, Any]
) -> list[VankeSensor]:
    dev = _house_device_info(entry, house)
    code = house["code"]
    common = _house_attrs(code)
    latest = house.get("latest") or {}

    entities = [
        VankeSensor(
            coordinator, entry,
            key=f"{code}_unpaid_total", name="应缴总额",
            value_fn=lambda d, c=code: _house(d, c).get("total_charge", 0.0),
            attrs_fn=common, device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"{code}_payable", name="可缴金额",
            value_fn=lambda d, c=code: _house(d, c).get("payable", 0.0),
            attrs_fn=lambda d: {"updated_at": d.get("updated_at")}, device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"{code}_frozen", name="冻结金额",
            value_fn=lambda d, c=code: _house(d, c).get("frozen", 0.0),
            device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"{code}_balance", name="预存余额",
            value_fn=lambda d, c=code: _house(d, c).get("balance", 0.0),
            device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"{code}_unpaid_cycles", name="欠费账期数",
            value_fn=lambda d, c=code: _house(d, c).get("unpaid_cycles", 0),
            attrs_fn=lambda d, c=code: {
                "unpaid_cycles": sorted(
                    m["cycle"] for m in _house(d, c).get("months", []) if m.get("unpaid", 0) > 0
                )
            },
            money=False, unit="期", device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"{code}_year_charge", name="本年应缴",
            value_fn=lambda d, c=code: (_house(d, c).get("history") or {}).get("charge_year", 0.0),
            attrs_fn=lambda d, c=code: {
                "year": (_house(d, c).get("history") or {}).get("year"),
                "paid": (_house(d, c).get("history") or {}).get("paid_year"),
            },
            device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"{code}_year_paid", name="本年已缴",
            value_fn=lambda d, c=code: (_house(d, c).get("history") or {}).get("paid_year", 0.0),
            device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"{code}_latest_cycle", name="本期账期",
            value_fn=lambda d, c=code: (_house(d, c).get("latest") or {}).get("cycle") or None,
            attrs_fn=lambda d, c=code: {
                "本期合计": (_house(d, c).get("latest") or {}).get("total"),
                "本期未缴": (_house(d, c).get("latest") or {}).get("unpaid"),
                "账期数": _house(d, c).get("cycle_count"),
            },
            money=False, state_class=None, device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"{code}_latest_total", name="本期账单合计",
            value_fn=lambda d, c=code: (_house(d, c).get("latest") or {}).get("total", 0.0),
            attrs_fn=lambda d, c=code: {
                "账期": (_house(d, c).get("latest") or {}).get("cycle"),
                "明细": (_house(d, c).get("latest") or {}).get("items", []),
            },
            device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"{code}_history", name="历史账单",
            value_fn=lambda d, c=code: _house(d, c).get("cycle_count", 0),
            attrs_fn=lambda d, c=code: {
                "账期数": _house(d, c).get("cycle_count"),
                "月份": _compact_months(_house(d, c).get("months", [])),
            },
            money=False, unit="个月", state_class=None, device_info=dev,
        ),
    ]

    entities.extend(
        _detail_entities(
            coordinator, entry,
            kind="house", code=code,
            categories=house.get("categories", {}), dev=dev,
            fetcher=_house, prefix=code, include_unpaid=True,
        )
    )
    _ = latest
    return entities


def _carport_entities(
    coordinator: VankeCoordinator, entry: ConfigEntry, carport: dict[str, Any]
) -> list[VankeSensor]:
    dev = _carport_device_info(entry, carport)
    code = carport["parking_code"]
    entities = [
        VankeSensor(
            coordinator, entry,
            key=f"car_{code}_unpaid_total", name="车位欠费",
            value_fn=lambda d, c=code: _carport(d, c).get("total_charge", 0.0),
            attrs_fn=lambda d, c=code: {
                "parking_code": c,
                "project_code": _carport(d, c).get("project_code"),
                "is_auto_pay": _carport(d, c).get("is_auto_pay"),
                "接口可用": _carport(d, c).get("supported", False),
                "说明": _carport(d, c).get("note"),
                "本期账期": (_carport(d, c).get("latest") or {}).get("cycle"),
                "月份": _compact_months(_carport(d, c).get("months", [])),
            },
            device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"car_{code}_latest_total", name="车位本期合计",
            value_fn=lambda d, c=code: (_carport(d, c).get("latest") or {}).get("total", 0.0),
            attrs_fn=lambda d, c=code: {
                "账期": (_carport(d, c).get("latest") or {}).get("cycle"),
                "明细": (_carport(d, c).get("latest") or {}).get("items", []),
            },
            device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"car_{code}_latest_cycle", name="车位本期账期",
            value_fn=lambda d, c=code: (_carport(d, c).get("latest") or {}).get("cycle") or None,
            attrs_fn=lambda d, c=code: {
                "本期合计": (_carport(d, c).get("latest") or {}).get("total"),
                "本期未缴": (_carport(d, c).get("latest") or {}).get("unpaid"),
                "账期数": _carport(d, c).get("cycle_count"),
            },
            money=False, state_class=None, device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"car_{code}_history", name="车位历史账单",
            value_fn=lambda d, c=code: _carport(d, c).get("cycle_count", 0),
            attrs_fn=lambda d, c=code: {
                "账期数": _carport(d, c).get("cycle_count"),
                "月份": _compact_months(_carport(d, c).get("months", [])),
                "接口可用": _carport(d, c).get("supported", False),
                "说明": _carport(d, c).get("note"),
            },
            money=False, unit="个月", state_class=None, device_info=dev,
        ),
        VankeSensor(
            coordinator, entry,
            key=f"car_{code}_area", name="车位面积",
            value_fn=lambda d, c=code: _carport_area(d, c),
            attrs_fn=lambda d, c=code: {
                "账期": (_carport(d, c).get("latest") or {}).get("cycle"),
                "单价": next(
                    (
                        i["unit_price"]
                        for i in (_carport(d, c).get("latest") or {}).get("items", [])
                        if i["unit_price"] is not None
                    ),
                    None,
                ),
                "说明": _carport(d, c).get("note")
                or "车位账单接口未返回五要素，面积为空",
                "来源": "账单五要素"
                if (_carport(d, c).get("latest") or {}).get("items")
                else ("手动填写（选项里的「车位面积」）" if _carport(d, c).get("manual_area") else "无"),
            },
            money=False, unit="㎡", icon="mdi:car",
            state_class=SensorStateClass.MEASUREMENT, device_info=dev,
        ),
    ]
    entities.extend(
        _detail_entities(
            coordinator, entry,
            kind="carport", code=code,
            categories=carport.get("categories", {}), dev=dev,
            fetcher=_carport, prefix=f"car_{code}", include_unpaid=False,
        )
    )
    return entities


# --------------------------------------------------------------------------- 平台


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: VankeCoordinator = entry.runtime_data
    created: set[str] = set()

    entities: list[VankeSensor] = []
    for entity in _account_entities(coordinator, entry):
        created.add(entity.unique_id)
        entities.append(entity)
    for house in coordinator.data.get("houses", []):
        for entity in _house_entities(coordinator, entry, house):
            if entity.unique_id in created:
                continue
            created.add(entity.unique_id)
            entities.append(entity)
    for carport in coordinator.data.get("carports", []):
        for entity in _carport_entities(coordinator, entry, carport):
            if entity.unique_id in created:
                continue
            created.add(entity.unique_id)
            entities.append(entity)

    async_add_entities(entities)

    @callback
    def _add_new_entities() -> None:
        """新房产 / 新费用类别出现时补建实体。"""
        new_entities: list[VankeSensor] = []
        for house in coordinator.data.get("houses", []):
            for entity in _house_entities(coordinator, entry, house):
                if entity.unique_id in created:
                    continue
                created.add(entity.unique_id)
                new_entities.append(entity)
        for carport in coordinator.data.get("carports", []):
            for entity in _carport_entities(coordinator, entry, carport):
                if entity.unique_id in created:
                    continue
                created.add(entity.unique_id)
                new_entities.append(entity)
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_add_new_entities))
