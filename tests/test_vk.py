"""Тесты чистых функций модуля integrations/vk.py."""

import pytest

from shelter_bot.integrations.vk import VkError, _largest_photo_url, _validate_photo_url


def test_validate_accepts_userapi_cdn():
    _validate_photo_url("https://sun9-12.userapi.com/impg/abc.jpg")


def test_validate_accepts_vk_com():
    _validate_photo_url("https://vk.com/photo.jpg")


def test_validate_rejects_http_scheme():
    with pytest.raises(VkError):
        _validate_photo_url("http://sun9-12.userapi.com/a.jpg")


def test_validate_rejects_non_string():
    with pytest.raises(VkError):
        _validate_photo_url(None)


def test_validate_rejects_foreign_host():
    with pytest.raises(VkError):
        _validate_photo_url("https://example.com/a.jpg")


def test_validate_rejects_credentials():
    with pytest.raises(VkError):
        _validate_photo_url("https://user:pass@vk.com/a.jpg")


def test_validate_rejects_fragment():
    with pytest.raises(VkError):
        _validate_photo_url("https://vk.com/a.jpg#frag")


def test_largest_picks_by_dimensions():
    item = {
        "sizes": [
            {"type": "s", "width": 75, "height": 75, "url": "small.jpg"},
            {"type": "x", "width": 600, "height": 400, "url": "large.jpg"},
            {"type": "m", "width": 130, "height": 100, "url": "medium.jpg"},
        ]
    }
    assert _largest_photo_url(item) == "large.jpg"


def test_largest_missing_dimensions_count_as_zero():
    assert _largest_photo_url({"sizes": [{"type": "m", "url": "only_url.jpg"}]}) == "only_url.jpg"


def test_largest_empty_or_missing_sizes_returns_none():
    assert _largest_photo_url({}) is None
    assert _largest_photo_url({"sizes": []}) is None
    assert _largest_photo_url({"sizes": None}) is None
