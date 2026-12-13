"""Клиент VK API для получения фотографий собак из альбомов группы."""

import ipaddress
import logging
import re
import socket
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, TCPConnector
from aiohttp.abc import AbstractResolver
from aiohttp.resolver import ThreadedResolver

logger = logging.getLogger(__name__)

VK_API = "https://api.vk.com/method"
VK_VERSION = "5.131"

# Доверенные хосты CDN, с которых разрешено скачивать фото VK.
VK_PHOTO_HOST_SUFFIXES = ("userapi.com", "vk.com", "vk.me", "vkuser.net")
PHOTO_MAX_BYTES = 10 * 1024 * 1024
PHOTO_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp"}


class VkError(Exception):
    """Ошибка обращения к VK API или загрузки фото."""


class PublicPhotoResolver(AbstractResolver):
    """Резолвер, запрещающий адреса во внутренних сетях (защита от SSRF)."""

    def __init__(self):
        self._resolver = ThreadedResolver()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        answers = await self._resolver.resolve(host, port, family)
        if not answers or any(not ipaddress.ip_address(a["host"]).is_global for a in answers):
            raise VkError("Адрес фото VK недоступен: загрузка из внутренних сетей запрещена.")
        return answers

    async def close(self):
        await self._resolver.close()


def _validate_photo_url(url: str) -> None:
    try:
        if not isinstance(url, str) or len(url) > 8192 or re.search(r"[\\\\\x00-\x20]", url):
            raise ValueError
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or parsed.port not in (None, 443)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or not any(
                host == suffix or host.endswith("." + suffix) for suffix in VK_PHOTO_HOST_SUFFIXES
            )
        ):
            raise ValueError
    except ValueError as exc:
        raise VkError("Ссылка фото VK не прошла проверку безопасности.") from exc


async def download_vk_photo(url: str) -> tuple[bytes, str]:
    """Скачивает фото VK по прямой ссылке; возвращает (байты, mime)."""
    _validate_photo_url(url)
    resolver = PublicPhotoResolver()
    try:
        connector = TCPConnector(resolver=resolver, use_dns_cache=False)
        async with (
            ClientSession(
                connector=connector,
                timeout=ClientTimeout(total=20, connect=5),
                trust_env=False,
                auto_decompress=False,
            ) as session,
            session.get(url, allow_redirects=False) as response,
        ):
            if response.status != 200:
                raise VkError("Не удалось скачать фото VK (HTTP %s)." % response.status)
            if response.content_length is not None and response.content_length > PHOTO_MAX_BYTES:
                raise VkError("Фото VK слишком большое (максимум 10 МБ).")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise VkError("Неподдерживаемое кодирование фото VK.")
            mime = response.content_type.split(";")[0].strip().lower()
            if mime not in PHOTO_CONTENT_TYPES:
                raise VkError("Неподдерживаемый формат фото VK: %s." % mime)
            content = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                if len(content) + len(chunk) > PHOTO_MAX_BYTES:
                    raise VkError("Фото VK слишком большое (максимум 10 МБ).")
                content.extend(chunk)
            if not content:
                raise VkError("Фото VK пустое.")
            return bytes(content), mime
    except (ClientError, TimeoutError, OSError) as exc:
        raise VkError("Не удалось скачать фото VK: %s." % type(exc).__name__) from exc
    finally:
        await resolver.close()

def _largest_photo_url(item: dict) -> str | None:
    sizes = item.get("sizes") or []
    if not sizes:
        return None
    return max(sizes, key=lambda s: (s.get("width", 0), s.get("height", 0))).get("url")


class VkPhotoClient:
    def __init__(self, access_token: str, group_id: str):
        token = (access_token or "").strip()
        group = (group_id or "").strip()
        if not token or not str(group).lstrip("-"):
            raise VkError("VK не настроен: укажите VK_ACCESS_TOKEN и VK_GROUP_ID")
        self.access_token = token
        self.owner_id = group if group.startswith("-") else "-" + group

    async def _call(self, method: str, params: dict) -> dict:
        payload = {k: v for k, v in (params or {}).items() if v is not None}
        payload["v"] = VK_VERSION
        payload["access_token"] = self.access_token
        try:
            async with ClientSession(timeout=ClientTimeout(total=20), trust_env=False) as session:
                async with session.get(f"{VK_API}/{method}", params=payload) as response:
                    data = await response.json(content_type=None)
        except (ClientError, TimeoutError, OSError, ValueError) as exc:
            raise VkError("VK %s: сетевая ошибка (%s)." % (method, type(exc).__name__)) from exc
        if isinstance(data, dict) and data.get("error"):
            err = data["error"]
            raise VkError("VK %s: %s" % (method, err.get("error_msg", err)))
        return (data or {}).get("response") or {}

    async def find_album_id(self, title: str, max_pages: int = 5) -> int | None:
        target = (title or "").casefold().strip()
        if not target:
            return None
        for page in range(max_pages):
            data = await self._call(
                "photos.getAlbums",
                {"owner_id": self.owner_id, "need_covers": 1, "count": 100, "offset": page * 100},
            )
            items = data.get("items") or []
            for album in items:
                if str(album.get("title", "")).casefold().strip() == target:
                    return int(album["id"])
            if len(items) < 100:
                break
        return None

    async def latest_photo_url(self, album_id: int) -> str | None:
        data = await self._call(
            "photos.get",
            {"owner_id": self.owner_id, "album_id": album_id, "count": 1, "rev": 1},
        )
        items = data.get("items") or []
        if not items:
            return None
        return _largest_photo_url(items[0])

