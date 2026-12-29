"""Рядки в журналі HA."""

from __future__ import annotations

from homeassistant.core import Event, HomeAssistant, callback

from .const import DOMAIN


@callback
def async_describe_events(hass: HomeAssistant, async_describe_event) -> None:
    @callback
    def describe(event: Event) -> dict[str, str]:
        name = event.data.get("device_name") or "Load Manager"
        message = event.data.get("message", event.data["type"])
        return {"name": name, "message": message.removeprefix(name).strip(": ")}

    async_describe_event(DOMAIN, f"{DOMAIN}_event", describe)
