"""Пріоритет пристрою."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory

from .entity import LMEntity, add_for_devices, group


class Priority(LMEntity, NumberEntity):
    """Менший вимикається першим."""

    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    needs_controller = False

    def __init__(self, hub, did, g) -> None:
        super().__init__(hub, "priority", "Пріоритет", g)
        self.did = did

    @property
    def native_value(self) -> float:
        return self.hub.devices[self.did].get("priority", 0)

    async def async_set_native_value(self, value: float) -> None:
        from . import async_set_priority

        await async_set_priority(self.hass, self.hub, self.did, int(value))


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    hub = entry.runtime_data
    add_for_devices(hub, async_add_entities, lambda i, d: [Priority(hub, i, group(i, d))])
