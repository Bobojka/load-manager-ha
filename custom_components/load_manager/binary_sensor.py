"""Проблеми та стани."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory

from .const import CONTROLLER_PROBLEMS, LOCAL_PROBLEMS, SIGNALS
from .entity import LMEntity, add_for_devices, group, packs, phases


class Problem(LMEntity, BinarySensorEntity):
    """Увімкнена, доки проблема триває."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    needs_controller = False

    def __init__(self, hub, code, name, g=None) -> None:
        super().__init__(hub, f"problem_{code.rsplit('/', 1)[-1] if g else code}", name, g)
        self.code = code

    @property
    def is_on(self) -> bool:
        return self.code in self.hub.problems

    @property
    def extra_state_attributes(self):
        p = self.hub.problems.get(self.code)
        return {k: p[k] for k in ("code", "severity", "since", "message")} if p else None


class Online(LMEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    needs_controller = False

    @property
    def is_on(self) -> bool:
        return self.hub.online


class Stable(LMEntity, BinarySensorEntity):
    @property
    def is_on(self) -> bool | None:
        return self.hub.status.get("grid_stable")


class PhaseStable(LMEntity, BinarySensorEntity):
    """Невідомо, доки не задано межі напруги."""

    def __init__(self, hub, n, g) -> None:
        super().__init__(hub, "stable", "Стабільна", g)
        self.n = n

    @property
    def is_on(self) -> bool | None:
        return self.hub.phase_stable(self.n)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    hub = entry.runtime_data
    out = [Online(hub, "online", "Контролер на зв'язку"), Stable(hub, "stable", "Мережа стабільна")]
    out += [Problem(hub, c, v[0]) for c, v in {**CONTROLLER_PROBLEMS, **LOCAL_PROBLEMS}.items()]
    for sig in hub.config["sources"]:
        title = SIGNALS.get(sig, sig).split(",")[0].lower()
        if sig in SIGNALS:
            out.append(Problem(hub, f"source/{sig}", f"Джерело даних: {title}"))
    for i, g in packs(hub):
        for code, name in (
            ("cells", "Розбіг комірок завеликий"),
            ("spread", "Заряд відрізняється від інших"),
            ("hot", "Перегрів"),
            ("cold", "Переохолодження"),
        ):
            out.append(Problem(hub, f"pack{i}/{code}", name, g))
    for i, g in phases(hub):
        out.append(Problem(hub, f"phase{i}/range", "Напруга поза межами", g))
        out.append(PhaseStable(hub, i, g))
    async_add_entities(out)

    def make(did, dev):
        return [
            Problem(hub, f"{did}/{code}", name, group(did, dev))
            for code, name in (
                ("command_failed", "Команда не виконалась"),
                ("unavailable", "Недоступний"),
                ("power_mismatch", "Потужність не відповідає стану"),
            )
        ]

    add_for_devices(hub, async_add_entities, make)
