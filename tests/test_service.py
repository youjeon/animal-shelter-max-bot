"""Тесты чистых функций модуля service.py."""

from datetime import date, timedelta

from shelter_bot.service import CONFIRM_WINDOW_DAYS, confirm_window_ok


def test_window_accepts_today():
    today = date(2026, 12, 27)
    assert confirm_window_ok(today, today) is True


def test_window_accepts_exactly_days_ago():
    today = date(2026, 12, 27)
    assert confirm_window_ok(today - timedelta(days=CONFIRM_WINDOW_DAYS), today) is True


def test_window_rejects_too_old():
    today = date(2026, 12, 27)
    assert confirm_window_ok(today - timedelta(days=CONFIRM_WINDOW_DAYS + 1), today) is False


def test_window_rejects_future():
    today = date(2026, 12, 27)
    assert confirm_window_ok(today + timedelta(days=1), today) is False
