"""只读服务：手动刷新 + 全量数据导出。"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .coordinator import VankeCoordinator

_LOGGER = logging.getLogger(__name__)

SERVICE_REFRESH = "refresh"
SERVICE_DUMP_ALL = "dump_all"
SERVICE_DUMP_BILLS = "dump_bills"

REFRESH_SCHEMA = vol.Schema({vol.Optional("entry_id"): cv.string})
DUMP_ALL_SCHEMA = vol.Schema({vol.Optional("entry_id"): cv.string})
DUMP_BILLS_SCHEMA = vol.Schema(
    {
        vol.Optional("entry_id"): cv.string,
        vol.Optional("serv_code"): cv.string,
        vol.Optional("start_month"): cv.string,
        vol.Optional("end_month"): cv.string,
        vol.Optional("month"): cv.string,
        vol.Optional("charge_type"): cv.string,
    }
)


def _loaded(hass: HomeAssistant, entry_id: str | None) -> list[tuple[str, VankeCoordinator]]:
    result: list[tuple[str, VankeCoordinator]] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry_id and entry.entry_id != entry_id:
            continue
        if entry.state is not ConfigEntryState.LOADED:
            continue
        coordinator = getattr(entry, "runtime_data", None)
        if coordinator is not None:
            result.append((entry.entry_id, coordinator))
    return result


async def async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_REFRESH):
        return

    async def _handle_refresh(call: ServiceCall) -> None:
        for _, coordinator in _loaded(hass, call.data.get("entry_id")):
            await coordinator.async_request_refresh()

    async def _handle_dump_all(call: ServiceCall) -> dict[str, Any]:
        return {
            "entries": [
                {
                    "entry_id": entry_id,
                    "mobile": coordinator.data.get("mobile"),
                    "data": coordinator.data,
                }
                for entry_id, coordinator in _loaded(hass, call.data.get("entry_id"))
            ]
        }

    async def _handle_dump_bills(call: ServiceCall) -> dict[str, Any]:
        serv_code = call.data.get("serv_code")
        start = call.data.get("start_month")
        end = call.data.get("end_month")
        month = call.data.get("month")
        charge_type = call.data.get("charge_type", "0")
        collected: list[dict[str, Any]] = []
        for _, coordinator in _loaded(hass, call.data.get("entry_id")):
            for house in coordinator.data.get("houses", []):
                if serv_code and house["code"] != serv_code:
                    continue
                item: dict[str, Any] = {
                    "serv_code": house["code"],
                    "name": house.get("readable_name"),
                    "bill_total": house.get("bill_list", []),
                    "balance": house.get("balance"),
                    "latest": house.get("latest"),
                    "months": house.get("months", []),
                    "categories": house.get("categories", {}),
                    "summary": {
                        "total_charge": house.get("total_charge"),
                        "payable": house.get("payable"),
                        "frozen": house.get("frozen"),
                        "unpaid_cycles": house.get("unpaid_cycles"),
                        "cycle_count": house.get("cycle_count"),
                        "charge_year": house.get("history", {}).get("charge_year"),
                        "paid_year": house.get("history", {}).get("paid_year"),
                    },
                }
                if start or end:
                    now = datetime.now()
                    start = start or f"{now.year - 2}01"
                    end = end or now.strftime("%Y%m")
                    # 服务端限制：账期区间不能超过 12 个月
                    months_gap = (int(end[:4]) - int(start[:4])) * 12 + (int(end[4:]) - int(start[4:]))
                    if months_gap < 12:
                        item["period"] = await coordinator.client.async_bill_period(
                            house["project_code"], house["code"], start, end
                        )
                    else:
                        item["period"] = house.get("history", {}).get("raw", {}).get("bill_list", [])
                        item["period_note"] = "区间超过 12 个月，已改用历史账单接口"
                if month:
                    detail_items = await coordinator.client.async_bill_detail(
                        house["project_code"], house["code"], month, charge_type
                    )
                    detailed = []
                    for pay_item in detail_items:
                        rows = await coordinator.client.async_five_records(
                            house["project_code"],
                            pay_item.get("serv_code"),
                            month,
                            pay_item.get("bill_acct_item_id"),
                        )
                        detailed.append({**pay_item, "five_records": rows})
                    item["detail"] = detailed
                collected.append(item)
        return {"houses": collected}

    hass.services.async_register(DOMAIN, SERVICE_REFRESH, _handle_refresh, schema=REFRESH_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_DUMP_ALL, _handle_dump_all, schema=DUMP_ALL_SCHEMA, supports_response=True
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_DUMP_BILLS,
        _handle_dump_bills,
        schema=DUMP_BILLS_SCHEMA,
        supports_response=True,
    )
