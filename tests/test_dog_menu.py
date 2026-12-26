"""Тесты чистых функций меню «Собаки» (dog_menu.py)."""

from datetime import date, timedelta

from shelter_bot.dog_menu import (
    distinct_enclosures,
    distinct_sections,
    distinct_shelters,
    is_stale,
    location_key,
    marks,
    matches_location,
    name_key,
    section_of,
    shelter_of,
)


def _dog(name, sector, enclosure, *, last_walk_date=None, kind="DOG", dog_id=1):
    return {
        "id": dog_id,
        "name": name,
        "sector": sector,
        "enclosure": enclosure,
        "kind": kind,
        "last_walk_date": last_walk_date,
    }


def test_shelter_of_new():
    assert shelter_of(_dog("Буран", "Новый приют · Сектор 5", "3")) == "Новый приют"


def test_shelter_of_old():
    assert shelter_of(_dog("Буран", "Старый приют", "Ближние")) == "Старый приют"


def test_section_of_new():
    assert section_of(_dog("Буран", "Новый приют · Сектор 5", "3")) == "Сектор 5"


def test_section_of_old_is_empty():
    assert section_of(_dog("Буран", "Старый приют", "Ближние")) == ""


def test_is_stale_never_walked():
    assert is_stale(_dog("Буран", "s", "e"), date(2026, 12, 27)) is True


def test_is_stale_more_than_two_weeks():
    last = (date(2026, 12, 27) - timedelta(days=15)).isoformat()
    assert is_stale(_dog("Буран", "s", "e", last_walk_date=last), date(2026, 12, 27)) is True


def test_is_stale_recent_not_stale():
    assert is_stale(_dog("Буран", "s", "e", last_walk_date="2026-12-20"), date(2026, 12, 27)) is False


def test_is_stale_cat_is_not_stale():
    assert is_stale(_dog("Кот", "s", "e", kind="CAT"), date(2026, 12, 27)) is False


def test_marks_booked():
    dog = _dog("Буран", "s", "e", last_walk_date="2026-12-20", dog_id=7)
    assert "🔵" in marks(dog, {7}, date(2026, 12, 27))


def test_marks_stale():
    assert "🟡" in marks(_dog("Буран", "s", "e"), set(), date(2026, 12, 27))


def test_marks_cat():
    dog = _dog("Кот", "s", "e", kind="CAT", last_walk_date="2026-12-20")
    assert "🐱" in marks(dog, set(), date(2026, 12, 27))


def test_marks_empty():
    dog = _dog("Буран", "s", "e", last_walk_date="2026-12-20")
    assert marks(dog, set(), date(2026, 12, 27)) == ""


def test_distinct_shelters():
    dogs = [
        _dog("a", "Новый приют · Сектор 0", "1"),
        _dog("b", "Старый приют", "Ближние"),
    ]
    assert distinct_shelters(dogs) == ["Новый приют", "Старый приют"]


def test_distinct_sections_numeric_order():
    dogs = [
        _dog("a", "Новый приют · Сектор 10", "1"),
        _dog("b", "Новый приют · Сектор 2", "1"),
    ]
    sections = distinct_sections(dogs, "Новый приют")
    assert sections[0] == "Сектор 2"
    assert "Сектор 10" in sections


def test_distinct_sections_old_is_empty():
    assert distinct_sections([_dog("a", "Старый приют", "Ближние")], "Старый приют") == [""]


def test_distinct_enclosures_numeric_order():
    dogs = [
        _dog("a", "Новый приют · Сектор 0", "10"),
        _dog("b", "Новый приют · Сектор 0", "2"),
    ]
    assert distinct_enclosures(dogs, "Новый приют", "Сектор 0") == ["2", "10"]


def test_matches_location():
    dog = _dog("a", "Новый приют · Сектор 5", "3")
    assert matches_location(dog, "Новый приют", "Сектор 5", "3") is True
    assert matches_location(dog, "Старый приют", None, None) is False
    assert matches_location(dog, None, None, "999") is False
    assert matches_location(dog, None, None, None) is True


def test_name_key_casefold():
    assert name_key(_dog("буран", "s", "e"))[0] == name_key(_dog("Буран", "s", "e"))[0]


def test_location_key_numeric_enclosure_order():
    assert location_key(_dog("a", "Новый приют · Сектор 0", "10")) > location_key(
        _dog("b", "Новый приют · Сектор 0", "2")
    )
