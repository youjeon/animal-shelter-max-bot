"""Тесты чистых функций локализации формул Google Sheets (integrations/sheets.py)."""

import pytest

from shelter_bot.integrations.sheets import _formula_separator, _localize_formula


def test_formula_separator_known_locales():
    assert _formula_separator("ru_RU") == ";"
    assert _formula_separator("en_US") == ","


def test_formula_separator_unsupported_locale():
    with pytest.raises(RuntimeError):
        _formula_separator("de_DE")


def test_localize_formula_english_is_unchanged():
    formula = "=SUM(A1:A3)"
    assert _localize_formula(formula, ",") == formula


def test_localize_formula_replaces_commas_outside_quotes():
    formula = '=COUNTIF(B3:AF3,"*✓*")'
    assert _localize_formula(formula, ";") == '=COUNTIF(B3:AF3;"*✓*")'


def test_localize_formula_keeps_commas_inside_quotes():
    formula = '=SUMIF(A1:A3,"a,b",B1:B3)'
    assert _localize_formula(formula, ";") == '=SUMIF(A1:A3;"a,b";B1:B3)'
