"""欠费状态二值传感器（便于自动化直接触发）。"""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, NAME
from .coordinator import VankeCoordinator

_LOGGER = logging.getLogger(__name__)


class VankeUnpaidBinarySensor(CoordinatorEntity[VankeCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(
        self,
        coordinator: VankeCoordinator,
        entry: ConfigEntry,
        house: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._house = house
        self._attr_unique_id = f"{entry.entry_id}_{house['code']}_has_unpaid"
        self._attr_name = "存在欠费"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{house['code']}")},
            name=house.get("readable_name") or house["code"],
            manufacturer=NAME,
            model="房产",
            via_device=(DOMAIN, entry.entry_id),
            suggested_area=house.get("project_name") or None,
        )

    def _current(self) -> dict[str, Any]:
        for house in self.coordinator.data.get("houses", []):
            if house["code"] == self._house["code"]:
                return house
        return self._house

    @property
    def is_on(self) -> bool:
        return self._current().get("total_charge", 0.0) > 0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        house = self._current()
        return {
            "total_charge": house.get("total_charge"),
            "payable": house.get("payable"),
            "unpaid_cycles": house.get("unpaid_cycles"),
            "categories": {
                key: round(slot.get("unpaid", 0.0), 2)
                for key, slot in house.get("categories", {}).items()
                if slot.get("unpaid", 0.0) > 0
            },
            "updated_at": self.coordinator.data.get("updated_at"),
        }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: VankeCoordinator = entry.runtime_data
    created: set[str] = set()
    entities: list[BinarySensorEntity] = []
    for house in coordinator.data.get("houses", []):
        sensor = VankeUnpaidBinarySensor(coordinator, entry, house)
        created.add(sensor._attr_unique_id)
        entities.append(sensor)
    async_add_entities(entities)

    @callback
    def _add_new() -> None:
        new_entities = []
        for house in coordinator.data.get("houses", []):
            sensor = VankeUnpaidBinarySensor(coordinator, entry, house)
            if sensor._attr_unique_id in created:
                continue
            created.add(sensor._attr_unique_id)
            new_entities.append(sensor)
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_add_new))
