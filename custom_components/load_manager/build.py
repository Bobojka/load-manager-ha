"""Складає конфіг контролера з налаштувань HA."""

from __future__ import annotations

from .const import (
    SUB_DEVICE,
    SUB_LEVEL,
    SUB_PROFILE,
    TEMPLATES,
    deye_registers,
    sdm72_registers,
)

HA_AGE = {"load_w": 15, "grid_w": 15, "input_a": 15}
DIRECT_AGE = 5


def _minutes(text: str) -> int:
    h, m = text.split(":")[:2]
    return int(h) * 60 + int(m)


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


def _input_limits(o: dict, p: str = "") -> dict | None:
    if not o.get(p + "continuous_a"):
        return None
    return _clean(
        {
            "continuous_a": o[p + "continuous_a"],
            "window_s": o.get(p + "input_window_s", 10),
            "overload_a": o.get(p + "overload_a"),
            "overload_s": o.get(p + "overload_s", 2),
        }
    )


def modbus_items(o: dict) -> list[dict]:
    out = []
    if o.get("deye_enabled"):
        regs = deye_registers(int(o.get("deye_packs", 0)))
        out += [{**r, "bus": 0, "slave": int(o.get("deye_slave", 1))} for r in regs]
    if o.get("sdm_enabled"):
        out += [{**r, "bus": 1, "slave": int(o.get("sdm_slave", 1))} for r in sdm72_registers()]
    return out


def build_device(d: dict) -> dict:
    defer = {
        "min_soc": d.get("defer_min_soc"),
        "profile": d.get("defer_profile"),
        "margin_min": d.get("defer_margin_min", 15),
    }
    plain = [
        "id",
        "name",
        "class",
        "priority",
        "nominal_w",
        "interruptible",
        "power_cycle_safe",
        "min_on_s",
        "min_off_s",
        "max_switches_per_hour",
        "auto_restore",
        "grid_only",
        "min_soc_island",
        "pre_outage_min",
        "program_min",
    ]
    stages = d.get("stages") or TEMPLATES.get(d.get("template"), ("", {}))[1].get("stages")
    out = {**{k: d.get(k) for k in plain}, "defer": _clean(defer), "stages": stages}
    out["priority"] = int(out["priority"] or 0)
    if out["max_switches_per_hour"] is not None:
        out["max_switches_per_hour"] = int(out["max_switches_per_hour"])
    return _clean(out)


def build_config(options: dict, subentries, version: int) -> dict:
    o = options
    of = lambda kind: [dict(s.data) for s in subentries if s.subentry_type == kind]
    items = modbus_items(o)
    direct = {i["signal"] for i in items}
    sources = {}
    for s in dict.fromkeys(["load_w", "soc", "grid", "grid_v", *sorted(direct)]):
        ha = {"src": "ha", "max_age_s": HA_AGE.get(s, 30)}
        own = {"src": "modbus", "max_age_s": max(DIRECT_AGE, 3 * _every(items, s))}
        first = [own, ha] if o.get("prefer_direct", True) else [ha, own]
        sources[s] = first if s in direct else [ha]

    age = DIRECT_AGE if "load_w" in direct else HA_AGE["load_w"]
    inverter = {
        "soft_w": o.get("soft_w", 5500),
        "soft_window_s": o.get("soft_window_s", 30),
        "hard_w": o.get("hard_w", 6000),
        "hard_window_s": o.get("hard_window_s", 2),
        "peak_trigger_w": o.get("peak_w", 11000),
        "restore_margin_w": o.get("restore_margin_w", 500),
        "restore_hold_s": o.get("restore_hold_s", 60),
        # Через HA ефект команди видно пізніше.
        "settle_s": o.get("settle_s") or (5 if "load_w" in direct else 12),
        "load_max_age_s": max(age, HA_AGE["load_w"]),
    }
    charge = None
    if o.get("charge_control"):
        charge = {
            "max_a": o.get("charge_max_a", 60),
            "min_a": o.get("charge_min_a", 0),
            "step_a": o.get("charge_step_a", 10),
            "min_interval_s": o.get("charge_interval_s", 60),
        }
    levels = [
        {
            "id": n,
            "soc_below": lv["soc_below"],
            "hysteresis": lv.get("hysteresis", 5),
            "devices": lv.get("devices", []),
        }
        for n, lv in enumerate(sorted(of(SUB_LEVEL), key=lambda x: -x["soc_below"]), 1)
    ]
    profiles = [
        _clean(
            {
                "id": p["id"],
                "from_min": _minutes(p["from"]),
                "to_min": _minutes(p["to"]),
                "input": _input_limits(p),
                "charge_max_a": p.get("charge_max_a"),
                "blocked": p.get("blocked", []),
            }
        )
        for p in of(SUB_PROFILE)
    ]
    return _clean(
        {
            "schema": 1,
            "version": version,
            "automation": bool(o.get("automation", False)),
            "limits": _clean({"inverter": inverter, "input": _input_limits(o)}),
            "grid": _clean(
                {
                    "lost_confirm_s": o.get("lost_confirm_s", 10),
                    "stable_s": o.get("stable_min", 5) * 60,
                    **{k: o.get(k) for k in ("v_min", "v_max", "hz_min", "hz_max")},
                }
            ),
            "charge": charge,
            "outage": _clean(
                {
                    "battery_kwh": o.get("battery_kwh"),
                    "cutoff_soc": o.get("cutoff_soc", 10),
                    "critical_w": o.get("critical_w", 0),
                    "fallback_h": o.get("fallback_h"),
                    "auto_levels": bool(o.get("auto_levels", False)),
                }
            ),
            "time_profiles": profiles,
            "economy_levels": levels,
            "devices": [build_device(d) for d in of(SUB_DEVICE)],
            "sources": sources,
            "modbus": items,
            "fans": _fans(o),
            "ssq": o.get("ssq") if o.get("ssq") in ("I", "0", "II") else None,
        }
    )


def _fans(o: dict) -> dict | None:
    if not o.get("fan_control"):
        return None
    return {
        "on_c": o.get("fan_on_c", 35),
        "full_c": o.get("fan_full_c", 55),
        "min_pct": o.get("fan_min_pct", 20),
    }


def _every(items, signal):
    return next((i["every_s"] for i in items if i["signal"] == signal), 1)
