"""Інструменти для ШІ: доступні в Assist і через MCP-сервер HA."""

from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm

from .const import DOMAIN, MODES, STATES

PROMPT = (
    "Load Manager керує навантаженням квартири: захищає інвертор, вимикає й повертає пристрої, "
    "рахує, на скільки вистачить акумуляторів. На питання «чому вимкнулось» спершу бери події. "
    "Відповідай причиною з даних, не вигадуй."
)


def loaded_hubs(hass):
    from . import hubs

    if not (found := hubs(hass)):
        raise HomeAssistantError("Load Manager не налаштовано")
    return found


def find_device(hass, name: str):
    want = name.casefold().strip()
    every = [(h, i, d) for h in loaded_hubs(hass) for i, d in h.devices.items()]
    exact = [x for x in every if want in (x[1], x[2]["name"].casefold())]
    found = exact or [x for x in every if want in x[2]["name"].casefold()]
    if len(found) == 1:
        return found[0]
    names = ", ".join(x[2]["name"] for x in (found or every))
    raise HomeAssistantError(f"Уточни пристрій. Є: {names}")


class _Tool(llm.Tool):
    integration = DOMAIN

    async def async_call(self, hass, tool_input, llm_context):
        try:
            return await self.run(hass, self.parameters(tool_input.tool_args))
        except (HomeAssistantError, vol.Invalid) as err:
            return {"error": str(err)}


class StatusTool(_Tool):
    name = "load_manager_status"
    description = (
        "Поточний стан: мережа, навантаження, заряд, прогноз автономності, "
        "що вимкнено і чому, проблеми, дані кожного акумулятора."
    )

    async def run(self, hass, args) -> dict[str, Any]:
        out = []
        for h in loaded_hubs(hass):
            s = h.status
            devices = {
                h.devices[i]["name"]: {
                    "стан": STATES.get(d["state"]),
                    "режим": MODES.get(d["mode"]),
                    "причина": d["reason"],
                    "стадія": d["stage"],
                    "до_кінця_хв": d["left_s"] and round(d["left_s"] / 60),
                }
                for i, d in s.get("devices", {}).items()
                if i in h.devices
            }
            out.append(
                {
                    "підсумок": h.summary(),
                    "прогноз": s.get("forecast"),
                    "пристрої": devices,
                    "акумулятори": h.packs(),
                    "проблеми": list(h.problems.values()),
                }
            )
        return {"контролери": out}


class EventsTool(_Tool):
    name = "load_manager_events"
    description = (
        "Останні події з часом і причиною: що вимкнулось, повернулось, коли зникало світло. "
        "Для питань «чому о 22:14 вимкнувся бойлер»."
    )
    parameters = vol.Schema(
        {
            vol.Optional("device", description="Назва пристрою"): str,
            vol.Optional("limit", default=30): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
        }
    )

    async def run(self, hass, args) -> dict[str, Any]:
        if "device" in args:
            hub, did, _ = find_device(hass, args["device"])
            events = [e for e in hub.events if e.get("device") == did]
        else:
            events = [e for h in loaded_hubs(hass) for e in h.events]
        keep = ("time", "type", "message", "load_w", "soc")
        last = sorted(events, key=lambda e: e["time"])[-args["limit"] :]
        return {"події": [{k: e[k] for k in keep if e.get(k) is not None} for e in last]}


class OutageTool(_Tool):
    name = "load_manager_last_outage"
    description = "Звіт про останнє відключення світла, включно з кожним акумулятором."

    async def run(self, hass, args) -> dict[str, Any]:
        reports = [h.last_outage for h in loaded_hubs(hass) if h.last_outage]
        return {"звіти": reports} if reports else {"відповідь": "Відключень ще не записано"}


class ControlTool(_Tool):
    name = "load_manager_control"
    description = (
        "Керує пристроєм. on — примусово ввімкнути, off — примусово вимкнути (за замовчуванням "
        "на 60 хв), wait_grid — запустити, коли буде світло, start_now — запустити зараз, навіть "
        "якщо програма не встигне до відключення, auto — повернути автоматику."
    )
    parameters = vol.Schema(
        {
            vol.Required("device", description="Назва пристрою"): str,
            vol.Required("action"): vol.In(["on", "off", "wait_grid", "start_now", "auto"]),
            vol.Optional("minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
        }
    )

    async def run(self, hass, args) -> dict[str, Any]:
        hub, did, dev = find_device(hass, args["device"])
        action = args["action"]
        if action == "start_now":
            await hub.command("start_now", device=did)
        else:
            mode = {"on": "forced_on", "off": "forced_off"}.get(action, action)
            span = args.get("minutes", 60) * 60 if mode.startswith("forced") else None
            await hub.command("mode", device=did, mode=mode, for_s=span)
        note = "" if hub.option("automation") else " Автоматика вимкнена, команда не виконається."
        return {"відповідь": f"{dev['name']}: команду надіслано.{note}"}


class LoadManagerAPI(llm.API):
    async def async_get_api_instance(self, llm_context: llm.LLMContext) -> llm.APIInstance:
        tools = [StatusTool(), EventsTool(), OutageTool(), ControlTool()]
        return llm.APIInstance(self, PROMPT, llm_context, tools)


@callback
def async_setup_llm(hass: HomeAssistant) -> None:
    llm.async_register_api(hass, LoadManagerAPI(hass=hass, id=DOMAIN, name="Load Manager"))
