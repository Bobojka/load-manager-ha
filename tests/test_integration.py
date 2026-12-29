import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import llm
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.load_manager.build import build_config
from custom_components.load_manager.const import TEMPLATES

from .conftest import DOMAIN, status

ROOT = Path(__file__).parent.parent


def eid(hass, entry, key):
    reg = er.async_get(hass)
    for e in er.async_entries_for_config_entry(reg, entry.entry_id):
        if e.unique_id == f"{entry.entry_id}_{key}":
            return e.entity_id
    raise AssertionError(f"немає {key}")


async def test_sends_config_and_signals(hass, entry, sent):
    cfg = sent("config")[-1]
    assert cfg["automation"] is True
    assert [d["id"] for d in cfg["devices"]] == ["boiler", "floor"]
    assert "input" not in cfg["limits"] and "charge" not in cfg
    s = sent("signals")[-1]
    assert s["load_w"][0] == 900 and s["dev/boiler/on"] == [1, 0]
    assert s["dev/boiler/w"] == [2000, 0] and s["dev/floor/on"] is None


async def test_everything_optional_is_off_by_default():
    cfg = build_config({}, [], 1)
    assert cfg["automation"] is False
    assert cfg["outage"] == {"cutoff_soc": 10, "critical_w": 0, "auto_levels": False}
    for _, preset in TEMPLATES.values():
        assert not {"grid_only", "min_soc_island", "pre_outage_min"} & set(preset)


SAMPLE = ROOT / "tests/controller_config.json"


async def test_config_matches_the_agreed_sample(hass, entry):
    """Копію цього файлу перевіряє контролер: app/tests/ha_config.json у load-manager.

    Формат змінено навмисно: UPDATE_SAMPLE=1 pytest, потім онови файл і там.
    """
    options = dict(entry.options) | {
        "deye_enabled": True,
        "deye_packs": 4,
        "sdm_enabled": True,
        "continuous_a": 25,
        "overload_a": 32,
        "charge_control": True,
        "battery_kwh": 20.48,
        "fallback_h": 24,
        "v_min": 200,
        "fan_control": True,
    }
    cfg = build_config(options, entry.subentries.values(), 5)
    base = cfg["devices"][0]
    for name, (_, preset) in TEMPLATES.items():
        extra = {"id": name, "name": name, "class": preset["class"]}
        if "stages" in preset:
            extra["stages"] = preset["stages"]
        cfg["devices"].append({**base, **extra})
    cfg["devices"][0] = {**base, "id": "x"}
    text = json.dumps(cfg, ensure_ascii=False, indent=1) + "\n"
    if os.environ.get("UPDATE_SAMPLE"):
        await hass.async_add_executor_job(SAMPLE.write_text, text)
    assert json.loads(await hass.async_add_executor_job(SAMPLE.read_text)) == json.loads(text)


async def test_act_switches_device(hass, entry, send):
    calls = async_mock_service(hass, "homeassistant", "turn_off")
    await send("act", {"device": "boiler", "on": False})
    assert calls[0].data["entity_id"] == "switch.boiler"


async def test_climate_returns_previous_mode(hass, entry, send):
    modes = async_mock_service(hass, "climate", "set_hvac_mode")
    temps = async_mock_service(hass, "climate", "set_temperature")
    hass.states.async_set("climate.floor", "heat", {"temperature": 28})
    await send("act", {"device": "floor", "on": False})
    hass.states.async_set("climate.floor", "off", {"temperature": 5})
    await send("act", {"device": "floor", "on": True})
    assert [c.data["hvac_mode"] for c in modes] == ["off", "heat"]
    assert temps[0].data["temperature"] == 28


async def test_charge_current(hass, entry, send):
    calls = async_mock_service(hass, "input_number", "set_value")
    await send("act", {"charge_a": 30})
    assert calls[0].data == {"entity_id": "input_number.charge", "value": 30.0}


async def test_states_and_mode(hass, entry, send, sent):
    st = status(entry.runtime_data)
    st["devices"]["boiler"] |= {"state": "shed", "reason": "навантаження 6,3 кВт, межа 6,0 кВт"}
    await send("status", st)
    s = hass.states.get(eid(hass, entry, "boiler_state"))
    assert s.state == "Вимкнено системою" and "6,3" in s.attributes["reason"]
    mode = eid(hass, entry, "boiler_mode")
    data = {"entity_id": mode, "option": "Чекати світла"}
    await hass.services.async_call("select", "select_option", data, blocking=True)
    assert sent("cmd")[-1] == {"op": "mode", "device": "boiler", "mode": "wait_grid", "for_s": None}
    text = hass.states.get(eid(hass, entry, "summary")).attributes["text"]
    assert "Бойлер (навантаження 6,3 кВт" in text


async def test_command_offline_is_an_error(hass, entry):
    with pytest.raises(HomeAssistantError):
        await entry.runtime_data.command("restore_all")


async def test_problem_opens_and_closes(hass, entry, send):
    hub = entry.runtime_data
    await send("status", status(hub, problems=["overload_unresolved"]))
    pid = eid(hass, entry, "problem_overload_unresolved")
    assert hass.states.get(pid).state == "on"
    assert hass.states.get(pid).attributes["severity"] == "critical"
    issues = ir.async_get(hass).issues
    assert any("overload_unresolved" in k[1] for k in issues)
    await send("status", status(hub))
    assert hass.states.get(pid).state == "off"
    assert not any("overload_unresolved" in k[1] for k in ir.async_get(hass).issues)
    assert [e["type"] for e in hub.events if e.get("code") == "overload_unresolved"] == [
        "problem_opened",
        "problem_closed",
    ]


async def test_ssq_problem(hass, entry, send):
    ssq = {"value": "not_II", "sure": False, "manual": False}
    await send("status", status(entry.runtime_data, grid=False, ssq=ssq))
    assert "ssq_not_inverter" in entry.runtime_data.problems


async def test_events_reach_entities_and_bus(hass, entry, send):
    seen = []
    hass.bus.async_listen(f"{DOMAIN}_event", seen.append)
    ev = {"type": "shed", "device": "boiler", "message": "Бойлер вимкнено: пік", "load_w": 7000}
    await send("event", ev)
    state = hass.states.get(eid(hass, entry, "boiler_events"))
    assert state.attributes["event_type"] == "shed" and state.attributes["load_w"] == 7000
    assert hass.states.get(eid(hass, entry, "events")).attributes["event_type"] == "shed"
    assert hass.states.get(eid(hass, entry, "floor_events")).state == "unknown"
    assert seen[0].data["device_name"] == "Бойлер"


async def test_outage_report(hass, entry, send):
    rep = {"type": "outage_ended", "duration_s": 61260, "battery_kwh": 7.6, "min_soc": 56}
    rep |= {"peak_w": 3222, "shed_s": {"boiler": 600}, "levels": [], "packs": []}
    await send("event", rep)
    a = hass.states.get(eid(hass, entry, "last_outage")).attributes
    assert a["тривалість_год"] == 17.02 and a["вимкнено_хв"] == {"Бойлер": 10}


async def test_fallback_when_controller_is_gone(hass, entry):
    hub = entry.runtime_data
    calls = async_mock_service(hass, "homeassistant", "turn_off")
    hass.states.async_set("sensor.load", "7300")
    hub._started -= 60
    await hub._fallback()
    assert not calls
    await hub._fallback()
    assert calls[0].data["entity_id"] == "switch.boiler"
    assert "резервним захистом" in hub.events[-1]["message"]


async def test_fallback_respects_automation_switch(hass, entry):
    calls = async_mock_service(hass, "homeassistant", "turn_off")
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": eid(hass, entry, "automation")}, blocking=True
    )
    await hass.async_block_till_done()
    calls.clear()
    hub = entry.runtime_data
    hub._started -= 60
    hass.states.async_set("sensor.load", "9000")
    for _ in range(4):
        await hub._fallback()
    assert not calls


async def test_options_need_backup(hass, entry):
    flow = hass.config_entries.options
    r = await flow.async_init(entry.entry_id)
    r = await flow.async_configure(r["flow_id"], {"next_step_id": "limits"})
    good = {"soft_w": 5000, "hard_w": 5800, "peak_w": 10000}
    r = await flow.async_configure(r["flow_id"], good | {"hard_w": 4000})
    assert r["errors"] == {"base": "limits_order"}
    with patch("custom_components.load_manager.config_flow.async_backup", side_effect=OSError):
        r = await flow.async_configure(r["flow_id"], good)
    assert r["errors"] == {"base": "backup_failed"}
    assert "soft_w" not in entry.options
    r = await flow.async_configure(r["flow_id"], good)
    assert r["type"] == "create_entry" and entry.options["soft_w"] == 5000
    assert entry.options["sig_load_w"] == "sensor.load"
    await hass.async_block_till_done()


async def test_add_device_and_restore_backup(hass, entry):
    subs = hass.config_entries.subentries
    r = await subs.async_init((entry.entry_id, "device"), context={"source": "user"})
    first = {"name": "Посудомийка", "template": "dishwasher", "actuator": "switch.dish"}
    r = await subs.async_configure(r["flow_id"], first)
    assert r["step_id"] == "rules"
    rules = {"power": {}, "outage": {"grid_only": True}, "defer": {}, "timing": {}}
    r = await subs.async_configure(r["flow_id"], rules)
    assert r["type"] == "create_entry"
    await hass.async_block_till_done()
    cfg = entry.runtime_data.config["devices"][-1]
    assert cfg["grid_only"] is True and cfg["class"] == "deferrable"
    assert cfg["interruptible"] is False and cfg["stages"]["stages"]

    flow = hass.config_entries.options
    r = await flow.async_init(entry.entry_id)
    r = await flow.async_configure(r["flow_id"], {"next_step_id": "backups"})
    name = r["data_schema"].schema["backup"].config["options"][0]["value"]
    r = await flow.async_configure(r["flow_id"], {"backup": name})
    assert r["type"] == "create_entry"
    await hass.async_block_till_done()
    assert len(entry.subentries) == 2


async def test_ai_tools(hass, entry, send, sent):
    await send("status", status(entry.runtime_data))
    await send("event", {"type": "shed", "device": "boiler", "message": "Бойлер вимкнено: пік"})
    ctx = llm.LLMContext(platform="t", context=None, language="uk", assistant=None, device_id=None)
    api = await llm.async_get_api(hass, DOMAIN, ctx)

    async def call(name, **args):
        r = await api.async_call_tool(llm.ToolInput(name, args))
        return getattr(r, "data", r)

    assert "Мережа є" in (await call("load_manager_status"))["контролери"][0]["підсумок"]
    ev = await call("load_manager_events", device="бойлер")
    assert ev["події"][0]["message"] == "Бойлер вимкнено: пік"
    await call("load_manager_control", device="бойлер", action="on", minutes=30)
    assert sent("cmd")[-1]["for_s"] == 1800
    assert "Уточни" in (await call("load_manager_control", device="чайник", action="on"))["error"]


async def test_unload(hass, entry):
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_assist_intents(hass, entry, send, sent):
    from homeassistant.helpers import intent
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "intent", {})
    await hass.async_block_till_done()
    await send("status", status(entry.runtime_data))
    ev = {"type": "shed", "device": "boiler", "message": "Бойлер вимкнено: пік 12 кВт"}
    await send("event", ev)

    async def say(name, **slots):
        data = {k: {"value": v} for k, v in slots.items()}
        r = await intent.async_handle(hass, "test", name, data)
        return r.speech["plain"]["speech"]

    assert "Мережа є" in await say("LoadManagerSummary")
    assert "пік 12 кВт" in await say("LoadManagerWhy", lm_device="бойлер")
    await say("LoadManagerMode", lm_device="бойлер", mode="wait_grid")
    assert sent("cmd")[-1]["mode"] == "wait_grid"


async def test_assist_sentences_match():
    import yaml
    from hassil.intents import Intents
    from hassil.recognize import recognize

    text = (ROOT / "assist/uk/load_manager.yaml").read_text()
    intents = Intents.from_dict(yaml.safe_load(text))
    for phrase, name, mode in (
        ("увімкни бойлер примусово", "LoadManagerMode", "forced_on"),
        ("запусти посудомийку коли буде світло", "LoadManagerMode", "wait_grid"),
        ("запусти посудомийку зараз", "LoadManagerMode", "start_now"),
        ("що зараз вимкнено і чому", "LoadManagerSummary", None),
        ("скільки протримаємось на акумах", "LoadManagerSummary", None),
        ("чому вимкнувся бойлер", "LoadManagerWhy", None),
    ):
        r = recognize(phrase, intents)
        assert r and r.intent.name == name, phrase
        if mode:
            assert r.entities["mode"].value == mode


async def test_meter_entities_and_daily_stats(hass, entry, send):
    options = {**entry.options, "sdm_enabled": True, "v_min": 200, "v_max": 250}
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    hub = entry.runtime_data
    fast = [m for m in hub.config["modbus"] if m["every_s"] == 1]
    assert sorted(m["reg"] for m in fast) == list(range(0, 18, 2))
    values = {"phase1_v": 231.5, "phase1_pf": 0.97, "meter_import_kwh": 1234.5}
    for lo, hi in ((229, 232), (180, 231), (182, 185), (228, 231), (228, 256)):
        await send("status", status(hub, values=values, extremes={"phase1_v": [lo, hi]}))
    day = hub.phase_day["1"]
    assert (day["min"], day["max"], day["dips"], day["swells"]) == (180, 256, 1, 1)
    get = lambda key: hass.states.get(eid(hass, entry, key))
    assert get("phase1_v").state == "231.5" and get("phase1_pf").state == "0.97"
    energy = get("meter_meter_import_kwh")
    assert energy.state == "1234.5"
    assert energy.attributes["state_class"] == "total_increasing"
    assert energy.attributes["device_class"] == "energy"
    assert get("phase1_stable").state == "off" and get("phase1_day_dips").state == "1"
