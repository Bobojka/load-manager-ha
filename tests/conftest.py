import json

import pytest
from homeassistant.config_entries import ConfigSubentryData
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message

DOMAIN = "load_manager"


@pytest.fixture(name="mock_bluetooth_adapters")
def _no_bluetooth():
    """Фікстура плагіна чекає іншої версії habluetooth, а Bluetooth тут не потрібен."""


@pytest.fixture
def expected_lingering_timers():
    """Таймер лишає фіктивний клієнт MQTT, а не інтеграція."""
    return True


@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations, mqtt_mock):
    return mqtt_mock


def device(did, name, **kw):
    data = {"id": did, "name": name, "template": "normal", "class": "sheddable", "priority": 10}
    return ConfigSubentryData(
        data={**data, **kw}, subentry_type="device", title=name, unique_id=did
    )


@pytest.fixture
def options():
    return {
        "automation": True,
        "sig_load_w": "sensor.load",
        "sig_soc": "sensor.soc",
        "sig_grid": "binary_sensor.grid",
        "sig_charge_a": "input_number.charge",
    }


@pytest.fixture
async def entry(hass, options):
    hass.states.async_set("sensor.load", "900")
    hass.states.async_set("sensor.soc", "77")
    hass.states.async_set("binary_sensor.grid", "on")
    hass.states.async_set("switch.boiler", "on")
    hass.states.async_set("sensor.boiler_w", "2000")
    e = MockConfigEntry(
        domain=DOMAIN,
        data={"node": "main"},
        unique_id="main",
        title="Load Manager",
        options=options,
        subentries_data=[
            device("boiler", "Бойлер", actuator="switch.boiler", power_entity="sensor.boiler_w"),
            device("floor", "Підлога", actuator="climate.floor", nominal_w=800, priority=5),
        ],
    )
    e.add_to_hass(hass)
    assert await hass.config_entries.async_setup(e.entry_id)
    await hass.async_block_till_done()
    yield e
    await hass.config_entries.async_unload(e.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def send(hass):
    async def _send(topic, data):
        async_fire_mqtt_message(hass, f"lm/main/{topic}", json.dumps(data))
        await hass.async_block_till_done()

    return _send


@pytest.fixture
def sent(mqtt_mock):
    def _sent(topic):
        calls = mqtt_mock.async_publish.call_args_list
        return [json.loads(c.args[1]) for c in calls if c.args[0] == f"lm/main/{topic}"]

    return _sent


def status(hub, **kw):
    dev = {
        "state": "on",
        "mode": "auto",
        "reason": None,
        "stage": None,
        "left_s": None,
        "learned": {},
    }
    return {
        "ready": True,
        "version": hub.config["version"],
        "grid": True,
        "grid_stable": True,
        "load_w": 900.0,
        "headroom_w": 4600.0,
        "level": 0,
        "problems": [],
        "direct_load": False,
        "ssq": {"value": "II", "sure": True, "manual": False},
        "sources": {"load_w": "ha"},
        "devices": {"boiler": dict(dev), "floor": dict(dev)},
        **kw,
    }
