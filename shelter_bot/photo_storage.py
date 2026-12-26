import io
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_PHOTO_PIXELS = 25_000_000


class PhotoValidationError(ValueError):
    pass


def prepare_photo(content, *, max_bytes=MAX_PHOTO_BYTES, max_pixels=MAX_PHOTO_PIXELS):
    if not isinstance(content, bytes) or not content:
        raise PhotoValidationError("Отправьте фотографию в формате JPEG, PNG или WebP.")
    if len(content) > max_bytes:
        raise PhotoValidationError("Фотография слишком большая: максимум 10 МБ.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content), formats=("JPEG", "PNG", "WEBP")) as probe:
                if probe.width * probe.height > max_pixels:
                    raise PhotoValidationError("Слишком высокое разрешение фотографии.")
                if getattr(probe, "n_frames", 1) != 1:
                    raise PhotoValidationError("Нужна обычная фотография без анимации.")
                probe.verify()
            with Image.open(io.BytesIO(content), formats=("JPEG", "PNG", "WEBP")) as source:
                source.load()
                transposed = ImageOps.exif_transpose(source)
                alpha = "A" in transposed.getbands() or "transparency" in transposed.info
                normalized = transposed.convert("RGBA" if alpha else "RGB")
                normalized.info.clear()
                output = io.BytesIO()
                normalized.save(output, "PNG" if alpha else "JPEG", quality=90)
                result = output.getvalue()
    except PhotoValidationError:
        raise
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise PhotoValidationError(
            "Не удалось прочитать фото. Отправьте JPEG, PNG или WebP."
        ) from exc
    if len(result) > max_bytes:
        raise PhotoValidationError("После обработки фото превышает 10 МБ. Уменьшите разрешение.")
    return result, "image/png" if alpha else "image/jpeg"


SCHEME_MAX_BYTES = 10 * 1024 * 1024
SCHEME_MAX_DIM = 7680
_SCHEME_MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


def prepare_scheme(content, *, max_bytes=SCHEME_MAX_BYTES, max_dim=SCHEME_MAX_DIM):
    """Проверяет и нормализует загруженную схему приюта, сохраняя формат и прозрачность."""
    if not isinstance(content, bytes) or not content:
        raise PhotoValidationError("Отправьте схему в формате JPEG, PNG или WebP.")
    if len(content) > max_bytes:
        raise PhotoValidationError("Схема слишком большая: максимум 10 МБ.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content), formats=("JPEG", "PNG", "WEBP")) as source:
                fmt = source.format
                if fmt not in _SCHEME_MIME:
                    raise PhotoValidationError("Неподдерживаемый формат схемы.")
                if getattr(source, "n_frames", 1) != 1:
                    raise PhotoValidationError("Нужна обычная схема без анимации.")
                if source.width > max_dim or source.height > max_dim:
                    raise PhotoValidationError(
                        f"Слишком большое разрешение схемы (максимум {max_dim}×{max_dim})."
                    )
                source.load()
                if fmt == "JPEG" and source.mode not in ("RGB", "L"):
                    source = source.convert("RGB")
                source.info.clear()
                output = io.BytesIO()
                if fmt == "PNG":
                    source.save(output, "PNG")
                else:
                    source.save(output, fmt, quality=95)
                result = output.getvalue()
    except PhotoValidationError:
        raise
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise PhotoValidationError(
            "Не удалось прочитать схему. Отправьте JPEG, PNG или WebP."
        ) from exc
    if len(result) > max_bytes:
        raise PhotoValidationError("После обработки схема превышает 10 МБ. Уменьшите разрешение.")
    return result, _SCHEME_MIME[fmt]

