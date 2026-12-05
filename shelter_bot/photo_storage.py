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
