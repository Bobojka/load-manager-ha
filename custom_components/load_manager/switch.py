"""Головний перемикач автоматики."""

from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.exceptions import HomeAssistantError

from .backup_store import async_backup
from .entity import LMEntity


class Automation(LMEntity, SwitchEntity):
    """Вимкнено — система лише спостерігає."""

    needs_controller = False

    @property
    def is_on(self) -> bool:
        return bool(self.hub.option("automation"))

    async def _set(self, on: bool) -> None:
        entry = self.hub.entry
        try:
            await async_backup(self.hass, entry)
        except OSError as err:
            # Вимкнути автоматику має бути можна завжди.
            if on:
                raise HomeAssistantError("Не вдалося зробити бекап, зміну скасовано") from err
        options = {**entry.options, "automation": on}
        self.hass.config_entries.async_update_entry(entry, options=options)

    async def async_turn_on(self, **kwargs) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._set(False)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    async_add_entities([Automation(entry.runtime_data, "automation", "Автоматика")])
