"""诊断信息导出（用户按 HA「下载诊断信息」即可拿到全量数据）。"""
from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant


def _mask(mobile: str | None) -> str:
    if not mobile or len(mobile) < 7:
        return mobile or ""
    return f"{mobile[:3]}****{mobile[-4:]}"


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    return {
        "entry": {
            "title": entry.title,
            "data": {
                "mobile": _mask(entry.data.get("mobile")),
                "has_token": bool(entry.data.get("access_token")),
                "token_expires_at": entry.data.get("token_expires"),
                "device_id": entry.data.get("device_id"),
            },
            "options": dict(entry.options),
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "updated_at": coordinator.data.get("updated_at") if coordinator.data else None,
            "data": coordinator.data,
        },
    }
