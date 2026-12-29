"""Load Manager: розумне керування навантаженням."""

from __future__ import annotations

import probatio as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .backup_store import async_backup
from .const import DOMAIN, PLATFORMS, SUB_DEVICE
from .hub import Hub, LoadManagerEntry
from .llm_api import async_setup_llm

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    _services(hass)
    async_setup_llm(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: LoadManagerEntry) -> bool:
    hub = Hub(hass, entry)
    entry.runtime_data = hub
    await hub.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def _reload(hass: HomeAssistant, entry: LoadManagerEntry) -> None:
    hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: LoadManagerEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await entry.runtime_data.async_stop()
    return ok


def hubs(hass: HomeAssistant) -> list[Hub]:
    return [e.runtime_data for e in hass.config_entries.async_loaded_entries(DOMAIN)]


def _find(hass: HomeAssistant, device_id: str) -> tuple[Hub, str]:
    device = dr.async_get(hass).async_get(device_id)
    keys = {i[1] for i in device.identifiers if i[0] == DOMAIN} if device else set()
    for hub in hubs(hass):
        for did in hub.devices:
            if f"{hub.entry.entry_id}_{did}" in keys:
                return hub, did
    raise ServiceValidationError("Це не пристрій Load Manager")


async def async_set_priority(hass: HomeAssistant, hub: Hub, did: str, value: int) -> None:
    """Пріоритет — частина конфігу, тому спершу копія."""
    try:
        await async_backup(hass, hub.entry)
    except OSError as err:
        raise ServiceValidationError("Не вдалося зробити бекап, зміну скасовано") from err
    for s in hub.entry.subentries.values():
        if s.subentry_type == SUB_DEVICE and s.data["id"] == did:
            data = {**s.data, "priority": int(value)}
            hass.config_entries.async_update_subentry(hub.entry, s, data=data)
            return


@callback
def _services(hass: HomeAssistant) -> None:
    device = {vol.Required("device_id"): cv.string}
    timed = {**device, vol.Optional("duration"): cv.positive_time_period}

    def mode_service(mode: str, default_s: int | None):
        async def handle(call: ServiceCall) -> None:
            hub, did = _find(hass, call.data["device_id"])
            span = call.data.get("duration")
            seconds = span.total_seconds() if span else default_s
            await hub.command("mode", device=did, mode=mode, for_s=seconds)

        return handle

    async def start_now(call: ServiceCall) -> None:
        hub, did = _find(hass, call.data["device_id"])
        await hub.command("start_now", device=did)

    async def reset(call: ServiceCall) -> None:
        hub, did = _find(hass, call.data["device_id"])
        await hub.command("reset_learning", device=did)

    async def priority(call: ServiceCall) -> None:
        hub, did = _find(hass, call.data["device_id"])
        await async_set_priority(hass, hub, did, call.data["value"])

    async def level(call: ServiceCall) -> None:
        for hub in hubs(hass):
            await hub.command("shed_level", level=call.data["level"])

    async def restore_all(call: ServiceCall) -> None:
        for hub in hubs(hass):
            await hub.command("restore_all")

    async def backup(call: ServiceCall) -> dict:
        return {"files": [await async_backup(hass, h.entry) for h in hubs(hass)]}

    async def summary(call: ServiceCall) -> dict:
        return {"summary": " ".join(h.summary() for h in hubs(hass))}

    async def check(call: ServiceCall) -> None:
        hub, did = _find(hass, call.data["device_id"])
        await hub.check_resume(did, call.data["pause"].total_seconds())

    add = lambda name, handler, fields, **kw: hass.services.async_register(
        DOMAIN, name, handler, vol.Schema(fields), **kw
    )
    add("force_on", mode_service("forced_on", 3600), timed)
    add("force_off", mode_service("forced_off", 3600), timed)
    add("cancel", mode_service("auto", None), device)
    add("defer_until_grid", mode_service("wait_grid", None), device)
    add("start_now", start_now, device)
    add("reset_learning", reset, device)
    value = vol.All(vol.Coerce(int), vol.Range(min=0, max=100))
    add("set_priority", priority, {**device, vol.Required("value"): value})
    lvl = vol.All(vol.Coerce(int), vol.Range(min=0, max=50))
    add("set_shed_level", level, {vol.Required("level"): lvl})
    add("restore_all", restore_all, {})
    add("backup_config", backup, {}, supports_response=SupportsResponse.OPTIONAL)
    add("summary", summary, {}, supports_response=SupportsResponse.ONLY)
    pause = {vol.Optional("pause", default={"seconds": 30}): cv.positive_time_period}
    add("check_resume", check, {**device, **pause})
