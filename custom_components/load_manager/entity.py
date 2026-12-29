"""Спільне для сутностей."""

from __future__ import annotations

from collections.abc import Callable, Iterator

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .hub import Hub


class LMEntity(Entity):
    """Оновлюється, коли хаб каже, що є нове."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    # Без контролера значення застаріли; проблеми й налаштування лишаються.
    needs_controller = True

    def __init__(self, hub: Hub, key: str, name: str, group: tuple[str, str] | None = None) -> None:
        self.hub = hub
        root = hub.entry.entry_id
        self._attr_name = name
        if group is None:
            self._attr_unique_id = f"{root}_{key}"
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, root)}, name="Load Manager", manufacturer="Load Manager"
            )
        else:
            gid, title = group
            self._attr_unique_id = f"{root}_{gid}_{key}"
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"{root}_{gid}")}, name=title, via_device=(DOMAIN, root)
            )

    @property
    def available(self) -> bool:
        return self.hub.online or not self.needs_controller

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, self.hub.signal, self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()


def add_for_devices(hub: Hub, add, make: Callable[[str, dict], list[Entity]]) -> None:
    """Сутності пристрою належать його підзапису: видалили підзапис — зникли й вони."""
    for did, dev in hub.devices.items():
        add(make(did, dev), config_subentry_id=dev["subentry_id"])


def group(did: str, dev: dict) -> tuple[str, str]:
    return did, dev["name"]


def packs(hub: Hub) -> Iterator[tuple[int, tuple[str, str]]]:
    count = int(hub.option("deye_packs", 0)) if hub.option("deye_enabled") else 0
    for i in range(1, count + 1):
        yield i, (f"pack{i}", f"Акумулятор {i}")


def phases(hub: Hub) -> Iterator[tuple[int, tuple[str, str]]]:
    if hub.option("sdm_enabled"):
        for i in (1, 2, 3):
            yield i, (f"phase{i}", f"Фаза {i}")
