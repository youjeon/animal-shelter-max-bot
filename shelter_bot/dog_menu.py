"""Чистые функции для меню «Собаки»: сортировка, фильтры и маркеры статуса.

Функции не зависят от БД и SDK мессенджера, поэтому покрываются unit-тестами
без поднятия всего приложения.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

BOOKED_MARK = "🔵"
STALE_MARK = "🟡"
STALE_DAYS = 14  # порог «давно не гуляла» для жёлтой пометки

_SECTOR_RE = re.compile(r"^\s*(?:Сектор|Sector)\s*(\d+)\s*$", re.IGNORECASE)


def shelter_of(dog: dict) -> str:
    """Приют из поля sector («Новый приют · Сектор N» → «Новый приют»)."""
    value = str(dog.get("sector") or "")
    return value.split(" · ", 1)[0].strip() or "—"


def section_of(dog: dict) -> str:
    """Сектор (часть после « · ») либо пустая строка для старого приюта."""
    parts = str(dog.get("sector") or "").split(" · ", 1)
    return parts[1].strip() if len(parts) > 1 else ""


def _sortable(value) -> tuple:
    """Ключ сортировки: числа раньше слов и в числовом порядке, слова по алфавиту."""
    text = str(value or "").strip()
    try:
        return (0, int(text), "")
    except ValueError:
        return (1, 0, text.casefold())


def _section_key(value) -> tuple:
    """Сектор: «Сектор 0..N» сортируются числом, остальные — по алфавиту после них."""
    text = str(value or "").strip()
    match = _SECTOR_RE.match(text)
    if match:
        return (0, int(match.group(1)), "")
    return (1, 0, text.casefold())


def location_key(dog: dict) -> tuple:
    return (
        shelter_of(dog),
        _section_key(section_of(dog)),
        _sortable(dog.get("enclosure")),
        str(dog.get("name") or "").casefold(),
    )


def name_key(dog: dict) -> tuple:
    return (str(dog.get("name") or "").casefold(), dog.get("id") or 0)


def is_stale(dog: dict, today: date, days: int = STALE_DAYS) -> bool:
    """True, если собака никогда не гуляла или не гуляла более `days` дней.

    Кошки (kind == CAT) не участвуют: для них это визиты, а не выгул.
    """
    if dog.get("kind") == "CAT":
        return False
    last = dog.get("last_walk_date")
    if not last:
        return True
    if isinstance(last, str):
        last = date.fromisoformat(last)
    return last < today - timedelta(days=days)


def marks(dog: dict, near_booked: set, today: date) -> str:
    """Префикс-маркеры: 🔵 занята сегодня/завтра, 🟡 давно не гуляла, 🐱 кошка."""
    parts = []
    if dog.get("id") in near_booked:
        parts.append(BOOKED_MARK)
    if is_stale(dog, today):
        parts.append(STALE_MARK)
    if dog.get("kind") == "CAT":
        parts.append("🐱")
    return " ".join(parts) + " " if parts else ""


def distinct_shelters(dogs: list[dict]) -> list[str]:
    return sorted({shelter_of(d) for d in dogs})


def distinct_sections(dogs: list[dict], shelter: str | None) -> list[str]:
    result = set()
    for dog in dogs:
        if shelter is not None and shelter_of(dog) != shelter:
            continue
        result.add(section_of(dog))
    return sorted(result, key=_section_key)


def distinct_enclosures(
    dogs: list[dict], shelter: str | None, section: str | None
) -> list[str]:
    result = set()
    for dog in dogs:
        if shelter is not None and shelter_of(dog) != shelter:
            continue
        if section is not None and section_of(dog) != section:
            continue
        result.add(str(dog.get("enclosure") or "") or "—")
    return sorted(result, key=_sortable)


def matches_location(
    dog: dict, shelter: str | None, section: str | None, enclosure: str | None
) -> bool:
    if shelter is not None and shelter_of(dog) != shelter:
        return False
    if section is not None and section_of(dog) != section:
        return False
    if enclosure is not None and str(dog.get("enclosure") or "") != enclosure:
        return False
    return True
