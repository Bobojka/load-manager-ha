"""Налаштування через інтерфейс."""

from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector as sel
from homeassistant.util import slugify

from .backup_store import async_backup, async_list, async_restore
from .const import (
    DOMAIN,
    SIGNALS,
    SUB_DEVICE,
    SUB_LEVEL,
    SUB_PROFILE,
    TEMPLATES,
)


def num(lo: float, hi: float, unit: str | None = None, step: float = 1) -> sel.NumberSelector:
    cfg: dict[str, Any] = {"min": lo, "max": hi, "step": step, "mode": "box"}
    if unit:
        cfg["unit_of_measurement"] = unit
    return sel.NumberSelector(cfg)


def choice(options: dict[str, str], multiple: bool = False) -> sel.SelectSelector:
    items = [{"value": k, "label": v} for k, v in options.items()]
    return sel.SelectSelector({"options": items, "multiple": multiple, "mode": "dropdown"})


BOOL = sel.BooleanSelector()

# Розділ -> поле -> (селектор, значення за замовчуванням або None)
SECTIONS: dict[str, dict[str, tuple[Any, Any]]] = {
    "limits": {
        "soft_w": (num(500, 20000, "Вт", 50), 5500),
        "soft_window_s": (num(1, 600, "с"), 30),
        "hard_w": (num(500, 20000, "Вт", 50), 6000),
        "hard_window_s": (num(1, 60, "с"), 2),
        "peak_w": (num(500, 30000, "Вт", 50), 11000),
        "restore_margin_w": (num(50, 5000, "Вт", 50), 500),
        "restore_hold_s": (num(1, 3600, "с"), 60),
        "settle_s": (num(1, 60, "с"), None),
    },
    "input": {
        "continuous_a": (num(1, 100, "А", 0.5), None),
        "input_window_s": (num(1, 600, "с"), 10),
        "overload_a": (num(1, 200, "А", 0.5), None),
        "overload_s": (num(1, 600, "с"), 2),
        "charge_control": (BOOL, False),
        "charge_max_a": (num(0, 200, "А"), 60),
        "charge_min_a": (num(0, 200, "А"), 0),
        "charge_step_a": (num(1, 50, "А"), 10),
        "charge_interval_s": (num(10, 3600, "с"), 60),
    },
    "grid": {
        "lost_confirm_s": (num(0, 600, "с"), 10),
        "stable_min": (num(0, 240, "хв", 0.5), 5),
        "v_min": (num(100, 260, "В"), None),
        "v_max": (num(200, 300, "В"), None),
        "hz_min": (num(40, 60, "Гц", 0.1), None),
        "hz_max": (num(40, 60, "Гц", 0.1), None),
    },
    "outage": {
        "battery_kwh": (num(0.5, 500, "кВт·год", 0.01), None),
        "cutoff_soc": (num(0, 100, "%"), 10),
        "critical_w": (num(0, 10000, "Вт", 10), 0),
        "fallback_h": (num(0.5, 240, "год", 0.5), None),
        "auto_levels": (BOOL, False),
    },
    "alerts": {
        "low_soc": (num(0, 100, "%"), None),
        "automation_off_h": (num(1, 720, "год"), 24),
        "pack_cell_mv": (num(1, 1000, "мВ"), None),
        "pack_soc_diff": (num(1, 100, "%"), None),
        "pack_t_min": (num(-40, 40, "°C"), None),
        "pack_t_max": (num(20, 100, "°C"), None),
        "notify": (sel.EntitySelector({"domain": "notify"}), None),
        "notify_severity": (
            choice({"info": "Інформація", "warning": "Попередження", "critical": "Критичні"}),
            "warning",
        ),
        "notify_repeat_min": (num(0, 1440, "хв"), 60),
    },
    "direct": {
        "deye_enabled": (BOOL, False),
        "deye_slave": (num(1, 247), 1),
        "deye_packs": (num(0, 16), 0),
        "sdm_enabled": (BOOL, False),
        "sdm_slave": (num(1, 247), 1),
        "fan_control": (BOOL, False),
        "fan_on_c": (num(10, 80, "°C"), 35),
        "fan_full_c": (num(15, 90, "°C"), 55),
        "fan_min_pct": (num(5, 100, "%"), 20),
        "prefer_direct": (BOOL, True),
        "fallback": (BOOL, True),
        "backups_keep": (num(1, 200), 20),
    },
}


def signal_schema() -> dict[str, tuple[Any, Any]]:
    out = {}
    for name in SIGNALS:
        if name in ("next_outage", "next_power_on"):
            flt = {"domain": ["sensor", "input_datetime"]}
        elif name == "grid":
            flt = {"domain": ["binary_sensor", "sensor", "input_boolean"]}
        elif name == "charge_a":
            flt = {"domain": ["number", "input_number"]}
        else:
            flt = {"domain": ["sensor", "input_number", "number"]}
        out[f"sig_{name}"] = (sel.EntitySelector(flt), None)
    return out


SECTIONS = {"signals": signal_schema(), **SECTIONS}


def schema(fields: dict[str, tuple[Any, Any]], current: dict[str, Any]) -> vol.Schema:
    """Поля без значення за замовчуванням можна очистити."""
    out = {}
    for name, (selector, default) in fields.items():
        value = current.get(name)
        if default is not None:
            # Обов'язкові за змістом: порожніми бути не можуть.
            key = vol.Optional(name, default=default if value is None else value)
        elif value is not None:
            key = vol.Optional(name, description={"suggested_value": value})
        else:
            key = vol.Optional(name)
        out[key] = selector
    return vol.Schema(out)


def check(data: dict[str, Any]) -> str | None:
    if data.get("soft_w") and data.get("hard_w") and data.get("peak_w"):
        if not data["soft_w"] < data["hard_w"] < data["peak_w"]:
            return "limits_order"
    if (over := data.get("overload_a")) and over <= data.get("continuous_a", 0):
        return "overload_order"
    if data.get("charge_min_a", 0) > data.get("charge_max_a", 1000):
        return "charge_order"
    for lo, hi in (("v_min", "v_max"), ("hz_min", "hz_max"), ("fan_on_c", "fan_full_c")):
        if data.get(lo) and data.get(hi) and data[lo] >= data[hi]:
            return "range_order"
    return None


class LoadManagerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Перше додавання."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            node = slugify(user_input["node"])
            await self.async_set_unique_id(node)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title="Load Manager", data={"node": node})
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required("node", default="main"): str})
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return LoadManagerOptions()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUB_DEVICE: DeviceFlow, SUB_LEVEL: LevelFlow, SUB_PROFILE: ProfileFlow}


class LoadManagerOptions(OptionsFlow):
    """Розділи налаштувань."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=[*SECTIONS, "backups"])

    async def _section(self, name: str, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        fields, errors = SECTIONS[name], {}
        current = dict(self.config_entry.options)
        if user_input is not None:
            error = check(user_input)
            if not error:
                rest = {k: v for k, v in current.items() if k not in fields}
                try:
                    await async_backup(self.hass, self.config_entry)
                except OSError:
                    error = "backup_failed"
                else:
                    return self.async_create_entry(data=rest | user_input)
            errors["base"] = error
            current |= user_input
        return self.async_show_form(
            step_id=name, data_schema=schema(fields, current), errors=errors
        )

    async def async_step_signals(self, user_input=None) -> ConfigFlowResult:
        return await self._section("signals", user_input)

    async def async_step_limits(self, user_input=None) -> ConfigFlowResult:
        return await self._section("limits", user_input)

    async def async_step_input(self, user_input=None) -> ConfigFlowResult:
        return await self._section("input", user_input)

    async def async_step_grid(self, user_input=None) -> ConfigFlowResult:
        return await self._section("grid", user_input)

    async def async_step_outage(self, user_input=None) -> ConfigFlowResult:
        return await self._section("outage", user_input)

    async def async_step_alerts(self, user_input=None) -> ConfigFlowResult:
        return await self._section("alerts", user_input)

    async def async_step_direct(self, user_input=None) -> ConfigFlowResult:
        return await self._section("direct", user_input)

    async def async_step_backups(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            try:
                options = await async_restore(self.hass, self.config_entry, user_input["backup"])
            except (OSError, ValueError, KeyError):
                errors["base"] = "restore_failed"
            else:
                return self.async_create_entry(data=options)
        names = await async_list(self.hass, self.config_entry)
        if not names:
            return self.async_abort(reason="no_backups")
        pretty = {n: f"{n[6:8]}.{n[4:6]}.{n[:4]} {n[9:11]}:{n[11:13]}:{n[13:15]}" for n in names}
        return self.async_show_form(
            step_id="backups",
            data_schema=vol.Schema({vol.Required("backup"): choice(pretty)}),
            errors=errors,
        )


class _Sub(ConfigSubentryFlow):
    """Спільне: копія перед зміною, унікальний id."""

    id_field = "id"

    @property
    def _reconfigure(self) -> bool:
        return self.source == "reconfigure"

    def _others(self, kind: str) -> dict[str, str]:
        subs = self._get_entry().subentries.values()
        return {s.data["id"]: s.title for s in subs if s.subentry_type == kind}

    async def _finish(self, title: str, data: dict[str, Any]) -> SubentryFlowResult | str:
        entry = self._get_entry()
        try:
            await async_backup(self.hass, entry)
        except OSError:
            return "backup_failed"
        if self._reconfigure:
            return self.async_update_and_abort(
                entry, self._get_reconfigure_subentry(), title=title, data=data
            )
        return self.async_create_entry(title=title, data=data, unique_id=data["id"])

    def _new_id(self, kind: str, name: str) -> str | None:
        new = slugify(name)
        return None if new in self._others(kind) else new


CLASSES = {
    "critical": "Критичний: не вимикати ніколи",
    "sheddable": "Можна вимикати",
    "deferrable": "Можна вимикати й відкладати",
    "monitor_only": "Лише спостерігати",
}


def device_fields(profiles: dict[str, str]) -> dict[str, dict[str, tuple[Any, Any]]]:
    return {
        "power": {
            "nominal_w": (num(1, 20000, "Вт"), None),
            "class": (choice(CLASSES), "sheddable"),
            "priority": (num(0, 100), 50),
            "interruptible": (BOOL, True),
            "power_cycle_safe": (BOOL, True),
        },
        "outage": {
            "grid_only": (BOOL, False),
            "min_soc_island": (num(0, 100, "%"), None),
            "pre_outage_min": (num(1, 720, "хв"), None),
        },
        "defer": {
            "defer_min_soc": (num(0, 100, "%"), None),
            "defer_profile": (choice(profiles), None),
            "defer_margin_min": (num(0, 720, "хв"), 15),
            "program_min": (num(1, 1440, "хв"), None),
        },
        "timing": {
            "min_on_s": (num(0, 7200, "с"), 0),
            "min_off_s": (num(0, 7200, "с"), 300),
            "max_switches_per_hour": (num(1, 60), 6),
            "auto_restore": (BOOL, True),
            "stages": (sel.ObjectSelector(), None),
        },
    }


class DeviceFlow(_Sub):
    """Пристрій."""

    def __init__(self) -> None:
        self._base: dict[str, Any] = {}

    async def async_step_user(self, user_input=None) -> SubentryFlowResult:
        """Що це і чим керувати."""
        errors = {}
        old = dict(self._get_reconfigure_subentry().data) if self._reconfigure else {}
        if user_input is not None:
            did = old.get("id") or self._new_id(SUB_DEVICE, user_input["name"])
            if did is None:
                errors["name"] = "exists"
            else:
                preset = {} if old else TEMPLATES[user_input["template"]][1]
                keep = {k: v for k, v in old.items() if k not in ("actuator", "power_entity")}
                self._base = {**preset, **keep, **user_input, "id": did}
                return await self.async_step_rules()
        current = user_input or old
        fields = vol.Schema(
            {
                vol.Required("name", default=current.get("name", vol.UNDEFINED)): str,
                vol.Required("template", default=current.get("template", "normal")): choice(
                    {k: v[0] for k, v in TEMPLATES.items()}
                ),
                vol.Optional(
                    "actuator", description={"suggested_value": current.get("actuator")}
                ): sel.EntitySelector(
                    {"domain": ["switch", "climate", "light", "fan", "input_boolean"]}
                ),
                vol.Optional(
                    "power_entity", description={"suggested_value": current.get("power_entity")}
                ): sel.EntitySelector({"domain": ["sensor", "input_number"]}),
            }
        )
        return self.async_show_form(
            step_id="reconfigure" if self._reconfigure else "user",
            data_schema=fields,
            errors=errors,
        )

    async_step_reconfigure = async_step_user

    async def async_step_rules(self, user_input=None) -> SubentryFlowResult:
        """Правила роботи."""
        groups = device_fields(self._others(SUB_PROFILE))
        errors = {}
        if user_input is not None:
            flat = {k: v for g in user_input.values() for k, v in g.items()}
            known = {k for g in groups.values() for k in g}
            data = {k: v for k, v in self._base.items() if k not in known} | flat
            if data.get("stages") is not None and not _stages_ok(data["stages"]):
                errors["base"] = "bad_stages"
            else:
                result = await self._finish(data["name"], data)
                if not isinstance(result, str):
                    return result
                errors["base"] = result
            self._base |= flat
        fields = {
            vol.Required(name): section(schema(g, self._base), {"collapsed": name == "timing"})
            for name, g in groups.items()
        }
        return self.async_show_form(step_id="rules", data_schema=vol.Schema(fields), errors=errors)


def _stages_ok(s: Any) -> bool:
    try:
        assert s["finish_w"] >= 0 and s["finish_s"] > 0
        return all(x["id"] and x["name"] and x["min_w"] < x["max_w"] for x in s["stages"])
    except (AssertionError, KeyError, TypeError):
        return False


class LevelFlow(_Sub):
    """Рівень економії."""

    async def async_step_user(self, user_input=None) -> SubentryFlowResult:
        errors = {}
        old = dict(self._get_reconfigure_subentry().data) if self._reconfigure else {}
        if user_input is not None:
            lid = old.get("id") or self._new_id(SUB_LEVEL, f"soc {user_input['soc_below']:.0f}")
            if lid is None:
                errors["soc_below"] = "exists"
            else:
                title = f"Нижче {user_input['soc_below']:.0f}%"
                result = await self._finish(title, {**user_input, "id": lid})
                if not isinstance(result, str):
                    return result
                errors["base"] = result
        cur = user_input or old
        fields = vol.Schema(
            {
                vol.Required("soc_below", default=cur.get("soc_below", vol.UNDEFINED)): num(
                    1, 100, "%"
                ),
                vol.Required("hysteresis", default=cur.get("hysteresis", 5)): num(1, 50, "%"),
                vol.Required("devices", default=cur.get("devices", [])): choice(
                    self._others(SUB_DEVICE), True
                ),
            }
        )
        return self.async_show_form(
            step_id="reconfigure" if self._reconfigure else "user",
            data_schema=fields,
            errors=errors,
        )

    async_step_reconfigure = async_step_user


class ProfileFlow(_Sub):
    """Профіль часу доби."""

    async def async_step_user(self, user_input=None) -> SubentryFlowResult:
        errors = {}
        old = dict(self._get_reconfigure_subentry().data) if self._reconfigure else {}
        if user_input is not None:
            pid = old.get("id") or self._new_id(SUB_PROFILE, user_input["name"])
            if pid is None:
                errors["name"] = "exists"
            elif user_input["from"][:5] == user_input["to"][:5]:
                errors["to"] = "same_time"
            elif error := check(user_input):
                errors["base"] = error
            else:
                result = await self._finish(user_input["name"], {**user_input, "id": pid})
                if not isinstance(result, str):
                    return result
                errors["base"] = result
        cur = user_input or old
        optional = {
            "continuous_a": (num(1, 100, "А", 0.5), None),
            "input_window_s": (num(1, 600, "с"), 10),
            "overload_a": (num(1, 200, "А", 0.5), None),
            "overload_s": (num(1, 600, "с"), 2),
            "charge_max_a": (num(0, 200, "А"), None),
            "blocked": (choice(self._others(SUB_DEVICE), True), None),
        }
        fields = {
            vol.Required("name", default=cur.get("name", vol.UNDEFINED)): str,
            vol.Required("from", default=cur.get("from", "23:00:00")): sel.TimeSelector(),
            vol.Required("to", default=cur.get("to", "07:00:00")): sel.TimeSelector(),
            **schema(optional, cur).schema,
        }
        return self.async_show_form(
            step_id="reconfigure" if self._reconfigure else "user",
            data_schema=vol.Schema(fields),
            errors=errors,
        )

    async_step_reconfigure = async_step_user
