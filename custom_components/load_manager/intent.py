"""Обробники фраз Assist. Самі фрази — в assist/uk/load_manager.yaml."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import intent

from .llm_api import find_device, loaded_hubs

DONE = {
    "forced_on": "{} увімкнено примусово на годину",
    "wait_grid": "{} запуститься, коли буде світло",
    "start_now": "Запускаю: {}",
    "auto": "{} знову в автоматичному режимі",
}


async def async_setup_intents(hass: HomeAssistant) -> None:
    for handler in (Summary(), Mode(), Why()):
        intent.async_register(hass, handler)


class _Handler(intent.IntentHandler):
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        slots = self.async_validate_slots(intent_obj.slots)
        args = {k: v["value"] for k, v in slots.items()}
        response = intent_obj.create_response()
        try:
            response.async_set_speech(await self.answer(intent_obj.hass, args))
        except HomeAssistantError as err:
            response.async_set_speech(str(err))
        return response


class Summary(_Handler):
    intent_type = "LoadManagerSummary"
    description = "Стан живлення: що вимкнено і чому, на скільки вистачить акумуляторів"

    async def answer(self, hass, args) -> str:
        return " ".join(h.summary() for h in loaded_hubs(hass))


class Mode(_Handler):
    intent_type = "LoadManagerMode"
    description = "Змінює режим пристрою в Load Manager"
    slot_schema = {"lm_device": cv.string, "mode": cv.string}

    async def answer(self, hass, args) -> str:
        hub, did, dev = find_device(hass, args["lm_device"])
        mode = args["mode"]
        if mode == "start_now":
            await hub.command("start_now", device=did)
        else:
            span = 3600 if mode.startswith("forced") else None
            await hub.command("mode", device=did, mode=mode, for_s=span)
        return DONE[mode].format(dev["name"])


class Why(_Handler):
    intent_type = "LoadManagerWhy"
    description = "Пояснює, чому пристрій вимкнувся"
    slot_schema = {"lm_device": cv.string}

    async def answer(self, hass, args) -> str:
        hub, did, dev = find_device(hass, args["lm_device"])
        kinds = ("shed", "forced_off_safety", "turned_off")
        for e in reversed(hub.events):
            if e.get("device") == did and e["type"] in kinds:
                return f"О {e['time'][11:16]}: {e['message']}"
        return f"{dev['name']}: система його не вимикала"
