#!/usr/bin/env python3
"""Підписи інтерфейсу. Один список на обидві мови: система говорить українською."""
import json
from pathlib import Path

INPUT = {
    "continuous_a": "Тривалий струм фази",
    "input_window_s": "Усереднювати тривалий струм за",
    "overload_a": "Короткочасно допустимий струм",
    "overload_s": "Скільки може тривати перевищення",
}
F = {
    "signals": ("Джерела сигналів", "Звідки брати дані в HA. Порожнє поле означає, що сигналу немає.", {
        "sig_load_w": "Навантаження квартири (Вт)", "sig_grid": "Мережа є / немає",
        "sig_soc": "Заряд акумуляторів (%)", "sig_grid_v": "Напруга мережі (В)",
        "sig_grid_hz": "Частота мережі (Гц)", "sig_grid_w": "Потужність із мережі (Вт)",
        "sig_input_a": "Струм фази вводу (А)", "sig_charge_a": "Струм заряду від мережі (керування)",
        "sig_next_outage": "Наступне відключення за графіком",
        "sig_next_power_on": "Наступне ввімкнення за графіком"},
        {"sig_input_a": "Якщо порожньо, рахується з потужності й напруги мережі."}),
    "limits": ("Межі інвертора", "", {
        "soft_w": "М'яка межа", "soft_window_s": "Скільки терпіти понад м'яку",
        "hard_w": "Жорстка межа", "hard_window_s": "Скільки терпіти понад жорстку",
        "peak_w": "Пікова межа: діяти негайно", "restore_margin_w": "Запас для повернення",
        "restore_hold_s": "Скільки запас має триматись", "settle_s": "Чекати на результат команди"},
        {"settle_s": "Порожньо: 5 с напряму, 12 с через HA."}),
    "input": ("Ввід і заряд", "Без тривалого струму захист вводу вимкнений.", {
        **INPUT, "charge_control": "Керувати струмом заряду", "charge_max_a": "Найбільший струм заряду",
        "charge_min_a": "Найменший струм заряду", "charge_step_a": "Крок",
        "charge_interval_s": "Підвищувати не частіше ніж раз на"},
        {"charge_control": "Спершу зменшується заряд, потім вимикаються пристрої."}),
    "grid": ("Мережа", "", {
        "lost_confirm_s": "Вважати відключенням після", "stable_min": "Мережа стабільна після",
        "v_min": "Найменша напруга", "v_max": "Найбільша напруга",
        "hz_min": "Найменша частота", "hz_max": "Найбільша частота"},
        {"lost_confirm_s": "Коротша перерва — це перемикання фази."}),
    "outage": ("Робота без мережі", "", {
        "battery_kwh": "Ємність акумуляторів", "cutoff_soc": "Відсічка інвертора",
        "critical_w": "Критичне навантаження", "fallback_h": "Тривалість відключення, коли графіка немає",
        "auto_levels": "Вмикати рівні економії заздалегідь"},
        {"battery_kwh": "Потрібна для прогнозу й бюджету.",
         "auto_levels": "Коли за прогнозом заряду не вистачить."}),
    "alerts": ("Проблеми й сповіщення", "Порожнє поле — перевірка вимкнена.", {
        "low_soc": "Низький заряд", "automation_off_h": "Нагадати, що автоматика вимкнена, через",
        "pack_cell_mv": "Розбіг комірок у паку", "pack_soc_diff": "Розбіг заряду між паками",
        "pack_t_min": "Найнижча температура пака", "pack_t_max": "Найвища температура пака",
        "notify": "Куди сповіщати", "notify_severity": "Сповіщати від рівня",
        "notify_repeat_min": "Повторювати через"}, {"notify_repeat_min": "0 — не повторювати."}),
    "direct": ("Пряме читання та інше", "Для RS485, підключеного до контролера.", {
        "deye_enabled": "Deye: шина 1", "deye_slave": "Адреса Deye", "deye_packs": "Кількість паків",
        "sdm_enabled": "SDM72D-M: шина 2", "sdm_slave": "Адреса лічильника",
        "fan_control": "Керувати вентиляторами шафи", "fan_on_c": "Вмикати вентилятори від",
        "fan_full_c": "Повні оберти від", "fan_min_pct": "Найменші оберти",
        "prefer_direct": "Прямі дані важливіші за HA", "fallback": "Резервний захист у HA",
        "backups_keep": "Скільки копій зберігати"},
        {"fallback": "Працює, коли контролер офлайн і автоматика ввімкнена."}),
}
ERRORS = {
    "limits_order": "Межі мають зростати: м'яка, жорстка, пікова",
    "overload_order": "Короткочасний струм має бути більшим за тривалий",
    "charge_order": "Найменший струм заряду більший за найбільший",
    "range_order": "Нижня межа має бути меншою за верхню",
    "backup_failed": "Не вдалося зробити бекап, зміну скасовано",
    "restore_failed": "Не вдалося відновити копію",
    "exists": "Таке вже є",
    "same_time": "Початок і кінець збігаються",
    "bad_stages": "Стадії описано неправильно",
}


def step(title, desc, data, hints=None):
    out = {"title": title, "description": desc, "data": data, "data_description": hints or {}}
    return {k: v for k, v in out.items() if v}


def both(s):
    return {"user": s, "reconfigure": s}


def sub(name, add, steps):
    return {"entry_type": name, "initiate_flow": {"user": add, "reconfigure": "Змінити"}, "step": steps,
            "error": ERRORS, "abort": {"reconfigure_successful": "Збережено"}}


def sec(name, data, hints=None):
    return {k: v for k, v in {"name": name, "data": data, "data_description": hints}.items() if v}


rules = {"title": "Правила", "sections": {
    "power": sec("Потужність і пріоритет", {
        "nominal_w": "Паспортна потужність", "class": "Що дозволено", "priority": "Пріоритет",
        "interruptible": "Можна розривати під час роботи", "power_cycle_safe": "Вмикається сам після розриву"},
        {"priority": "Менший вимикається першим."}),
    "outage": sec("Коли немає світла", {
        "grid_only": "Працювати лише від мережі", "min_soc_island": "Без мережі працювати від заряду",
        "pre_outage_min": "Увімкнути до відключення за"},
        {"grid_only": "Вимикається, щойно зникло світло, за будь-якого заряду. Повертається, коли мережа стабільна."}),
    "defer": sec("Відкладений запуск", {
        "defer_min_soc": "Лише від заряду", "defer_profile": "Лише в профілі часу",
        "defer_margin_min": "Запас до наступного відключення", "program_min": "Тривалість програми"},
        {"program_min": "Порожньо: береться вивчена."}),
    "timing": sec("Час і стадії", {
        "min_on_s": "Не вимикати після ввімкнення", "min_off_s": "Не повертати після вимкнення",
        "max_switches_per_hour": "Найбільше перемикань за годину", "auto_restore": "Повертати автоматично",
        "stages": "Стадії роботи"})}}
T = {
    "title": "Load Manager",
    "config": {
        "step": {"user": step("Load Manager", "Назва вузла має збігатися з назвою в контролері.", {"node": "Вузол"})},
        "abort": {"already_configured": "Такий вузол уже додано"},
    },
    "options": {
        "step": {
            "init": {"title": "Налаштування", "menu_options": {**{k: v[0] for k, v in F.items()}, "backups": "Бекапи"}},
            **{k: step(*v) for k, v in F.items()},
            "backups": step("Бекапи", "Поточні налаштування спершу теж збережуться.", {"backup": "Відновити копію"}),
        },
        "error": ERRORS,
        "abort": {"no_backups": "Копій ще немає"},
    },
    "config_subentries": {
        "device": sub("Пристрій", "Додати пристрій", {
            **both(step("Пристрій", "Шаблон заповнює лише поля форми, режимів він не вмикає.", {
                "name": "Назва", "template": "Шаблон", "actuator": "Чим керувати", "power_entity": "Датчик потужності"})),
            "rules": rules}),
        "economy_level": sub("Рівень економії", "Додати рівень економії", both(step("Рівень економії", "Діє, коли немає мережі.", {
            "soc_below": "Заряд нижче", "hysteresis": "Скасувати, коли заряд вищий на", "devices": "Вимкнути"}))),
        "time_profile": sub("Профіль часу", "Додати профіль часу", both(step("Профіль часу", "Порожні поля — як у загальних налаштуваннях.", {
            "name": "Назва", "from": "Від", "to": "До", **INPUT, "charge_max_a": "Найбільший струм заряду",
            "blocked": "Не вмикати автоматично"}))),
    },
    "issues": {"problem": {"title": "{message}", "description": "{message}. Проблема зникне сама, коли мине причина."}},
    "services": {},
}
DEV = {"device_id": ("Пристрій", "Пристрій Load Manager.")}
DUR = {"duration": ("Тривалість", "За замовчуванням 1 година.")}
SERVICES = {
    "force_on": ("Примусово ввімкнути", "Тримає пристрій увімкненим, за потреби вимикає інші.", {**DEV, **DUR}),
    "force_off": ("Примусово вимкнути", "Система не вмикатиме пристрій.", {**DEV, **DUR}),
    "cancel": ("Скасувати режим", "Повертає пристрій в автоматичний режим.", DEV),
    "defer_until_grid": ("Чекати світла", "Запустить пристрій, коли мережа буде стабільна.", DEV),
    "start_now": ("Запустити зараз", "Запускає, навіть якщо програма не встигне до відключення.", DEV),
    "reset_learning": ("Скинути вивчене", "Забуває тривалість програми й потужність стадій.", DEV),
    "set_priority": ("Змінити пріоритет", "Менший вимикається першим.", {**DEV, "value": ("Пріоритет", "Від 0 до 100.")}),
    "set_shed_level": ("Увімкнути рівень економії", "Діє й з мережею. 0 — скасувати.", {"level": ("Рівень", "Номер рівня.")}),
    "restore_all": ("Повернути все", "Скасовує всі примусові режими й ручний рівень економії.", {}),
    "backup_config": ("Зробити бекап", "Зберігає копію налаштувань.", {}),
    "summary": ("Підсумок", "Короткий текст про поточний стан.", {}),
    "check_resume": ("Перевірити відновлення програми",
                     "Вимикає й вмикає живлення та перевіряє, чи програма продовжилась. Запускай під час роботи.",
                     {**DEV, "pause": ("Пауза", "Скільки тримати вимкненим.")}),
}
SEL = {"device_id": "device:\n          integration: load_manager", "duration": "duration:", "pause": "duration:",
       "value": "number:\n          min: 0\n          max: 100", "level": "number:\n          min: 0\n          max: 50"}
yaml = ""
for name, (title, desc, fields) in SERVICES.items():
    T["services"][name] = {"name": title, "description": desc,
                           "fields": {k: {"name": a, "description": b} for k, (a, b) in fields.items()}}
    yaml += f"{name}:\n" + ("  fields:\n" if fields else "")
    for k in fields:
        need = "      required: true\n" if k in ("device_id", "value", "level") else ""
        yaml += f"    {k}:\n{need}      selector:\n        {SEL[k]}\n"
root = Path(__file__).parent.parent / "custom_components/load_manager"
for lang in ("uk", "en"):
    (root / f"translations/{lang}.json").write_text(json.dumps(T, ensure_ascii=False, indent=2) + "\n")
(root / "services.yaml").write_text(yaml)
