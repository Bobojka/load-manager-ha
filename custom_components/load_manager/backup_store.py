"""Копії налаштувань на диску. Без копії зміна не застосовується."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from types import MappingProxyType

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant

from .const import DOMAIN

KEEP = 20
NAME = re.compile(r"^\d{8}-\d{6}-\d{6}\.json$")


def folder(hass: HomeAssistant, entry: ConfigEntry) -> Path:
    return Path(hass.config.path(DOMAIN, "backups", entry.data["node"]))


async def async_backup(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """Кидає OSError, якщо копію не вдалося записати."""
    data = {
        "options": dict(entry.options),
        "subentries": [
            {
                "id": s.subentry_id,
                "type": s.subentry_type,
                "title": s.title,
                "unique_id": s.unique_id,
                "data": dict(s.data),
            }
            for s in entry.subentries.values()
        ],
    }
    keep = int(entry.options.get("backups_keep", KEEP))

    def write() -> str:
        path = folder(hass, entry)
        path.mkdir(parents=True, exist_ok=True)
        name = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json"
        tmp = path / (name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.rename(path / name)
        for old in _names(path)[keep:]:
            (path / old).unlink()
        return name

    return await hass.async_add_executor_job(write)


def _names(path: Path) -> list[str]:
    if not path.is_dir():
        return []
    return sorted((p.name for p in path.iterdir() if NAME.match(p.name)), reverse=True)


async def async_list(hass: HomeAssistant, entry: ConfigEntry) -> list[str]:
    return await hass.async_add_executor_job(_names, folder(hass, entry))


async def async_restore(hass: HomeAssistant, entry: ConfigEntry, name: str) -> dict:
    """Повертає збережені options; підзаписи замінює сама."""
    if not NAME.match(name):
        raise ValueError("немає такої копії")
    path = folder(hass, entry) / name
    data = json.loads(await hass.async_add_executor_job(path.read_text, "utf-8"))
    await async_backup(hass, entry)
    manager = hass.config_entries
    saved = {s["id"]: s for s in data["subentries"]}
    for sid in list(entry.subentries):
        if sid not in saved:
            manager.async_remove_subentry(entry, sid)
    for sid, s in saved.items():
        if old := entry.subentries.get(sid):
            manager.async_update_subentry(entry, old, data=s["data"], title=s["title"])
        else:
            manager.async_add_subentry(
                entry,
                ConfigSubentry(
                    data=MappingProxyType(s["data"]),
                    subentry_id=sid,
                    subentry_type=s["type"],
                    title=s["title"],
                    unique_id=s["unique_id"],
                ),
            )
    return data["options"]
