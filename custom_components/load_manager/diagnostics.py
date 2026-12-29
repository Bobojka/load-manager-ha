"""Діагностика. Паролів тут немає: MQTT налаштовує інтеграція MQTT."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from .hub import LoadManagerEntry


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: LoadManagerEntry) -> dict:
    hub = entry.runtime_data
    return {
        "online": hub.online,
        "config": hub.config,
        "config_ack": hub.ack,
        "status": hub.status,
        "signals": hub.signals(),
        "problems": hub.problems,
        "events": list(hub.events)[-100:],
        "last_outage": hub.last_outage,
    }
