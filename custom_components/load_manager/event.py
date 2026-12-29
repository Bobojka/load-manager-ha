"""Події: загальна сутність і по одній на пристрій."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DEVICE_EVENTS, SYSTEM_EVENTS
from .entity import LMEntity, add_for_devices, group


class Events(LMEntity, EventEntity):
    needs_controller = False

    def __init__(self, hub, did=None, g=None) -> None:
        super().__init__(hub, "events", "Події", g)
        self.did = did
        self._attr_event_types = DEVICE_EVENTS if did else SYSTEM_EVENTS

    async def async_added_to_hass(self) -> None:
        signal = f"{self.hub.signal}_event"
        self.async_on_remove(async_dispatcher_connect(self.hass, signal, self._event))

    @callback
    def _event(self, data) -> None:
        mine = self.did is None or data.get("device") == self.did
        if mine and data["type"] in self._attr_event_types:
            attrs = {k: v for k, v in data.items() if k not in ("type", "action")}
            self._trigger_event(data["type"], attrs)
            self.async_write_ha_state()


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    hub = entry.runtime_data
    async_add_entities([Events(hub)])
    add_for_devices(hub, async_add_entities, lambda i, d: [Events(hub, i, group(i, d))])
