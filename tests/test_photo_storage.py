"""Тесты валидации и нормализации фотографий (photo_storage.py)."""

import io

import pytest
from PIL import Image

from shelter_bot.photo_storage import PhotoValidationError, prepare_photo


def _png(mode="RGB"):
    buf = io.BytesIO()
    color = (255, 0, 0) if mode == "RGB" else (255, 0, 0, 255)
    Image.new(mode, (8, 8), color=color).save(buf, format="PNG")
    return buf.getvalue()


def test_prepare_photo_rgb_returns_jpeg():
    data, mime = prepare_photo(_png("RGB"))
    assert mime == "image/jpeg"
    assert data


def test_prepare_photo_rgba_returns_png():
    data, mime = prepare_photo(_png("RGBA"))
    assert mime == "image/png"
    assert data


def test_prepare_photo_rejects_empty_content():
    with pytest.raises(PhotoValidationError):
        prepare_photo(b"")


def test_prepare_photo_rejects_non_image():
    with pytest.raises(PhotoValidationError):
        prepare_photo(b"this is not an image")


def test_prepare_photo_rejects_non_bytes():
    with pytest.raises(PhotoValidationError):
        prepare_photo("not-bytes")
