"""Режим пристрою та ручне положення SSQ."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory

from .const import MODES
from .entity import LMEntity, add_for_devices, group

BY_NAME = {v: k for k, v in MODES.items()}
FORCED_S = 3600


class Mode(LMEntity, SelectEntity):
    """Примусові режими з цього списку діють годину; інший час — через сервіс."""

    _attr_options = list(MODES.values())

    def __init__(self, hub, did, g) -> None:
        super().__init__(hub, "mode", "Режим", g)
        self.did = did

    @property
    def current_option(self) -> str | None:
        mode = self.hub.status.get("devices", {}).get(self.did, {}).get("mode")
        return MODES.get(mode)

    async def async_select_option(self, option: str) -> None:
        mode = BY_NAME[option]
        span = FORCED_S if mode.startswith("forced") else None
        await self.hub.command("mode", device=self.did, mode=mode, for_s=span)


class Ssq(LMEntity, SelectEntity):
    _attr_options = ["авто", "I", "0", "II"]
    _attr_entity_category = EntityCategory.CONFIG
    needs_controller = False

    @property
    def current_option(self) -> str:
        return self.hub.option("ssq", "авто")

    async def async_select_option(self, option: str) -> None:
        entry = self.hub.entry
        options = {**entry.options, "ssq": option}
        self.hass.config_entries.async_update_entry(entry, options=options)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    hub = entry.runtime_data
    async_add_entities([Ssq(hub, "ssq_manual", "Положення SSQ вручну")])
    add_for_devices(hub, async_add_entities, lambda i, d: [Mode(hub, i, group(i, d))])
