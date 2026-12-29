"""Сталі та шаблони."""

DOMAIN = "load_manager"
PLATFORMS = ["binary_sensor", "event", "number", "select", "sensor", "switch"]

SUB_DEVICE = "device"
SUB_LEVEL = "economy_level"
SUB_PROFILE = "time_profile"

MODES = {
    "auto": "Авто",
    "forced_on": "Примусово ввімкнено",
    "forced_off": "Примусово вимкнено",
    "wait_grid": "Чекати світла",
}
STATES = {
    "on": "Працює",
    "off": "Вимкнено вручну",
    "shed": "Вимкнено системою",
    "deferred": "Відкладено",
    "restoring": "Очікує повернення",
    "unknown": "Невідомо",
}

# Сигнал: (назва, чи вимірюється вік даних)
SIGNALS = {
    "load_w": "Навантаження квартири, Вт",
    "grid": "Мережа є / немає",
    "soc": "Заряд акумуляторів, %",
    "grid_v": "Напруга мережі, В",
    "grid_hz": "Частота мережі, Гц",
    "grid_w": "Потужність із мережі, Вт",
    "input_a": "Струм фази вводу, А",
    "charge_a": "Струм заряду від мережі, А",
    "next_outage": "Наступне відключення за графіком",
    "next_power_on": "Наступне ввімкнення за графіком",
}
# Для них важливо, коли саме прийшов вимір.
TIMED = ("load_w", "grid_w", "input_a")

DEVICE_EVENTS = [
    "shed",
    "restored",
    "forced_off_safety",
    "turned_on",
    "turned_off",
    "deferred_started",
    "deferred_blocked",
    "pre_outage_started",
    "device_finished",
    "command_failed",
    "resume_checked",
]
SYSTEM_EVENTS = [
    *DEVICE_EVENTS,
    "outage_started",
    "outage_ended",
    "source_switched",
    "problem_opened",
    "problem_closed",
    "bad_message",
]

# Проблеми контролера: код -> (назва, серйозність)
CONTROLLER_PROBLEMS = {
    "load_unavailable": ("Немає даних навантаження", "critical"),
    "overload_unresolved": ("Перевантаження інвертора", "critical"),
    "input_overload": ("Перевищення межі вводу", "critical"),
    "input_unavailable": ("Немає даних струму вводу", "warning"),
    "not_enough_charge": ("Не вистачить заряду до кінця відключення", "warning"),
}
# Проблеми, які визначає сама інтеграція.
LOCAL_PROBLEMS = {
    "controller_offline": ("Контролер офлайн", "critical"),
    "config_not_applied": ("Конфіг не застосовано", "warning"),
    "ssq_not_inverter": ("Квартира без живлення: перевести SSQ в II", "critical"),
    "low_soc": ("Низький заряд", "warning"),
    "automation_off": ("Автоматика вимкнена", "info"),
    "no_direct_source": ("Немає прямого джерела даних", "warning"),
    "schedule_unavailable": ("Графік відключень недоступний", "info"),
    "bus_error": ("Помилка шини Modbus", "warning"),
}


def _stage(sid, name, lo, hi, hold=20, locked=False, delta=0):
    return {
        "id": sid,
        "name": name,
        "min_w": lo,
        "max_w": hi,
        "hold_s": hold,
        "locked": locked,
        "priority_delta": delta,
    }


# Шаблон лише заповнює форму. Жоден режим він не вмикає.
TEMPLATES = {
    "normal": ("Звичайне навантаження", {"class": "sheddable"}),
    "critical": ("Критичне", {"class": "critical"}),
    "monitor": ("Лише спостерігати", {"class": "monitor_only"}),
    "boiler": (
        "Бойлер",
        {
            "class": "sheddable",
            "min_off_s": 300,
            "stages": {
                "finish_w": 0.1,
                "finish_s": 86400,
                "stages": [
                    _stage("hold", "Тримає", 0, 50),
                    _stage("heat", "Гріє", 50, 4000, 5),
                ],
            },
        },
    ),
    "climate": ("Кондиціонер", {"class": "sheddable", "min_on_s": 300, "min_off_s": 300}),
    "heating": ("Тепла підлога", {"class": "sheddable", "min_off_s": 120}),
    "washer": (
        "Пральна машина",
        {
            "class": "deferrable",
            "interruptible": False,
            "stages": {
                "finish_w": 4,
                "finish_s": 300,
                "stages": [
                    _stage("pause", "Пауза", 4, 60, 60),
                    _stage("wash", "Прання", 60, 300, 30),
                    _stage("spin", "Віджим", 300, 1000, 20, True),
                    _stage("heat", "Нагрів", 1000, 3000, 15),
                ],
            },
        },
    ),
    "dishwasher": (
        "Посудомийка",
        {
            "class": "deferrable",
            "interruptible": False,
            "stages": {
                "finish_w": 3,
                "finish_s": 600,
                "stages": [
                    _stage("dry", "Сушіння", 3, 30, 60),
                    _stage("wash", "Миття", 30, 500, 30),
                    _stage("heat", "Нагрів", 1000, 3000, 15),
                ],
            },
        },
    ),
    "oven": (
        "Духовка",
        {
            "class": "monitor_only",
            "stages": {
                "finish_w": 100,
                "finish_s": 900,
                "stages": [_stage("heat", "Гріє", 800, 5000, 10)],
            },
        },
    ),
}


def _reg(signal, reg, kind, scale=1, offset=0, every=1, func=3):
    return {
        "signal": signal,
        "func": func,
        "reg": reg,
        "kind": kind,
        "scale": scale,
        "offset": offset,
        "every_s": every,
    }


def deye_registers(packs):
    """Deye SG0xLP1. Основні адреси — з deye_hybrid.yaml (ha-solarman)."""
    out = [
        _reg("load_w", 178, "i16"),
        _reg("grid_w", 169, "i16"),
        _reg("grid_v", 150, "u16", 0.1),
        _reg("grid", 194, "u16"),
        _reg("soc", 184, "u16"),
        _reg("grid_hz", 79, "u16", 0.01, 0, 5),
        _reg("charge_a", 230, "u16", 1, 0, 5),
        _reg("inverter_t", 91, "u16", 0.1, 1000, 10),
    ]
    for i in range(packs):
        # Блоки паків перевірені на живому інверторі 29.12.2026.
        b, p = 10040 + 38 * i, f"pack{i + 1}_"
        out += [
            _reg(p + "v", b, "u16", 0.1, 0, 10),
            _reg(p + "a", b + 1, "i16", -0.1, 0, 10),
            *(_reg(f"{p}t{k + 1}", b + 2 + k, "u16", 0.1, 1000, 10) for k in range(4)),
            _reg(p + "soc", b + 7, "u16", 0.1, 0, 10),
            _reg(p + "cell_max", b + 14, "u16", 1, 0, 10),
            _reg(p + "cell_min", b + 15, "u16", 1, 0, 10),
        ]
    return out


# SDM72D-M версії 2: сигнал -> (адреса, назва, клас, одиниця, період опитування, вмикати одразу).
# Адреси з документації Eastron, протокол V1.1; функція 04, кожне значення — float.
METER_PHASE = {
    "v": (0x00, "Напруга", "voltage", "V", 1, True),
    "a": (0x06, "Струм", "current", "A", 1, True),
    "w": (0x0C, "Потужність", "power", "W", 1, True),
    "va": (0x12, "Повна потужність", "apparent_power", "VA", 5, True),
    "var": (0x18, "Реактивна потужність", "reactive_power", "var", 5, True),
    "pf": (0x1E, "Коефіцієнт потужності", "power_factor", None, 5, True),
}
METER_TOTAL = {
    "meter_w": (0x34, "Потужність", "power", "W", 5, True),
    "meter_va": (0x38, "Повна потужність", "apparent_power", "VA", 5, True),
    "meter_var": (0x3C, "Реактивна потужність", "reactive_power", "var", 5, True),
    "meter_pf": (0x3E, "Коефіцієнт потужності", "power_factor", None, 5, True),
    "meter_hz": (0x46, "Частота", "frequency", "Hz", 5, True),
    "meter_n_a": (0xE0, "Струм нейтралі", "current", "A", 5, True),
    "meter_v12": (0xC8, "Напруга L1–L2", "voltage", "V", 5, True),
    "meter_v23": (0xCA, "Напруга L2–L3", "voltage", "V", 5, True),
    "meter_v31": (0xCC, "Напруга L3–L1", "voltage", "V", 5, True),
    "meter_v_avg": (0x2A, "Середня напруга фаз", "voltage", "V", 5, False),
    "meter_a_avg": (0x2E, "Середній струм", "current", "A", 5, False),
    "meter_a_sum": (0x30, "Сума струмів", "current", "A", 5, False),
    "meter_vll_avg": (0xCE, "Середня лінійна напруга", "voltage", "V", 5, False),
    "meter_import_kwh": (0x48, "Спожито", "energy", "kWh", 60, True),
    "meter_export_kwh": (0x4A, "Віддано", "energy", "kWh", 60, True),
    "meter_total_kwh": (0x156, "Енергія разом", "energy", "kWh", 60, True),
    "meter_kvarh": (0x158, "Реактивна енергія", None, "kvarh", 60, True),
    "meter_net_kwh": (0x18C, "Спожито мінус віддано", None, "kWh", 60, False),
    "meter_trip_kwh": (0x180, "Скидний лічильник: разом", "energy", "kWh", 60, False),
    "meter_trip_import_kwh": (0x184, "Скидний лічильник: спожито", "energy", "kWh", 60, False),
    "meter_trip_export_kwh": (0x186, "Скидний лічильник: віддано", "energy", "kWh", 60, False),
}


def sdm72_registers():
    out = []
    for key, (reg, _, _, _, every, _) in METER_PHASE.items():
        out += [
            _reg(f"phase{i + 1}_{key}", reg + 2 * i, "f32", every=every, func=4) for i in range(3)
        ]
    out += [_reg(k, m[0], "f32", every=m[4], func=4) for k, m in METER_TOTAL.items()]
    return out
