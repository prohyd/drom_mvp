from __future__ import annotations

import re
from datetime import date, datetime

from app.core.regions import REGIONS

_NAME_PART = re.compile(r"^[а-яе]+(?:-[а-яе]+)?$")
_INN = re.compile(r"^\d{12}$")
_VEHICLE_ID = re.compile(r"^[A-ZА-Я0-9-]{3,20}$")


def normalize_name(value: object, *, required: bool = True) -> str | None:
    if value is None:
        if required:
            raise ValueError("Укажите часть ФИО")
        return None
    normalized = " ".join(str(value).strip().lower().replace("ё", "е").split())
    if not normalized and not required:
        return None
    if not 2 <= len(normalized) <= 64:
        raise ValueError("Часть ФИО должна содержать от 2 до 64 символов")
    parts = normalized.split(" ")
    if any(not _NAME_PART.fullmatch(part) for part in parts):
        raise ValueError("Используйте русские буквы; двойную фамилию можно написать через дефис")
    return " ".join("-".join(piece.capitalize() for piece in part.split("-")) for part in parts)


def parse_birth_date(value: object) -> date:
    if isinstance(value, date):
        parsed = value
    else:
        try:
            parsed = datetime.strptime(str(value).strip(), "%d.%m.%Y").date()
        except ValueError as exc:
            raise ValueError("Дату рождения укажите в формате ДД.ММ.ГГГГ") from exc
    if parsed.year < 1900 or parsed > date.today():
        raise ValueError("Укажите корректную прошедшую дату рождения")
    return parsed


def normalize_regions(value: object) -> list[str]:
    if not isinstance(value, list | tuple):
        raise ValueError("Выберите хотя бы один регион")
    result: list[str] = []
    for item in value:
        code = str(item).strip()
        if code not in REGIONS:
            raise ValueError("Неизвестный код региона")
        if code not in result:
            result.append(code)
    if not result:
        raise ValueError("Выберите хотя бы один регион")
    if "-1" in result and len(result) > 1:
        raise ValueError("«Все регионы» нельзя сочетать с отдельными регионами")
    if len(result) > 10:
        raise ValueError("За одну проверку можно выбрать не более 10 регионов")
    return result


def normalize_inn(value: object) -> str | None:
    normalized = re.sub(r"[\s-]", "", str(value or ""))
    if not normalized:
        return None
    if not _INN.fullmatch(normalized):
        raise ValueError("ИНН физического лица должен содержать 12 цифр")
    return normalized


def normalize_vehicle_id(value: object) -> str | None:
    normalized = re.sub(r"\s+", "", str(value or "")).upper().replace("Ё", "Е")
    if not normalized:
        return None
    if not _VEHICLE_ID.fullmatch(normalized):
        raise ValueError("Госномер или VIN: от 3 до 20 букв, цифр или дефисов")
    return normalized


def normalize_city(value: object) -> str | None:
    normalized = " ".join(str(value or "").strip().split())
    if not normalized:
        return None
    if len(normalized) > 100:
        raise ValueError("Название города слишком длинное")
    return normalized
