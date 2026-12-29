"""Зв'язок із контролером, проблеми, події, виконання команд."""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from datetime import timedelta
from typing import Any

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .build import build_config
from .const import (
    CONTROLLER_PROBLEMS,
    DOMAIN,
    LOCAL_PROBLEMS,
    SIGNALS,
    SUB_DEVICE,
    TIMED,
)

_LOGGER = logging.getLogger(__name__)
OFFLINE_S = 30
RANK = {"info": 0, "warning": 1, "critical": 2}
COMMAND_OK_S = 20

type LoadManagerEntry = ConfigEntry[Hub]


def _number(state) -> float | None:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    if state.state in ("on", "off"):
        return 1.0 if state.state == "on" else 0.0
    try:
        return float(state.state)
    except ValueError:
        return None


class Hub:
    """Один контролер."""

    def __init__(self, hass: HomeAssistant, entry: LoadManagerEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.node: str = entry.data["node"]
        self.status: dict[str, Any] = {}
        self.online = False
        self.seen = 0.0
        self.ack: dict[str, Any] | None = None
        self.problems: dict[str, dict[str, Any]] = {}
        self.events: deque[dict[str, Any]] = deque(maxlen=300)
        self.last_outage: dict[str, Any] | None = None
        self.devices = {
            s.data["id"]: dict(s.data) | {"subentry_id": s.subentry_id}
            for s in entry.subentries.values()
            if s.subentry_type == SUB_DEVICE
        }
        self.config: dict[str, Any] = {}
        self._memory: dict[str, Any] = {"climate": {}, "version": 0}
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
        self._unsub: list[CALLBACK_TYPE] = []
        self._commanded: dict[str, tuple[float, bool]] = {}
        self._failed: set[str] = set()
        self._notified: dict[str, float] = {}
        self._over = 0
        self.phase_day: dict[str, Any] = {}
        self._good_since: dict[int, float] = {}
        self._phase_seen = 0.0
        self._started = time.monotonic()
        self._auto_off_since: float | None = None

    @property
    def signal(self) -> str:
        return f"{DOMAIN}_{self.entry.entry_id}"

    def topic(self, name: str) -> str:
        return f"lm/{self.node}/{name}"

    def option(self, name: str, default: Any = None) -> Any:
        return self.entry.options.get(name, default)

    # --- життєвий цикл

    async def async_start(self) -> None:
        saved = await self._store.async_load() or {}
        self._memory.update(saved.get("memory", {}))
        self.events.extend(saved.get("events", []))
        self.last_outage = saved.get("last_outage")
        self.phase_day = saved.get("phase_day", {})
        self._memory["version"] += 1
        self.config = build_config(
            self.entry.options, self.entry.subentries.values(), self._memory["version"]
        )
        for name, handler in (
            ("online", self._on_online),
            ("status", self._on_status),
            ("event", self._on_event),
            ("act", self._on_act),
            ("config_ack", self._on_ack),
        ):
            self._unsub.append(await mqtt.async_subscribe(self.hass, self.topic(name), handler, 1))
        await self._send_config()
        self._unsub.append(
            async_track_time_interval(self.hass, self._heartbeat, timedelta(seconds=5))
        )
        fast = [e for s in ("load_w", "grid", "input_a") if (e := self.option(f"sig_{s}"))]
        if fast:
            self._unsub.append(async_track_state_change_event(self.hass, fast, self._fast))
        self._save()
        await self.publish_signals()

    async def async_stop(self) -> None:
        for u in self._unsub:
            u()
        self._unsub.clear()
        await self._store.async_save(self._data())

    @callback
    def _later(self, delay: float, action: Any) -> None:
        self._unsub.append(async_call_later(self.hass, delay, action))

    def _data(self) -> dict[str, Any]:
        return {
            "memory": self._memory,
            "events": list(self.events),
            "last_outage": self.last_outage,
            "phase_day": self.phase_day,
        }

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(self._data, 10)

    @callback
    def update(self) -> None:
        async_dispatcher_send(self.hass, self.signal)

    async def _publish(self, name: str, data: Any) -> None:
        try:
            await mqtt.async_publish(self.hass, self.topic(name), json.dumps(data), qos=1)
        except HomeAssistantError as err:
            _LOGGER.debug("MQTT недоступний: %s", err)

    async def _send_config(self) -> None:
        await self._publish("config", self.config)

    async def command(self, op: str, **data: Any) -> None:
        if not self.online:
            raise HomeAssistantError("Контролер офлайн, команду не надіслано")
        await self._publish("cmd", {"op": op, **data})

    # --- сигнали до контролера

    def read(self, name: str) -> float | None:
        entity = self.option(f"sig_{name}")
        return _number(self.hass.states.get(entity)) if entity else None

    def _until(self, name: str) -> float | None:
        entity = self.option(f"sig_{name}")
        state = self.hass.states.get(entity) if entity else None
        when = dt_util.parse_datetime(state.state) if state else None
        if when is None or when.tzinfo is None:
            return None
        left = (when - dt_util.utcnow()).total_seconds()
        return left if left > 0 else None

    def device_state(self, dev: dict[str, Any]) -> bool | None:
        state = self.hass.states.get(dev.get("actuator") or "")
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        return state.state != "off"

    def signals(self) -> dict[str, Any]:
        now = dt_util.utcnow()
        out: dict[str, Any] = {}
        for name in SIGNALS:
            if name in ("next_outage", "next_power_on"):
                continue
            entity = self.option(f"sig_{name}")
            if not entity:
                continue
            state = self.hass.states.get(entity)
            value = _number(state)
            if value is None:
                out[name] = None
                continue
            age = (now - state.last_reported).total_seconds() if name in TIMED else 0
            out[name] = [value, round(max(age, 0), 1)]
        lost = self.status.get("grid") is False
        start, end = self._until("next_outage"), self._until("next_power_on")
        out["next_outage_s"] = [start, 0] if start is not None else None
        out["outage_left_s"] = [end, 0] if lost and end is not None else None
        local = dt_util.now()
        out["minute"] = [local.hour * 60 + local.minute, 0]
        for did, dev in self.devices.items():
            on = self.device_state(dev)
            out[f"dev/{did}/on"] = None if on is None else [int(on), 0]
            if meter := dev.get("power_entity"):
                w = _number(self.hass.states.get(meter))
                out[f"dev/{did}/w"] = None if w is None else [w, 0]
            state = self.hass.states.get(dev.get("actuator") or "")
            action = state.attributes.get("hvac_action") if state else None
            if action is not None:
                out[f"dev/{did}/active"] = [int(str(action) not in ("idle", "off")), 0]
        return out

    async def publish_signals(self) -> None:
        await self._publish("signals", self.signals())

    async def _fast(self, _event: Any) -> None:
        await self.publish_signals()

    async def _heartbeat(self, _now: Any) -> None:
        if self.online and time.monotonic() - self.seen > OFFLINE_S:
            self.online = False
        await self.publish_signals()
        # Контролер міг стартувати пізніше за HA або зі старим конфігом.
        version = self.status.get("version")
        if self.online and version != self.config["version"] and not self._rejected():
            await self._send_config()
        await self._fallback()
        self._check_problems()
        self.update()

    def _rejected(self) -> bool:
        return bool(self.ack and not self.ack["ok"])

    # --- повідомлення від контролера

    @callback
    def _on_online(self, msg: mqtt.ReceiveMessage) -> None:
        self.online = msg.payload == "1"
        self.seen = time.monotonic()
        self.update()

    @callback
    def _on_status(self, msg: mqtt.ReceiveMessage) -> None:
        if (data := self._parse(msg)) is None:
            return
        self.status = data
        self.online = True
        self.seen = time.monotonic()
        self._track_phases(data.get("extremes") or {})
        self._check_problems()
        self.update()

    @callback
    def _track_phases(self, extremes: dict[str, list[float]]) -> None:
        """Статистика фаз за добу."""
        now, today = time.monotonic(), dt_util.now().date().isoformat()
        # Після перерви в зв'язку час поза межами не дописуємо.
        dt = min(now - self._phase_seen, 15) if self._phase_seen else 0
        self._phase_seen = now
        if not extremes:
            return
        if self.phase_day.get("date") != today:
            self.phase_day = {"date": today}
        lo, hi = self.option("v_min"), self.option("v_max")
        for n in (1, 2, 3):
            if not (seen := extremes.get(f"phase{n}_v")):
                self._good_since.pop(n, None)
                continue
            zero = {"min": seen[0], "max": seen[1], "dips": 0, "swells": 0, "out_s": 0, "bad": None}
            day = self.phase_day.setdefault(str(n), zero)
            day["min"], day["max"] = min(day["min"], seen[0]), max(day["max"], seen[1])
            low, high = bool(lo and seen[0] < lo), bool(hi and seen[1] > hi)
            bad = "dips" if low else "swells" if high else None
            if bad:
                day["out_s"] += dt
                if day["bad"] != bad:
                    day[bad] += 1
                self._good_since.pop(n, None)
            else:
                self._good_since.setdefault(n, now)
            day["bad"] = bad
        self._save()

    def phase_stable(self, n: int) -> bool | None:
        if not (self.option("v_min") or self.option("v_max")):
            return None
        since = self._good_since.get(n)
        wait = self.option("stable_min", 5) * 60
        return since is not None and time.monotonic() - since >= wait

    @callback
    def _on_ack(self, msg: mqtt.ReceiveMessage) -> None:
        if (data := self._parse(msg)) is not None:
            self.ack = data
            self._check_problems()
            self.update()

    def _parse(self, msg: mqtt.ReceiveMessage) -> dict[str, Any] | None:
        try:
            data = json.loads(msg.payload)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            _LOGGER.warning("Незрозуміле повідомлення в %s", msg.topic)
            return None
        return data

    @callback
    def _on_event(self, msg: mqtt.ReceiveMessage) -> None:
        if (data := self._parse(msg)) is None or "type" not in data:
            return
        if data["type"] == "outage_ended":
            data["ended"] = dt_util.now().isoformat()
            start = dt_util.now() - timedelta(seconds=data.get("duration_s", 0))
            data["started"] = start.isoformat()
            self.last_outage = data
        if data["type"] == "command_failed" and data.get("device") in self.devices:
            self._failed.add(data["device"])
        self.fire(data)

    @callback
    def fire(self, data: dict[str, Any]) -> None:
        """Подія в журнал, у сутності та на шину HA."""
        kind = data["type"]
        device = self.devices.get(data.get("device") or "")
        if "message" not in data:
            data["message"] = self._describe(kind, device, data)
        data["time"] = dt_util.now().isoformat(timespec="seconds")
        self.events.append(data)
        self._save()
        self.hass.bus.async_fire(
            f"{DOMAIN}_event",
            {**data, "device_name": device["name"] if device else None, "node": self.node},
        )
        async_dispatcher_send(self.hass, f"{self.signal}_event", data)
        self.update()

    @staticmethod
    def _describe(kind: str, device: dict | None, data: dict) -> str:
        name = device["name"] if device else ""
        if kind == "outage_ended":
            hours = data.get("duration_s", 0) / 3600
            kwh = data.get("battery_kwh", 0)
            return f"Світло є. Не було {hours:.1f} год, з акумів {kwh:.1f} кВт·год"
        return {
            "outage_started": "Світло зникло",
            "device_finished": f"{name}: програма закінчилась",
        }.get(kind, kind)

    # --- виконання

    async def _on_act(self, msg: mqtt.ReceiveMessage) -> None:
        if (data := self._parse(msg)) is None:
            return
        if "charge_a" in data:
            await self._set_charge(float(data["charge_a"]))
        elif data.get("device") in self.devices:
            await self.switch(data["device"], bool(data["on"]))

    async def _call(self, domain: str, service: str, data: dict[str, Any]) -> None:
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True)
        except Exception as err:  # noqa: BLE001 - стороння інтеграція може кинути що завгодно
            _LOGGER.warning("%s.%s: %s", domain, service, err)

    async def _set_charge(self, amps: float) -> None:
        entity = self.option("sig_charge_a", "")
        if entity.split(".")[0] in ("number", "input_number"):
            domain = entity.split(".")[0]
            await self._call(domain, "set_value", {"entity_id": entity, "value": amps})

    async def switch(self, did: str, on: bool) -> None:
        entity = self.devices[did].get("actuator")
        if not entity:
            return
        self._commanded[did] = (time.monotonic(), on)
        state = self.hass.states.get(entity)
        if entity.startswith("climate."):
            memory = self._memory["climate"]
            if not on:
                if state and state.state not in ("off", STATE_UNAVAILABLE, STATE_UNKNOWN):
                    temp = state.attributes.get("temperature")
                    memory[did] = {"mode": state.state, "temperature": temp}
                    self._save()
                await self._call(
                    "climate", "set_hvac_mode", {"entity_id": entity, "hvac_mode": "off"}
                )
            elif old := memory.get(did):
                await self._call(
                    "climate", "set_hvac_mode", {"entity_id": entity, "hvac_mode": old["mode"]}
                )
                if old["temperature"] is not None:
                    await self._call(
                        "climate",
                        "set_temperature",
                        {"entity_id": entity, "temperature": old["temperature"]},
                    )
            else:
                await self._call("climate", "turn_on", {"entity_id": entity})
        else:
            service = "turn_on" if on else "turn_off"
            await self._call("homeassistant", service, {"entity_id": entity})
        # Новий стан контролер має побачити одразу, а не за 5 секунд.
        self._later(1, self._fast)

    async def _fallback(self) -> None:
        """Спрощений захист, коли контролера немає: лише жорстка межа."""
        alive = self.online or time.monotonic() - self._started < OFFLINE_S
        if alive or not self.option("automation") or not self.option("fallback", True):
            self._over = 0
            return
        load, limits = self.read("load_w"), self.config["limits"]["inverter"]
        self._over = self._over + 1 if load is not None and load > limits["hard_w"] else 0
        if self._over < 2:
            return
        self._over = 0
        need = load - limits["soft_w"]
        by_priority = sorted(self.config["devices"], key=lambda d: d.get("priority", 0))
        for cfg in by_priority:
            dev = self.devices[cfg["id"]]
            free = cfg.get("interruptible", True) and cfg.get("power_cycle_safe", True)
            if need <= 0:
                break
            if cfg["class"] not in ("sheddable", "deferrable") or not free:
                continue
            meter = _number(self.hass.states.get(dev.get("power_entity") or ""))
            watts = meter if meter is not None else cfg.get("nominal_w", 0)
            if self.device_state(dev) and watts > 30:
                need -= watts
                await self.switch(cfg["id"], False)
                kw = f"{load / 1000:.1f}".replace(".", ",")
                self.fire(
                    {
                        "type": "shed",
                        "device": cfg["id"],
                        "load_w": load,
                        "message": f"{cfg['name']} вимкнено резервним захистом HA: "
                        f"навантаження {kw} кВт, контролер офлайн",
                    }
                )

    async def check_resume(self, did: str, pause: float = 30, wait: float = 300) -> None:
        """Чи продовжує пристрій програму після розриву живлення."""
        dev = self.devices[did]
        meter = dev.get("power_entity")
        before = _number(self.hass.states.get(meter or ""))
        if not meter or before is None or before < 10:
            raise HomeAssistantError("Запусти програму: пристрій має споживати щонайменше 10 Вт")
        await self.switch(did, False)

        async def back(_now: Any) -> None:
            await self.switch(did, True)
            self._later(wait, done)

        @callback
        def done(_now: Any) -> None:
            after = _number(self.hass.states.get(meter)) or 0
            ok = after >= 10
            self._memory.setdefault("resume", {})[did] = ok
            text = "програма продовжилась" if ok else "програма не продовжилась"
            self.fire(
                {
                    "type": "resume_checked",
                    "device": did,
                    "ok": ok,
                    "message": f"{dev['name']}: {text} після розриву живлення",
                }
            )
            self.update()

        self._later(pause, back)

    def resume_verified(self, did: str) -> bool | None:
        return self._memory.get("resume", {}).get(did)

    # --- проблеми

    def _current_problems(self) -> dict[str, tuple[str, str, str | None]]:
        """Код -> (повідомлення, серйозність, пристрій)."""
        s, out = self.status, {}

        def add(code: str, extra: str = "") -> None:
            name, severity = {**CONTROLLER_PROBLEMS, **LOCAL_PROBLEMS}[code]
            out[code] = (name + (f": {extra}" if extra else ""), severity, None)

        if not self.online:
            if time.monotonic() - self._started > OFFLINE_S:
                add("controller_offline")
        else:
            for code in s.get("problems", []):
                if code in CONTROLLER_PROBLEMS:
                    add(code)
            if self._rejected():
                add("config_not_applied", "; ".join(self.ack["errors"]))
            if s.get("ready") and not s.get("direct_load"):
                add("no_direct_source", "захист залежить від HA")
            if s.get("bus_errors"):
                add("bus_error", "; ".join(f"{k}: {v}" for k, v in s["bus_errors"].items()))
            ssq = (s.get("ssq") or {}).get("value")
            if s.get("grid") is False and ssq not in (None, "II"):
                add("ssq_not_inverter")
        soc, low = self.read("soc"), self.option("low_soc")
        if soc is not None and low is not None and soc < low:
            add("low_soc", f"{soc:.0f}%")
        if self.option("automation"):
            self._auto_off_since = None
        else:
            self._auto_off_since = self._auto_off_since or time.monotonic()
            hours = self.option("automation_off_h", 24)
            if time.monotonic() - self._auto_off_since > hours * 3600:
                add("automation_off", f"довше {hours:.0f} год")
        if self.option("sig_next_outage") and self._until("next_outage") is None:
            add("schedule_unavailable")

        now = time.monotonic()
        for did, dev in self.devices.items():
            on = self.device_state(dev)
            sent = self._commanded.get(did)
            if on is not None and sent and on == sent[1]:
                self._failed.discard(did)
            if dev.get("actuator") and on is None:
                out[f"{did}/unavailable"] = (f"{dev['name']}: недоступний", "warning", did)
            if did in self._failed:
                out[f"{did}/command_failed"] = (
                    f"{dev['name']}: команда не виконалась",
                    "warning",
                    did,
                )
            w = _number(self.hass.states.get(dev.get("power_entity") or ""))
            settled = not sent or now - sent[0] > COMMAND_OK_S
            if on is False and w is not None and w > 30 and settled:
                out[f"{did}/power_mismatch"] = (
                    f"{dev['name']}: вимкнений, але споживає {w:.0f} Вт",
                    "warning",
                    did,
                )
        for sig in s.get("sources", {}) if self.online else {}:
            src = s["sources"][sig]
            main = (self.config["sources"].get(sig) or [{"src": src}])[0]["src"]
            if src != main:
                text = "немає даних" if src == "немає" else f"працює резервне джерело {src}"
                title = SIGNALS.get(sig, sig)
                out[f"source/{sig}"] = (f"{title}: {text}", "warning", None)
        for i, pack in enumerate(self.packs(), 1):
            for code, text in self._pack_problems(pack):
                out[f"pack{i}/{code}"] = (f"Акумулятор {i}: {text}", "warning", None)
        for n in (1, 2, 3):
            v = s.get("values", {}).get(f"phase{n}_v")
            lo, hi = self.option("v_min"), self.option("v_max")
            if v is not None and ((lo and v < lo) or (hi and v > hi)):
                out[f"phase{n}/range"] = (f"Фаза {n}: напруга {v:.0f} В", "warning", None)
        return out

    def packs(self) -> list[dict[str, float]]:
        values = self.status.get("values", {}) if self.online else {}
        out = []
        for i in range(1, 17):
            pre = f"pack{i}_"
            pack = {k[len(pre) :]: v for k, v in values.items() if k.startswith(pre)}
            if not pack:
                break
            out.append(pack)
        return out

    def _pack_problems(self, p: dict[str, float]) -> list[tuple[str, str]]:
        out = []
        temps = [v for k, v in p.items() if k in ("t1", "t2", "t3", "t4")]
        delta = p.get("cell_max", 0) - p.get("cell_min", 0)
        socs = [x["soc"] for x in self.packs() if "soc" in x]
        checks = (
            ("cells", self.option("pack_cell_mv"), delta, "розбіг комірок {:.0f} мВ"),
            ("hot", self.option("pack_t_max"), max(temps, default=0), "температура {:.0f} °C"),
        )
        out += [(c, t.format(v)) for c, lim, v, t in checks if lim and v > lim]
        cold = self.option("pack_t_min")
        if cold is not None and temps and min(temps) < cold:
            out.append(("cold", f"температура {min(temps):.0f} °C"))
        spread = self.option("pack_soc_diff")
        if spread and "soc" in p and max(socs) - min(socs) > spread:
            avg = sum(socs) / len(socs)
            if abs(p["soc"] - avg) >= spread / 2:
                out.append(("spread", f"заряд {p['soc']:.0f}%, у середньому {avg:.0f}%"))
        return out

    @callback
    def _check_problems(self) -> None:
        current = self._current_problems()
        now = dt_util.now().isoformat(timespec="seconds")
        for code in [c for c in self.problems if c not in current]:
            old = self.problems.pop(code)
            ir.async_delete_issue(self.hass, DOMAIN, self._issue_id(code))
            self._notified.pop(code, None)
            self.fire(
                {"type": "problem_closed", "code": code, "message": f"Минуло: {old['message']}"}
            )
        for code, (message, severity, device) in current.items():
            new = code not in self.problems
            since = now if new else self.problems[code]["since"]
            self.problems[code] = {
                "code": code,
                "severity": severity,
                "since": since,
                "message": message,
                "device": device,
            }
            if new:
                if severity == "critical":
                    ir.async_create_issue(
                        self.hass,
                        DOMAIN,
                        self._issue_id(code),
                        is_fixable=False,
                        severity=ir.IssueSeverity.CRITICAL,
                        translation_key="problem",
                        translation_placeholders={"message": message},
                    )
                self.fire(
                    {
                        "type": "problem_opened",
                        "code": code,
                        "severity": severity,
                        "device": device,
                        "message": message,
                    }
                )
            self._notify(code, message, severity)

    def _issue_id(self, code: str) -> str:
        return f"{self.entry.entry_id}_{code.replace('/', '_')}"

    @callback
    def _notify(self, code: str, message: str, severity: str) -> None:
        target = self.option("notify")
        if not target or RANK[severity] < RANK[self.option("notify_severity", "warning")]:
            return
        last, repeat = self._notified.get(code), self.option("notify_repeat_min", 60)
        if last is not None and (not repeat or time.monotonic() - last < repeat * 60):
            return
        self._notified[code] = time.monotonic()
        data = {"entity_id": target, "title": "Load Manager", "message": message}
        self.hass.async_create_task(self._call("notify", "send_message", data))

    # --- для людей і ШІ

    def summary(self) -> str:
        s = self.status
        if not self.online:
            return "Контролер офлайн. " + self._problem_text()
        grid = {True: "Мережа є", False: "Мережі немає"}.get(s.get("grid"), "Стан мережі невідомий")
        parts = [grid]
        if (w := s.get("load_w")) is not None:
            parts.append(f"навантаження {w / 1000:.1f} кВт")
        if (soc := self.read("soc")) is not None:
            parts.append(f"заряд {soc:.0f}%")
        f = s.get("forecast") or {}
        if f.get("runtime_h") is not None and s.get("grid") is False:
            parts.append(f"вистачить приблизно на {f['runtime_h']:.0f} год")
        text = ", ".join(parts) + ". "
        off = [
            f"{self.devices[i]['name']} ({d['reason']})"
            for i, d in s.get("devices", {}).items()
            if d.get("reason") and i in self.devices
        ]
        text += f"Вимкнено системою: {', '.join(off)}. " if off else "Системою нічого не вимкнено. "
        if not self.option("automation"):
            text += "Автоматика вимкнена. "
        return text + self._problem_text()

    def _problem_text(self) -> str:
        bad = [p["message"] for p in self.problems.values() if p["severity"] != "info"]
        return f"Проблеми: {'; '.join(bad)}." if bad else "Проблем немає."
