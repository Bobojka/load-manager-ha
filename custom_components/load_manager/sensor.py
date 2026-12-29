"""Датчики."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass as Dc
from homeassistant.components.sensor import (
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.util import dt as dt_util

from .const import METER_PHASE, METER_TOTAL, SIGNALS, STATES
from .entity import LMEntity, add_for_devices, group, packs, phases

MEASURE = SensorStateClass.MEASUREMENT
UNITS = {
    Dc.POWER: "W",
    Dc.CURRENT: "A",
    Dc.VOLTAGE: "V",
    Dc.TEMPERATURE: "°C",
    Dc.FREQUENCY: "Hz",
    Dc.BATTERY: "%",
    Dc.ENERGY_STORAGE: "kWh",
}


class LMSensor(LMEntity, SensorEntity):
    """Значення з будь-якої функції від хаба."""

    def __init__(self, hub, key, name, value, dc=None, unit=None, attrs=None, **kw) -> None:
        super().__init__(hub, key, name, kw.pop("group", None))
        self._value: Callable[[Any], Any] = value
        self._attrs = attrs
        self._attr_device_class = dc
        unit = unit or UNITS.get(dc)
        self._attr_native_unit_of_measurement = unit
        if unit and dc not in (Dc.ENUM, Dc.TIMESTAMP):
            self._attr_state_class = MEASURE
        for k, v in kw.items():
            setattr(self, k if k == "needs_controller" else f"_attr_{k}", v)

    @property
    def native_value(self) -> Any:
        return self._value(self.hub)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        return self._attrs(self.hub) if self._attrs else None


def _status(*path):
    def get(hub):
        v = hub.status
        for p in path:
            v = (v or {}).get(p)
        return v

    return get


def _outage_time(hub):
    o = hub.last_outage
    return dt_util.parse_datetime(o["ended"]) if o else None


def _outage_attrs(hub):
    if not (o := hub.last_outage):
        return None
    names = {i: d["name"] for i, d in hub.devices.items()}
    return {
        "початок": o["started"],
        "кінець": o["ended"],
        "тривалість_год": round(o["duration_s"] / 3600, 2),
        "з_акумів_кВт_год": round(o["battery_kwh"], 2),
        "мінімальний_заряд": o["min_soc"],
        "пікове_навантаження_Вт": o["peak_w"],
        "вимкнено_хв": {names.get(k, k): round(v / 60) for k, v in o["shed_s"].items()},
        "рівні_економії": o["levels"],
        "акумулятори": o["packs"],
    }


def _problems(hub):
    return {"problems": sorted(hub.problems.values(), key=lambda p: p["since"], reverse=True)}


DIAG = EntityCategory.DIAGNOSTIC


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    hub = entry.runtime_data
    forecast = lambda k: _status("forecast", k)
    ssq_options = ["I", "0", "II", "not_II"]
    common = [
        LMSensor(
            hub,
            "supply",
            "Живлення",
            lambda h: {True: "мережа", False: "острів"}.get(h.status.get("grid")),
            Dc.ENUM,
            options=["мережа", "острів"],
            attrs=lambda h: {"stable": h.status.get("grid_stable")},
        ),
        LMSensor(
            hub,
            "ssq",
            "Положення SSQ",
            _status("ssq", "value"),
            Dc.ENUM,
            options=ssq_options,
            attrs=lambda h: {k: (h.status.get("ssq") or {}).get(k) for k in ("sure", "manual")},
        ),
        LMSensor(hub, "phase", "Фаза перемикача", _status("phase")),
        LMSensor(hub, "load", "Навантаження", _status("load_w"), Dc.POWER),
        LMSensor(hub, "headroom", "Запас потужності", _status("headroom_w"), Dc.POWER),
        LMSensor(hub, "profile", "Профіль часу", lambda h: _profile(h)),
        LMSensor(hub, "level", "Рівень економії", _status("level")),
        LMSensor(hub, "usable", "Енергія до відсічки", forecast("usable_kwh"), Dc.ENERGY_STORAGE),
        LMSensor(hub, "budget", "Бюджет", forecast("budget_kwh"), Dc.ENERGY_STORAGE),
        LMSensor(hub, "spent", "Витрачено", forecast("spent_kwh"), Dc.ENERGY_STORAGE),
        LMSensor(hub, "budget_left", "Залишок бюджету", _budget_left, Dc.ENERGY_STORAGE),
        LMSensor(hub, "runtime", "Прогноз автономності", forecast("runtime_h"), Dc.DURATION, "h"),
        LMSensor(hub, "charge", "Струм заряду від мережі", _status("charge_a"), Dc.CURRENT),
        LMSensor(
            hub,
            "last_outage",
            "Останнє відключення",
            _outage_time,
            Dc.TIMESTAMP,
            attrs=_outage_attrs,
            needs_controller=False,
        ),
        LMSensor(
            hub,
            "problems",
            "Активні проблеми",
            lambda h: len(h.problems),
            attrs=_problems,
            needs_controller=False,
        ),
        LMSensor(
            hub,
            "summary",
            "Підсумок",
            lambda h: h.summary()[:255],
            attrs=lambda h: {"text": h.summary()},
            needs_controller=False,
        ),
        LMSensor(hub, "config_version", "Версія конфігу", _status("version"), entity_category=DIAG),
        LMSensor(hub, "firmware", "Версія прошивки", _status("firmware"), entity_category=DIAG),
        LMSensor(
            hub,
            "uptime",
            "Час роботи контролера",
            _status("uptime_s"),
            Dc.DURATION,
            "s",
            entity_category=DIAG,
        ),
    ]
    for sig in hub.config["sources"]:
        if sig in SIGNALS:
            name = f"Джерело: {SIGNALS[sig].split(',')[0].lower()}"
            common.append(
                LMSensor(hub, f"source_{sig}", name, _status("sources", sig), entity_category=DIAG)
            )
    if hub.option("fan_control"):
        common.append(LMSensor(hub, "fans", "Вентилятори", _status("fan_pct"), None, "%", **DIGITS))
    if hub.option("deye_enabled"):
        temp = _status("values", "inverter_t")
        common.append(LMSensor(hub, "inverter_t", "Інвертор", temp, Dc.TEMPERATURE, **DIGITS))
    for i, g in packs(hub):
        common += _pack(hub, i, g)
    for i, g in phases(hub):
        for key, meta in METER_PHASE.items():
            common.append(_meter(hub, f"phase{i}_{key}", key, meta, g))
        for key, name, dc, unit in (
            ("min", "Найменша напруга за добу", Dc.VOLTAGE, None),
            ("max", "Найбільша напруга за добу", Dc.VOLTAGE, None),
            ("dips", "Провалів за добу", None, None),
            ("swells", "Перевищень за добу", None, None),
            ("out_s", "Поза межами за добу", Dc.DURATION, "s"),
        ):
            digits = DIGITS if dc == Dc.VOLTAGE else {"suggested_display_precision": 0}
            value = lambda h, i=i, k=key: h.phase_day.get(str(i), {}).get(k)
            common.append(LMSensor(hub, f"day_{key}", name, value, dc, unit, group=g, **digits))
    if hub.option("sdm_enabled"):
        g = ("meter", "Лічильник вводу")
        common += [_meter(hub, key, key, meta, g) for key, meta in METER_TOTAL.items()]
    async_add_entities(common)

    def make(did, dev):
        g = group(did, dev)
        one = lambda *p: _status("devices", did, *p)
        return [
            LMSensor(
                hub,
                "state",
                "Стан",
                lambda h: STATES.get(one("state")(h)),
                Dc.ENUM,
                options=list(STATES.values()),
                attrs=lambda h: {
                    "reason": one("reason")(h),
                    "resume_verified": h.resume_verified(did),
                },
                group=g,
            ),
            LMSensor(hub, "stage", "Стадія", one("stage"), group=g),
            LMSensor(
                hub,
                "left",
                "До кінця",
                lambda h: None if (s := one("left_s")(h)) is None else round(s / 60),
                Dc.DURATION,
                "min",
                group=g,
            ),
            LMSensor(
                hub,
                "learned",
                "Вивчена потужність",
                lambda h: max((one("learned", "stage_w")(h) or {}).values(), default=None),
                Dc.POWER,
                attrs=lambda h: one("learned")(h),
                group=g,
                entity_category=DIAG,
                suggested_display_precision=0,
            ),
        ]

    add_for_devices(hub, async_add_entities, make)


def _meter(hub, signal, key, meta, g):
    _, name, dc, unit, _, enabled = meta
    out = LMSensor(
        hub,
        key,
        name,
        _status("values", signal),
        Dc(dc) if dc else None,
        unit,
        group=g,
        entity_registry_enabled_default=enabled,
        suggested_display_precision=2 if dc in ("energy", "current", "power_factor") else 1,
    )
    if dc == "energy":
        out._attr_state_class = SensorStateClass.TOTAL_INCREASING
    elif key.endswith("kvarh"):
        out._attr_state_class = SensorStateClass.TOTAL_INCREASING
    elif key == "meter_net_kwh":
        out._attr_state_class = SensorStateClass.TOTAL
    elif dc == "power_factor":
        out._attr_state_class = MEASURE
    return out


DIGITS = {"suggested_display_precision": 1}


def _budget_left(hub):
    f = hub.status.get("forecast") or {}
    if f.get("budget_kwh") is None:
        return None
    return max(f["budget_kwh"] - f["spent_kwh"], 0)


def _profile(hub):
    pid = hub.status.get("profile")
    names = {s.data["id"]: s.title for s in hub.entry.subentries.values()}
    return names.get(pid, pid) if pid else "звичайний"


def _pack(hub, i, g):
    value = lambda k: _status("values", f"pack{i}_{k}")

    def product(h):
        v, a = value("v")(h), value("a")(h)
        return None if v is None or a is None else v * a

    def delta(h):
        hi, lo = value("cell_max")(h), value("cell_min")(h)
        return None if hi is None or lo is None else hi - lo

    out = [
        LMSensor(hub, "soc", "Заряд", value("soc"), Dc.BATTERY, group=g, **DIGITS),
        LMSensor(hub, "v", "Напруга", value("v"), Dc.VOLTAGE, group=g, **DIGITS),
        LMSensor(hub, "a", "Струм", value("a"), Dc.CURRENT, group=g, **DIGITS),
        LMSensor(hub, "w", "Потужність", product, Dc.POWER, group=g, suggested_display_precision=0),
        LMSensor(hub, "cell_max", "Найвища комірка", value("cell_max"), Dc.VOLTAGE, "mV", group=g),
        LMSensor(hub, "cell_min", "Найнижча комірка", value("cell_min"), Dc.VOLTAGE, "mV", group=g),
        LMSensor(hub, "cell_delta", "Розбіг комірок", delta, Dc.VOLTAGE, "mV", group=g),
    ]
    for k in range(1, 5):
        t = value(f"t{k}")
        out.append(LMSensor(hub, f"t{k}", f"Температура {k}", t, Dc.TEMPERATURE, group=g, **DIGITS))
    return out
