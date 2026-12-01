"""万科物业（住这儿）集成入口 —— 只做数据采集，不含任何支付动作。"""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntry

from .api import VankeClient
from .const import (
    CONF_DEVICE_ID,
    CONF_EXCLUDE_CARPORTS,
    CONF_HISTORY_MONTHS,
    CONF_MOBILE,
    CONF_PARKING_AREA,
    CONF_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_TOKEN_EXPIRES,
    CONF_TRACK_CARPORT,
    DEFAULT_EXCLUDE_CARPORTS,
    DEFAULT_HISTORY_MONTHS,
    DEFAULT_PARKING_AREA,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .coordinator import VankeCoordinator
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]

type VankeConfigEntry = ConfigEntry[VankeCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: VankeConfigEntry) -> bool:
    session = async_get_clientsession(hass)
    client = VankeClient(
        session,
        entry.data[CONF_MOBILE],
        access_token=entry.data.get(CONF_TOKEN),
        refresh_token=entry.data.get(CONF_REFRESH_TOKEN),
        device_id=entry.data.get(CONF_DEVICE_ID),
        token_expires_at=float(entry.data.get(CONF_TOKEN_EXPIRES) or 0),
    )

    coordinator = VankeCoordinator(
        hass,
        client,
        scan_interval=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        track_carport=entry.options.get(CONF_TRACK_CARPORT, True),
        history_months=entry.options.get(CONF_HISTORY_MONTHS, DEFAULT_HISTORY_MONTHS),
        parking_area=entry.options.get(CONF_PARKING_AREA, DEFAULT_PARKING_AREA),
        exclude_carports=entry.options.get(
            CONF_EXCLUDE_CARPORTS, DEFAULT_EXCLUDE_CARPORTS
        ),
        name=f"{DOMAIN}-{entry.entry_id[:6]}",
    )
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    entries_store: dict = hass.data.setdefault(DOMAIN, {})
    entries_store[entry.entry_id] = {"options": dict(entry.options)}

    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_register_services(hass)

    _persist_token(hass, entry, client)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: VankeConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unloaded


async def _async_entry_updated(hass: HomeAssistant, entry: VankeConfigEntry) -> None:
    """options 真正变化时才 reload，避免 token 回写触发无限重载。"""
    store = hass.data.get(DOMAIN, {}).setdefault(entry.entry_id, {})
    if store.get("options") != dict(entry.options):
        store["options"] = dict(entry.options)
        await hass.config_entries.async_reload(entry.entry_id)


def _persist_token(hass: HomeAssistant, entry: VankeConfigEntry, client: VankeClient) -> None:
    """把刷新得到的 token 写回条目，避免重启后用过期 token。"""
    if not client.access_token or client.access_token == entry.data.get(CONF_TOKEN):
        return
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            CONF_TOKEN: client.access_token,
            CONF_REFRESH_TOKEN: client.refresh_token or entry.data.get(CONF_REFRESH_TOKEN),
            CONF_TOKEN_EXPIRES: client.token_expires_at,
        },
    )


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device_entry: DeviceEntry
) -> bool:
    """允许在界面上删除已经不在账号下的房产 / 车位。"""
    return True
