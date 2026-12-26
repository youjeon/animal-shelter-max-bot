from __future__ import annotations

import ipaddress
import logging
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from aiohttp import ClientError, ClientSession, ClientTimeout, TCPConnector
from aiohttp.abc import AbstractResolver
from aiohttp.resolver import ThreadedResolver
from maxapi import Dispatcher
from maxapi.enums.chat_type import ChatType
from maxapi.enums.upload_type import UploadType
from maxapi.exceptions.base import MaxError
from maxapi.types.attachments.buttons import CallbackButton
from maxapi.types.attachments.image import Image
from maxapi.types.input_media import InputMediaBuffer
from maxapi.utils.inline_keyboard import InlineKeyboardBuilder

from shelter_bot.dog_menu import (
    distinct_enclosures,
    distinct_sections,
    distinct_shelters,
    is_stale,
    location_key,
    marks,
    matches_location,
    name_key,
)
from shelter_bot.service import CONFIRM_WINDOW_DAYS, DomainError, SCHEME_KEYS

logger = logging.getLogger(__name__)
Button = tuple[str, str]
PAGE_SIZE = 8
SCHEME_TITLES = {"new": "Новый приют", "old": "Старый приют"}
PHOTO_MAX_BYTES = 10 * 1024 * 1024
PHOTO_HOST_SUFFIXES = ("max.ru", "oneme.ru", "mycdn.me")


class PublicPhotoResolver(AbstractResolver):
    def __init__(self):
        self._resolver = ThreadedResolver()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        answers = await self._resolver.resolve(host, port, family)
        if not answers or any(not ipaddress.ip_address(a["host"]).is_global for a in answers):
            raise DomainError("Адрес фото недоступен: загрузка из внутренних сетей запрещена.")
        return answers

    async def close(self):
        await self._resolver.close()


def _validate_photo_url(url: str) -> None:
    host = "неизвестен"
    try:
        if not isinstance(url, str) or len(url) > 8192 or re.search(r"[\\\x00-\x20]", url):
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
                host == suffix or host.endswith("." + suffix) for suffix in PHOTO_HOST_SUFFIXES
            )
        ):
            raise ValueError
    except ValueError as exc:
        safe_host = host if re.fullmatch(r"[a-z0-9.-]{1,253}", host) else "некорректный"
        logger.warning("Отклонён недоверенный сервер фото MAX: %s", safe_host)
        raise DomainError(
            "Ссылка фото не принадлежит доверенному серверу MAX. "
            "Пришлите изображение через вложение в MAX."
        ) from exc


async def download_max_photo(url: str) -> bytes:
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
                raise DomainError("Не удалось загрузить фото. Отправьте его повторно.")
            if response.content_length is not None and response.content_length > PHOTO_MAX_BYTES:
                raise DomainError("Фото слишком большое. Максимальный размер — 10 МБ.")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise DomainError(
                    "Неподдерживаемое кодирование фото. Отправьте JPEG, PNG или WebP."
                )
            if response.content_type not in {"image/jpeg", "image/png", "image/webp"}:
                raise DomainError("Неподдерживаемый формат фото. Отправьте JPEG, PNG или WebP.")
            content = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                if len(content) + len(chunk) > PHOTO_MAX_BYTES:
                    raise DomainError("Фото слишком большое. Максимальный размер — 10 МБ.")
                content.extend(chunk)
            if not content:
                raise DomainError("Фото пустое. Отправьте его повторно.")
            return bytes(content)
    except (ClientError, TimeoutError) as exc:
        raise DomainError("Не удалось загрузить фото. Отправьте его повторно.") from exc
    finally:
        await resolver.close()


@dataclass
class View:
    text: str
    buttons: list[list[Button]] = field(default_factory=list)
    photo_content: bytes | None = None
    photo_mime: str | None = None


class BotController:
    def __init__(
        self,
        service: Any,
        settings: Any,
        *,
        today: Callable[[], date] | None = None,
        photo_loader: Callable[[str], Awaitable[bytes]] | None = None,
    ):
        self.service = service
        self.settings = settings
        self.today = today or (
            lambda: datetime.now(ZoneInfo(getattr(settings, "timezone", "Europe/Moscow"))).date()
        )
        self.inputs: dict[int, dict] = {}
        self.dogs_menu: dict[int, dict] = {}
        self.photo_loader = photo_loader or download_max_photo

    @staticmethod
    def _back(text: str) -> View:
        return View(text, [[("Главное меню", "home")]])

    @staticmethod
    def _id(value: str) -> int:
        if not re.fullmatch(r"[1-9][0-9]{0,18}", value):
            raise ValueError
        result = int(value)
        if result >= 2**63:
            raise ValueError
        return result

    @staticmethod
    def _page(value: str) -> int:
        if not re.fullmatch(r"[0-9]{1,6}", value):
            raise ValueError
        return int(value)

    def _date(self, value: str) -> date:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        result = date.fromisoformat(value)
        if (
            not self.today()
            <= result
            <= self.today() + timedelta(days=getattr(self.settings, "booking_horizon_days", 60))
        ):
            raise DomainError("Выберите дату от сегодня в пределах доступного периода записи.")
        return result

    async def _profile(self, user_id: int, *, admin: bool = False) -> dict | None:
        profile = await self.service.profile(user_id)
        if profile and profile["status"] == "BLOCKED":
            raise DomainError("Ваш доступ заблокирован. Обратитесь к администратору приюта.")
        if admin and (not profile or not profile.get("is_admin")):
            raise DomainError("Доступ разрешён только администратору.")
        return profile

    def _home(self, profile: dict) -> View:
        rows = [
            [("Собаки", "doglist")],
            [("Записаться на выгул", "/walk")],
            [("Мои записи", "/my_walks"), ("Подтвердить выгул", "/confirm")],
            [("Настройки", "/settings"), ("Помощь", "/help")],
        ]
        if profile.get("is_admin"):
            rows.append([("Администрирование", "admin")])
        return View(f"Здравствуйте, {profile['full_name']}! Выберите действие.", rows)

    async def handle_message(
        self, user_id: int, text: str, *, private: bool = True, attachments: list[Any] | None = None
    ) -> View:
        if not private:
            return View("Бот работает только в личном диалоге. Откройте личный чат с ботом.")
        try:
            profile = await self._profile(user_id)
            text = text.strip()
            command = text.split(maxsplit=1)[0].lower() if text else ""
            if command == "/id":
                return self._back(f"Ваш MAX user_id: {user_id}")
            if command in {"/cancel", "/start"}:
                self.inputs.pop(user_id, None)
            if attachments and not command.startswith("/"):
                state = self.inputs.get(user_id)
                if state is None or state.get("kind") == "photo":
                    return await self._receive_photo(user_id, attachments)
                if state.get("kind") == "scheme":
                    return await self._receive_scheme(user_id, attachments)
            if profile is None:
                self.inputs[user_id] = {"kind": "register"}
                if command.startswith("/") or not text:
                    return View(
                        "Добро пожаловать! Напишите ваше имя и фамилию для регистрации.",
                        [[("Мой MAX ID", "/id")]],
                    )
                return await self._input(user_id, text)
            if command.startswith("/"):
                self.inputs.pop(user_id, None)
                return await self._command(user_id, command, profile)
            if user_id in self.inputs:
                if self.inputs[user_id]["kind"] == "photo":
                    return self._photo_prompt(
                        self.inputs[user_id]["dog_id"],
                        "Пришлите одно фото как изображение, а не ссылку или файл.",
                    )
                if self.inputs[user_id]["kind"] == "scheme":
                    return self._scheme_prompt(
                        user_id, "Пришлите одну схему как изображение, а не ссылку или файл."
                    )
                return await self._input(user_id, text)
            return self._back("Не понял сообщение. Выберите действие в меню или отправьте /help.")
        except DomainError as exc:
            return self._back(str(exc))
        except ValueError:
            return self._back(
                "Некорректное значение. Проверьте ввод или начните заново через меню."
            )

    async def _command(self, uid: int, command: str, profile: dict) -> View:
        if command == "/id":
            return self._back(f"Ваш MAX user_id: {uid}")
        if command in {"/start", "/cancel"}:
            return self._home(profile)
        if command == "/help":
            return self._back(
                "Выберите дату, собаку и нажмите «Записаться». После выгула подтвердите прогулку. "
                "Отменить активную запись можно в разделе «Мои записи». Даты — по Москве.\n"
                "/walk — запись; /my_walks — мои записи; /confirm — подтверждение; "
                "/settings — имя; /cancel — отменить ввод; /id — ваш MAX ID."
            )
        if command == "/walk":
            today = self.today()
            days = min(7, getattr(self.settings, "booking_horizon_days", 60) + 1)
            rows = [
                [
                    (
                        (today + timedelta(days=i)).strftime("%d.%m.%Y"),
                        f"date:{today + timedelta(days=i)}:0",
                    )
                ]
                for i in range(days)
            ]
            rows.extend([[("Другая дата", "custom_date")], [("Главное меню", "home")]])
            return View("Выберите дату выгула (Москва):", rows)
        if command in {"/my_walks", "/confirm"}:
            return await self._walks(uid, command == "/confirm", 0)
        if command == "/settings":
            return View(
                f"Ваше имя: {profile['full_name']}",
                [[("Изменить имя", "rename")], [("Главное меню", "home")]],
            )
        if command == "/admin":
            await self._profile(uid, admin=True)
            return self._admin()
        return self._back("Неизвестная команда. Откройте меню или отправьте /help.")

    def _admin(self) -> View:
        return View(
            "Меню администратора",
            [
                [("Собаки", "dogs:0"), ("Добавить собаку", "add")],
                [("Волонтёры", "volunteers:0")],
                [("Загрузить фото собак", "photo_list:0")],
                [("Схема приюта", "scheme_admin")],
                [("Отчёт за месяц", "report")],
                [("Синхронизация таблицы", "sync")],
                [("Главное меню", "home")],
            ],
        )

    async def handle_callback(self, user_id: int, payload: str, *, private: bool = True) -> View:
        if not private:
            return View("Бот работает только в личном диалоге. Откройте личный чат с ботом.")
        try:
            profile = await self._profile(user_id)
            if payload == "/id":
                return self._back(f"Ваш MAX user_id: {user_id}")
            if not profile:
                return await self.handle_message(user_id, "/start")
            if not isinstance(payload, str) or len(payload) > 256:
                raise ValueError
            self.inputs.pop(user_id, None)
            if payload.startswith("/"):
                return await self._command(user_id, payload, profile)
            if payload == "home":
                return self._home(profile)
            if payload == "rename":
                self.inputs[user_id] = {"kind": "rename"}
                return self._back("Напишите новое имя и фамилию. /cancel — отменить ввод.")
            if payload == "custom_date":
                self.inputs[user_id] = {"kind": "date"}
                return self._back("Напишите дату в формате ДД.ММ.ГГГГ. /cancel — отменить ввод.")
            if payload == "doglist":
                return await self._dogs_menu(user_id)
            if payload == "adhoc":
                return await self._adhoc_dogs(user_id, 0)
            if payload == "dogscheme":
                return await self._scheme_view(user_id)
            if payload.startswith("dogscheme:"):
                return await self._scheme_card(user_id, payload.split(":", 1)[1])
            if payload.startswith("dogcard:"):
                dog_id = self._id(payload.split(":", 1)[1])
                dog = await self.service.dog(user_id, dog_id)
                return await self._card(
                    user_id,
                    dog,
                    [
                        [("Записаться на выгул", "/walk")],
                        [("К списку собак", "doglist")],
                    ],
                )
            if payload in {"dogsort:name", "dogsort:location"}:
                state = self.dogs_menu.setdefault(user_id, self._default_dogs_state())
                state["sort"] = payload.split(":", 1)[1]
                state["page"] = 0
                return await self._dogs_menu(user_id)
            if payload in {"dogfilt:all", "dogfilt:stale", "dogfilt:location"}:
                state = self.dogs_menu.setdefault(user_id, self._default_dogs_state())
                state["filter"] = payload.split(":", 1)[1]
                state["shelter"] = state["section"] = state["enclosure"] = None
                state["page"] = 0
                return await self._dogs_menu(user_id)
            if payload.startswith("dogpage:"):
                state = self.dogs_menu.setdefault(user_id, self._default_dogs_state())
                state["page"] = self._page(payload.split(":", 1)[1])
                return await self._dogs_menu(user_id)
            if payload.startswith("dogloc:"):
                _, level, index = payload.split(":")
                await self._set_location(user_id, level, int(index))
                return await self._dogs_menu(user_id)
            if payload == "dogclear":
                state = self.dogs_menu.setdefault(user_id, self._default_dogs_state())
                state["shelter"] = state["section"] = state["enclosure"] = None
                state["page"] = 0
                return await self._dogs_menu(user_id)
            parts = payload.split(":")
            action = parts[0]
            if action == "adhoc_list" and len(parts) == 2:
                return await self._adhoc_dogs(user_id, self._page(parts[1]))
            if action == "adhoc_dog" and len(parts) == 2:
                return await self._adhoc_date_menu(user_id, self._id(parts[1]))
            if action == "adhoc_date" and len(parts) == 3:
                return await self._confirm_adhoc(
                    user_id, self._id(parts[1]), self._confirm_date(parts[2])
                )
            if action == "adhoc_custom" and len(parts) == 2:
                dog_id = self._id(parts[1])
                await self.service.dog(user_id, dog_id)
                self.inputs[user_id] = {"kind": "adhoc_date", "dog_id": dog_id}
                return self._back(
                    f"Напишите дату в формате ДД.ММ.ГГГГ (за последние {CONFIRM_WINDOW_DAYS} дней). "
                    "/cancel — отменить."
                )
            if action == "date" and len(parts) == 3:
                day, page = self._date(parts[1]), self._page(parts[2])
                dogs = await self.service.available_dogs(user_id, day)
                rows = [
                    [
                        (
                            f"{'🐱 ' if dog.get('kind') == 'CAT' else ''}{dog['name']}"[:100],
                            f"dog:{dog['id']}:{day}",
                        )
                    ]
                    for dog in self._slice(dogs, page)
                ]
                rows += self._nav(len(dogs), page, f"date:{day}")
                rows += [[("Выбрать другую дату", "/walk")], [("Главное меню", "home")]]
                return View(
                    f"Свободные собаки и кошки на {day:%d.%m.%Y}:"
                    if dogs
                    else f"На {day:%d.%m.%Y} свободных нет.",
                    rows,
                )
            if action in {"dog", "book"} and len(parts) == 3:
                dog_id, day = self._id(parts[1]), self._date(parts[2])
                if action == "book":
                    booking = await self.service.book(user_id, dog_id, day)
                    dog = await self.service.dog(user_id, dog_id)
                    return View(
                        f"Вы записаны: {booking.get('dog_name', dog['name'])}, {day:%d.%m.%Y}.\n"
                        f"Сектор: {dog['sector']}, вольер: {dog['enclosure']}.\n"
                        f"Где найти: {dog.get('location_note') or 'Уточните у сотрудника приюта'}",
                        [[("Мои записи", "/my_walks")], [("Главное меню", "home")]],
                    )
                dog = await self.service.dog(user_id, dog_id)
                return await self._card(
                    user_id,
                    dog,
                    [
                        [("Записаться", f"book:{dog_id}:{day}")],
                        [("К списку собак", f"date:{day}:0")],
                    ],
                )
            if action in {"walks", "confirmable"} and len(parts) == 2:
                return await self._walks(user_id, action == "confirmable", self._page(parts[1]))
            if action in {"review", "cancel_review"} and len(parts) == 2:
                booking_id = self._id(parts[1])
                walk = next(
                    (w for w in await self.service.my_walks(user_id) if w["id"] == booking_id), None
                )
                if walk is None or walk["status"] != "BOOKED":
                    raise DomainError("Активная запись не найдена. Обновите список прогулок.")
                question = "Подтвердить выгул" if action == "review" else "Отменить запись"
                rows = (
                    [
                        [("Да, выгуляли", f"complete:{booking_id}")],
                        [("Не смог, отменить запись", f"cancel_review:{booking_id}")],
                    ]
                    if action == "review"
                    else [[("Да, отменить запись", f"cancel:{booking_id}")]]
                )
                return View(
                    f"{question}: {walk['dog_name']}, {walk['walk_date']}?",
                    rows + [[("Назад к записям", "/my_walks")]],
                )
            if action in {"complete", "cancel"} and len(parts) == 2:
                booking_id = self._id(parts[1])
                if action == "complete":
                    await self.service.complete(user_id, booking_id)
                    return View(
                        "Прогулка подтверждена. Спасибо!",
                        [[("Мои записи", "/my_walks")], [("Главное меню", "home")]],
                    )
                await self.service.cancel(user_id, booking_id)
                return View(
                    "Запись отменена.", [[("Мои записи", "/my_walks")], [("Главное меню", "home")]]
                )
            await self._profile(user_id, admin=True)
            return await self._admin_callback(user_id, parts)
        except DomainError as exc:
            return self._back(str(exc))
        except (ValueError, IndexError):
            return self._back(
                "Кнопка недействительна или устарела. Выберите действие заново в меню."
            )

    @staticmethod
    def _slice(items: list, page: int) -> list:
        if page and page * PAGE_SIZE >= len(items):
            raise ValueError
        return items[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]

    @staticmethod
    def _nav(total: int, page: int, prefix: str) -> list[list[Button]]:
        buttons = []
        if page:
            buttons.append(("← Назад", f"{prefix}:{page - 1}"))
        if (page + 1) * PAGE_SIZE < total:
            buttons.append(("Далее →", f"{prefix}:{page + 1}"))
        return [buttons] if buttons else []

    @staticmethod
    def _years(n: int) -> str:
        n = int(n)
        if 11 <= n % 100 <= 14:
            return "лет"
        last = n % 10
        if last == 1:
            return "год"
        if 2 <= last <= 4:
            return "года"
        return "лет"

    async def _card(self, uid: int, dog: dict, buttons: list[list[Button]]) -> View:
        has_source = dog.get("has_photo") or bool(dog.get("vk_album_url"))
        photo = await self.service.get_dog_photo(uid, dog["id"]) if has_source else None
        lines = [
            dog["name"],
            f"Вид: {'Кошки' if dog.get('kind') == 'CAT' else 'Собака'}",
            f"Сектор: {dog['sector']}",
            f"Вольер: {dog['enclosure']}",
            f"Где найти: {dog.get('location_note') or 'Уточните у сотрудника приюта'}",
        ]
        if dog.get("birth_year"):
            age = max(0, self.today().year - dog["birth_year"])
            lines.append(f"Возраст: ≈ {age} {self._years(age)}")
        lines.append(f"Последняя прогулка: {dog.get('last_walk_date') or 'Пока нет'}")
        if dog.get("vk_album_url"):
            lines.append(f"Альбом VK: {dog['vk_album_url']}")
        lines.append(f"Статус: {'В архиве' if dog['status'] == 'ARCHIVED' else 'Активна'}")
        if not photo:
            lines.append("Фото пока отсутствует.")
        return View(
            "\n".join(lines),
            buttons + [[("Главное меню", "home")]],
            photo[0] if photo else None,
            photo[1] if photo else None,
        )

    async def _walks(self, uid: int, confirmable: bool, page: int) -> View:
        walks = await self.service.my_walks(uid, confirmable=confirmable)
        rows: list[list[Button]] = []
        lines = ["Прогулки для подтверждения:" if confirmable else "Ваши записи:"]
        labels = {"BOOKED": "Записан", "COMPLETED": "Подтверждён", "CANCELLED": "Отменён"}
        for walk in self._slice(walks, page):
            lines.append(
                f"{walk['dog_name']} · {walk['walk_date']} · "
                f"{labels.get(walk['status'], walk['status'])}"
            )
            if walk["status"] == "BOOKED":
                if date.fromisoformat(walk["walk_date"]) <= self.today():
                    rows.append(
                        [(f"Подтвердить: {walk['dog_name']}"[:100], f"review:{walk['id']}")]
                    )
                rows.append(
                    [(f"Отменить: {walk['dog_name']}"[:100], f"cancel_review:{walk['id']}")]
                )
        if not walks:
            lines.append("Пока записей нет.")
        rows += self._nav(len(walks), page, "confirmable" if confirmable else "walks")
        if confirmable:
            rows.append([("Подтвердить без записи", "adhoc")])
        rows += [[("Записаться", "/walk")], [("Главное меню", "home")]]
        return View("\n".join(lines), rows)

    async def _admin_callback(self, uid: int, parts: list[str]) -> View:
        action = parts[0]
        if parts == ["admin"]:
            return self._admin()
        if parts == ["add"]:
            self.inputs[uid] = {"kind": "add", "data": {}, "step": 0}
            return self._back("Добавление собаки. Напишите имя. /cancel — отменить.")
        if action == "dogs" and len(parts) == 2:
            page = self._page(parts[1])
            dogs = await self.service.dogs(uid, include_archived=True)
            rows = [
                [
                    (
                        f"{'[Архив] ' if d['status'] == 'ARCHIVED' else ''}{'🐱 ' if d.get('kind') == 'CAT' else ''}{d['name']}"[:100],
                        f"manage:{d['id']}",
                    )
                ]
                for d in self._slice(dogs, page)
            ]
            return View(
                "Собаки:" if dogs else "Список собак пуст.",
                rows
                + self._nav(len(dogs), page, "dogs")
                + [[("Добавить", "add")], [("Админ-меню", "admin")]],
            )
        if action == "manage" and len(parts) == 2:
            dog_id = self._id(parts[1])
            dog = await self.service.dog(uid, dog_id)
            rows = [
                [(label, f"edit:{dog_id}:{key}")]
                for key, label in (
                    ("name", "Имя"),
                    ("sector", "Сектор"),
                    ("enclosure", "Вольер"),
                    ("location_note", "Описание места"),
                    ("birth_year", "Год рождения"),
                    ("vk_album_url", "Альбом VK"),
                )
            ]
            if dog["status"] == "ARCHIVED":
                rows.append([("Восстановить", f"restore:{dog_id}")])
            else:
                rows.append([("В архив", f"archive:{dog_id}")])
            rows += [
                [("Загрузить / заменить фото", f"photo:{dog_id}")],
            ]
            if self.settings.vk_enabled:
                rows.append([("Обновить из VK-альбома", f"vk_refresh:{dog_id}")])
            rows.append([("Список собак", "dogs:0")])
            return await self._card(uid, dog, rows)
        if action == "edit" and len(parts) == 3:
            dog_id = self._id(parts[1])
            if parts[2] not in {"name", "sector", "enclosure", "location_note", "birth_year", "vk_album_url"}:
                raise ValueError
            await self.service.dog(uid, dog_id)
            prompts = {
                "name": "Напишите новую кличку.",
                "sector": "Напишите новый сектор.",
                "enclosure": "Напишите новый вольер.",
                "location_note": "Напишите новое описание. Для пустого — «-».",
                "birth_year": "Напишите год рождения (например 2020) или «-» для очистки.",
                "vk_album_url": "Вставьте ссылку на альбом VK или «-» для очистки.",
            }
            self.inputs[uid] = {"kind": "edit", "dog_id": dog_id, "field": parts[2]}
            return self._back(prompts[parts[2]])
        if action in {"archive", "force", "restore"} and len(parts) == 2:
            dog_id = self._id(parts[1])
            if action == "restore":
                await self.service.restore_dog(uid, dog_id)
                return View("Собака восстановлена.", [[("Карточка", f"manage:{dog_id}")]])
            try:
                await self.service.archive_dog(uid, dog_id, force=action == "force")
            except DomainError as exc:
                return View(
                    str(exc),
                    [
                        [("Архивировать и отменить будущие записи", f"force:{dog_id}")],
                        [("Оставить активной", f"manage:{dog_id}")],
                    ],
                )
            return View("Собака перемещена в архив.", [[("Список собак", "dogs:0")]])
        if action == "volunteers" and len(parts) == 2:
            page = self._page(parts[1])
            people = await self.service.volunteers(uid)
            rows = [
                [
                    (
                        f"{p['full_name']} · {p.get('completed_count', 0)} прогулок"[:100],
                        f"volunteer:{p['max_user_id']}",
                    )
                ]
                for p in self._slice(people, page)
            ]
            return View(
                "Волонтёры:",
                rows + self._nav(len(people), page, "volunteers") + [[("Админ-меню", "admin")]],
            )
        if action == "volunteer" and len(parts) == 2:
            target = self._id(parts[1])
            detail = await self.service.volunteer_detail(uid, target)
            person = detail["volunteer"]
            blocked = person["status"] == "BLOCKED"
            labels = {"BOOKED": "Записан", "COMPLETED": "Подтверждён", "CANCELLED": "Отменён"}
            lines = [
                person["full_name"],
                f"MAX ID: {target}",
                f"Дата регистрации: {(person.get('registered_at') or 'не сохранена')[:10]}",
                f"Статус: {'Заблокирован' if blocked else 'Активен'}",
                "",
                "📅 Текущие и ближайшие записи:",
            ]
            if detail["upcoming"]:
                for b in detail["upcoming"]:
                    lines.append(f"• {b['dog_name']} — {b['walk_date']} ({labels.get(b['status'], b['status'])})")
            else:
                lines.append("Нет.")
            lines += ["", "🕓 Прошедшие записи:"]
            if detail["past"]:
                for b in detail["past"]:
                    lines.append(f"• {b['dog_name']} — {b['walk_date']} ({labels.get(b['status'], b['status'])})")
            else:
                lines.append("Нет.")
            lines += ["", "📊 Статистика прогулок:"]
            if detail["completed"]:
                for b in detail["completed"]:
                    lines.append(f"• {b['walk_date']} — {b['dog_name']}")
                lines.append(f"Всего подтверждённых: {len(detail['completed'])}")
            else:
                lines.append("Пока нет подтверждённых прогулок.")
            return View(
                "\n".join(lines)[:3900],
                [
                    [
                        (
                            "Разблокировать" if blocked else "Заблокировать",
                            f"unblock:{target}" if blocked else f"block:{target}",
                        )
                    ],
                    [("Назначить администратором", f"grant:{target}")],
                    [("Волонтёры", "volunteers:0")],
                ],
            )
        if action in {"block", "unblock", "grant"} and len(parts) == 2:
            target = self._id(parts[1])
            if action == "grant":
                await self.service.grant_admin(uid, target)
            else:
                await self.service.set_blocked(uid, target, action == "block")
            return View(
                "Права волонтёра обновлены.",
                [[("Волонтёр", f"volunteer:{target}")], [("Админ-меню", "admin")]],
            )
        if (action == "photo_list" and len(parts) == 2) or parts == ["photos", "all"]:
            page = 0 if action == "photos" else self._page(parts[1])
            dogs = await self.service.dogs(uid, include_archived=True)
            rows = [
                [(f"{'📷 ' if d.get('has_photo') else ''}{d['name']}"[:100], f"photo:{d['id']}")]
                for d in self._slice(dogs, page)
            ]
            return View(
                "Выберите собаку для загрузки или замены фото:"
                if dogs
                else "Сначала добавьте собаку.",
                rows
                + self._nav(len(dogs), page, "photo_list")
                + [[("Добавить собаку", "add")], [("Админ-меню", "admin")]],
            )
        if action in {"photo", "photos", "photo_skip"} and len(parts) == 2:
            dog_id = self._id(parts[1])
            await self.service.dog(uid, dog_id)
            if action == "photo_skip":
                return View(
                    "Данные собаки сохранены. Фото можно загрузить позже из её карточки.",
                    [[("Карточка", f"manage:{dog_id}")], [("Админ-меню", "admin")]],
                )
            self.inputs[uid] = {"kind": "photo", "dog_id": dog_id}
            return self._photo_prompt(dog_id)
        if action == "vk_refresh" and len(parts) == 2:
            dog_id = self._id(parts[1])
            await self.service.request_photos(uid, dog_id=dog_id)
            return View(
                "Обновление фото из VK-альбома поставлено в очередь.",
                [[("Карточка", f"manage:{dog_id}")], [("Админ-меню", "admin")]],
            )
        if parts == ["sync"]:
            await self.service.request_sync(uid)
            return View(
                "Синхронизация таблицы поставлена в очередь. "
                "Выполнение зависит от подключения Google Sheets.",
                [[("Админ-меню", "admin")]],
            )
        if parts == ["report"]:
            self.inputs[uid] = {"kind": "report"}
            return View(
                "Введите месяц в формате ММ.ГГГГ или выберите текущий.",
                [[("Текущий месяц", f"report:{self.today():%Y-%m}-01")], [("Админ-меню", "admin")]],
            )
        if action == "report" and len(parts) == 2:
            month = date.fromisoformat(parts[1]).replace(day=1)
            return await self._report(uid, month)
        if parts == ["scheme_admin"]:
            return self._scheme_admin()
        if action == "scheme_manage" and len(parts) == 2:
            key = parts[1]
            if key not in SCHEME_KEYS:
                raise ValueError
            return await self._scheme_manage(uid, key)
        if action == "scheme_upload" and len(parts) == 2:
            key = parts[1]
            if key not in SCHEME_KEYS:
                raise ValueError
            self.inputs[uid] = {"kind": "scheme", "scheme_key": key}
            return self._scheme_prompt(uid)
        raise ValueError

    async def _report(self, uid: int, month: date) -> View:
        report = await self.service.report(
            uid, month, stale_days=getattr(self.settings, "stale_days", 7)
        )
        lines = [f"Отчёт за {month:%m.%Y}", f"Всего прогулок: {report['total']}"]
        if report.get("cat_visits"):
            lines.append(f"Визитов к кошкам: {report['cat_visits']}")
        for key, title, label in (
            ("top_volunteers", "Лучшие волонтёры", "full_name"),
            ("top_dogs", "Самые популярные собаки", "name"),
            ("stale_dogs", "Давно без прогулок", "name"),
        ):
            lines.append(f"\n{title}:")
            items = report.get(key, [])
            for item in items[:15]:
                lines.append(
                    f"{item.get(label, item.get('dog_name', '—'))}: "
                    f"{item.get('completed_count', item.get('count', item.get('last_walk_date') or 'нет прогулок'))}"
                )
            if not items:
                lines.append("Нет данных.")
            if len(items) > 15:
                lines.append(f"Ещё {len(items) - 15}; полный список — в Google Sheets.")
        return View(
            "\n".join(lines)[:3900], [[("Другой месяц", "report")], [("Админ-меню", "admin")]]
        )

    async def _input(self, uid: int, text: str) -> View:
        state = self.inputs[uid]
        kind = state["kind"]
        if kind in {"add", "edit", "report"}:
            await self._profile(uid, admin=True)
        if not text or len(text) > 500:
            raise DomainError("Введите непустое значение длиной до 500 символов.")
        if kind in {"register", "rename"}:
            if len(text) > 150:
                raise DomainError("Имя должно быть не длиннее 150 символов.")
            profile = await (
                self.service.register(uid, text)
                if kind == "register"
                else self.service.rename(uid, text)
            )
            self.inputs.pop(uid, None)
            return self._home(profile)
        if kind == "date":
            day = datetime.strptime(text, "%d.%m.%Y").date()
            self._date(day.isoformat())
            return await self.handle_callback(uid, f"date:{day}:0")
        if kind == "adhoc_date":
            day = datetime.strptime(text, "%d.%m.%Y").date()
            day = self._confirm_date(day.isoformat())
            return await self._confirm_adhoc(uid, state["dog_id"], day)
        if kind == "report":
            month = datetime.strptime(text, "%m.%Y").date().replace(day=1)
            view = await self._report(uid, month)
            self.inputs.pop(uid, None)
            return view
        if kind == "edit":
            field = state["field"]
            value = "" if text == "-" and field in {"location_note", "vk_album_url", "birth_year"} else text
            dog = await self.service.edit_dog(uid, state["dog_id"], **{field: value})
            self.inputs.pop(uid, None)
            return View("Данные собаки обновлены.", [[("Карточка", f"manage:{dog['id']}")]])
        if kind == "add":
            fields = ("name", "sector", "enclosure", "location_note")
            prompts = (
                "Напишите сектор.",
                "Напишите номер вольера.",
                "Опишите, где найти собаку, или отправьте «-».",
            )
            step = state["step"]
            state["data"][fields[step]] = "" if text == "-" and step == 3 else text
            if step < len(fields) - 1:
                state["step"] += 1
                return self._back(prompts[step])
            dog = await self.service.add_dog(uid, **state["data"])
            self.inputs[uid] = {"kind": "photo", "dog_id": dog["id"]}
            return self._photo_prompt(
                dog["id"], "Собака добавлена. Пришлите одно фото или пропустите этот шаг."
            )
        raise ValueError

    @staticmethod
    def _photo_prompt(dog_id: int, text: str | None = None) -> View:
        return View(
            text
            or "Пришлите одно фото собаки как изображение (JPEG, PNG или WebP, до 10 МБ). "
            "Оно сохранится в базе бота. /cancel — отменить загрузку.",
            [
                [("Пропустить, оставить текущее фото", f"photo_skip:{dog_id}")],
                [("Карточка собаки", f"manage:{dog_id}")],
            ],
        )

    async def _receive_photo(self, uid: int, attachments: list[Any]) -> View:
        await self._profile(uid, admin=True)
        state = self.inputs.get(uid)
        if not state or state["kind"] != "photo":
            return View(
                "Сначала выберите собаку для загрузки фото. Если бот перезапускался, "
                "выберите собаку заново.",
                [[("Выбрать собаку", "photo_list:0")]],
            )
        dog_id = state["dog_id"]
        await self.service.dog(uid, dog_id)
        if len(attachments) != 1 or not isinstance(attachments[0], Image):
            return self._photo_prompt(
                dog_id, "Пришлите одно фото как изображение, не файл и не альбом."
            )
        url = getattr(attachments[0].payload, "url", None)
        if not isinstance(url, str) or not url:
            raise DomainError("У фото нет доступной ссылки. Отправьте его ещё раз как изображение.")
        content = await self.photo_loader(url)
        await self.service.set_dog_photo(uid, dog_id, content)
        self.inputs.pop(uid, None)
        return View(
            "Фото сохранено. Оно доступно в карточке собаки и после перезапуска бота.",
            [
                [("Карточка собаки", f"manage:{dog_id}")],
                [("Загрузить другое фото", f"photo:{dog_id}")],
                [("Админ-меню", "admin")],
            ],
        )


    @staticmethod
    def _default_dogs_state() -> dict:
        return {
            "sort": "location",
            "filter": "all",
            "shelter": None,
            "section": None,
            "enclosure": None,
            "page": 0,
        }

    @staticmethod
    def _chunk(buttons: list[Button], size: int = 7) -> list[list[Button]]:
        return [buttons[i : i + size] for i in range(0, len(buttons), size)]

    async def _set_location(self, uid: int, level: str, index: int) -> None:
        dogs, _ = await self.service.dogs_overview(uid, self.today())
        state = self.dogs_menu.setdefault(uid, self._default_dogs_state())
        if level == "shelter":
            options = distinct_shelters(dogs)
            if not 0 <= index < len(options):
                raise ValueError
            state["shelter"] = options[index]
            state["section"] = state["enclosure"] = None
        elif level == "sector":
            options = distinct_sections(dogs, state["shelter"])
            if not options or not any(options) or not 0 <= index < len(options):
                raise ValueError
            state["section"] = options[index]
            state["enclosure"] = None
        elif level == "enclosure":
            options = distinct_enclosures(dogs, state["shelter"], state["section"])
            if not 0 <= index < len(options):
                raise ValueError
            state["enclosure"] = options[index]
        else:
            raise ValueError
        state["page"] = 0


    async def _dogs_menu(self, uid: int) -> View:
        state = self.dogs_menu.setdefault(uid, self._default_dogs_state())
        today = self.today()
        all_dogs, near = await self.service.dogs_overview(uid, today)

        filter_mode = state["filter"]
        shelter = state["shelter"]
        section = state["section"]
        enclosure = state["enclosure"]

        if filter_mode == "stale":
            dogs = [d for d in all_dogs if is_stale(d, today)]
        elif filter_mode == "location":
            dogs = [d for d in all_dogs if matches_location(d, shelter, section, enclosure)]
        else:
            dogs = list(all_dogs)

        sort_key = name_key if state["sort"] == "name" else location_key
        dogs = sorted(dogs, key=sort_key)

        filter_label = {
            "all": "Все",
            "stale": "Требуют прогулки",
            "location": "По расположению",
        }[filter_mode]
        sort_label = "по алфавиту" if state["sort"] == "name" else "по расположению"
        lines = [
            "Собаки приюта",
            f"Фильтр: {filter_label} · Сортировка: {sort_label}",
            "🔵 — занята сегодня/завтра · 🟡 — не гуляла более 2 недель",
        ]

        rows: list[list[Button]] = [
            [
                (f"{'✓ ' if filter_mode == m else ''}{label}", f"dogfilt:{m}")
                for m, label in (
                    ("all", "Все"),
                    ("stale", "Требуют прогулки"),
                    ("location", "По расположению"),
                )
            ],
            [
                (f"{'✓ ' if state['sort'] == m else ''}{label}", f"dogsort:{m}")
                for m, label in (("name", "По алфавиту"), ("location", "По расположению"))
            ],
        ]

        schemes = await self.service.schemes()
        if schemes:
            rows.append([("📐 Схема приюта", "dogscheme")])

        picking_location = False
        if filter_mode == "location":
            if shelter is None:
                shelter_options = distinct_shelters(all_dogs)
                lines.append("Выберите приют:")
                if shelter_options:
                    picking_location = True
                    rows.append(
                        [
                            (f"🏠 {s}", f"dogloc:shelter:{i}")
                            for i, s in enumerate(shelter_options)
                        ]
                    )
                else:
                    lines.append("Нет данных о приютах.")
            else:
                sections = distinct_sections(all_dogs, shelter)
                has_sections = bool(sections) and any(sections)
                if has_sections and section is None:
                    picking_location = True
                    lines.append(f"Приют: {shelter}. Выберите сектор:")
                    rows.extend(
                        self._chunk(
                            [(s or "—", f"dogloc:sector:{i}") for i, s in enumerate(sections)],
                            7,
                        )
                    )
                else:
                    enclosures = distinct_enclosures(all_dogs, shelter, section)
                    if enclosure is None and enclosures:
                        picking_location = True
                        label = f"Приют: {shelter}"
                        if section:
                            label += f" · Сектор: {section}"
                        label += ". Выберите вольер:"
                        lines.append(label)
                        rows.extend(
                            self._chunk(
                                [
                                    (e or "—", f"dogloc:enclosure:{i}")
                                    for i, e in enumerate(enclosures)
                                ],
                                7,
                            )
                        )
            if shelter is not None:
                rows.append([("Сбросить место", "dogclear")])

        if not picking_location:
            lines.append(f"Показано собак: {len(dogs)}")
            page = state["page"]
            if not dogs:
                lines.append("Ничего не найдено. Измените фильтр.")
            for dog in self._slice(dogs, page):
                rows.append(
                    [
                        (
                            f"{marks(dog, near, today)}{dog['name']}"[:100],
                            f"dogcard:{dog['id']}",
                        )
                    ]
                )
            nav = []
            if page:
                nav.append(("← Назад", f"dogpage:{page - 1}"))
            if (page + 1) * PAGE_SIZE < len(dogs):
                nav.append(("Далее →", f"dogpage:{page + 1}"))
            if nav:
                rows.append(nav)

        rows.append([("Главное меню", "home")])
        return View("\n".join(lines), rows)


    async def _scheme_view(self, uid: int) -> View:
        schemes = await self.service.schemes()
        if not schemes:
            return View(
                "Схема приюта пока не загружена администратором.",
                [[("К списку собак", "doglist")], [("Главное меню", "home")]],
            )
        keys = sorted(schemes, key=lambda k: SCHEME_TITLES.get(k, k))
        rows = [[(SCHEME_TITLES.get(k, k), f"dogscheme:{k}")] for k in keys]
        rows += [[("К списку собак", "doglist")], [("Главное меню", "home")]]
        return View("Схемы приюта:", rows)

    async def _scheme_card(self, uid: int, key: str) -> View:
        if key not in SCHEME_KEYS:
            raise ValueError
        schemes = await self.service.schemes()
        title = SCHEME_TITLES.get(key, key)
        back = [
            [("Схемы", "dogscheme")],
            [("К списку собак", "doglist")],
            [("Главное меню", "home")],
        ]
        if key not in schemes:
            return View(f"Схема «{title}» ещё не загружена.", back)
        photo = await self.service.get_scheme_photo(key)
        return View(
            f"Схема «{title}».",
            back,
            photo[0] if photo else None,
            photo[1] if photo else None,
        )

    def _scheme_admin(self) -> View:
        return View(
            "Схемы приюта. Выберите, какую схему загрузить или обновить.",
            [
                [("Схема нового приюта", "scheme_manage:new")],
                [("Схема старого приюта", "scheme_manage:old")],
                [("Админ-меню", "admin")],
            ],
        )

    async def _scheme_manage(self, uid: int, key: str) -> View:
        schemes = await self.service.schemes()
        title = SCHEME_TITLES.get(key, key)
        rows = [
            [("Схемы приюта", "scheme_admin")],
            [("Админ-меню", "admin")],
        ]
        if key in schemes:
            photo = await self.service.get_scheme_photo(key)
            return View(
                f"Текущая схема «{title}» (её видят волонтёры в меню «Собаки»).",
                [[("Заменить схему", f"scheme_upload:{key}")], *rows],
                photo[0] if photo else None,
                photo[1] if photo else None,
            )
        return View(
            f"Схема «{title}» ещё не загружена.",
            [[("Загрузить схему", f"scheme_upload:{key}")], *rows],
        )

    def _scheme_prompt(self, uid: int, text: str | None = None) -> View:
        key = self.inputs.get(uid, {}).get("scheme_key")
        title = SCHEME_TITLES.get(key, "приюта")
        if text is None:
            text = (
                f"Пришлите схему «{title}» как изображение (JPEG, PNG или WebP, до 10 МБ). "
                "/cancel — отменить загрузку."
            )
        return View(
            text,
            [
                [("Схемы приюта", "scheme_admin")],
                [("Админ-меню", "admin")],
            ],
        )

    async def _receive_scheme(self, uid: int, attachments: list[Any]) -> View:
        await self._profile(uid, admin=True)
        state = self.inputs.get(uid)
        if not state or state["kind"] != "scheme":
            return View(
                "Сначала выберите схему для загрузки.",
                [[("Схема приюта", "scheme_admin")], [("Админ-меню", "admin")]],
            )
        key = state["scheme_key"]
        title = SCHEME_TITLES.get(key, key)
        if len(attachments) != 1 or not isinstance(attachments[0], Image):
            return self._scheme_prompt(
                uid, f"Пришлите одну схему «{title}» как изображение, не файл и не альбом."
            )
        url = getattr(attachments[0].payload, "url", None)
        if not isinstance(url, str) or not url:
            raise DomainError("У схемы нет доступной ссылки. Отправьте её ещё раз как изображение.")
        content = await self.photo_loader(url)
        await self.service.set_scheme(uid, key, content)
        self.inputs.pop(uid, None)
        return View(
            f"Схема «{title}» сохранена. Волонтёры видят её в меню «Собаки».",
            [
                [("Схемы приюта", "scheme_admin")],
                [("Админ-меню", "admin")],
            ],
        )


    def _confirm_date(self, value: str) -> date:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        result = date.fromisoformat(value)
        today = self.today()
        if not today - timedelta(days=CONFIRM_WINDOW_DAYS) <= result <= today:
            raise DomainError(
                f"Подтвердить можно за сегодняшнюю или прошедшие даты "
                f"в течение последних {CONFIRM_WINDOW_DAYS} дней."
            )
        return result

    async def _confirm_adhoc(self, uid: int, dog_id: int, day: date) -> View:
        booking = await self.service.complete_walk(uid, dog_id, day)
        return View(
            f"Прогулка подтверждена: {booking['dog_name']}, {day:%d.%m.%Y}. Спасибо!",
            [
                [("Подтвердить ещё", "adhoc")],
                [("Мои записи", "/my_walks")],
                [("Главное меню", "home")],
            ],
        )

    async def _adhoc_dogs(self, uid: int, page: int) -> View:
        dogs = await self.service.dogs(uid)
        rows = [
            [
                (
                    f"{'🐱 ' if d.get('kind') == 'CAT' else ''}{d['name']}"[:100],
                    f"adhoc_dog:{d['id']}",
                )
            ]
            for d in self._slice(dogs, page)
        ]
        return View(
            "Подтвердить прогулку без записи. Выберите собаку:",
            rows
            + self._nav(len(dogs), page, "adhoc_list")
            + [[("Назад к подтверждению", "/confirm")], [("Главное меню", "home")]],
        )

    async def _adhoc_date_menu(self, uid: int, dog_id: int) -> View:
        dog = await self.service.dog(uid, dog_id)
        today = self.today()
        rows: list[list[Button]] = []
        for i in range(7):
            day = today - timedelta(days=i)
            if i == 0:
                label = f"Сегодня, {day:%d.%m.%Y}"
            elif i == 1:
                label = f"Вчера, {day:%d.%m.%Y}"
            else:
                label = day.strftime("%d.%m.%Y")
            rows.append([(label, f"adhoc_date:{dog_id}:{day}")])
        rows += [
            [("Другая дата", f"adhoc_custom:{dog_id}")],
            [("Выбрать другую собаку", "adhoc")],
            [("Главное меню", "home")],
        ]
        return View(
            f"Собака: {dog['name']}. Выберите дату прогулки "
            f"(сегодня или в течение последних {CONFIRM_WINDOW_DAYS} дней):",
            rows,
        )


class MAXTransport:
    def __init__(self, bot: Any):
        self.bot = bot

    async def send(self, user_id: int, view: View) -> None:
        keyboard = InlineKeyboardBuilder()
        for row in view.buttons:
            keyboard.row(
                *(CallbackButton(text=text[:100], payload=payload) for text, payload in row)
            )
        attachments = [keyboard.as_markup()] if view.buttons else []
        if view.photo_content:
            extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}.get(
                view.photo_mime, "jpg"
            )
            photo = InputMediaBuffer(
                view.photo_content, filename=f"dog.{extension}", type=UploadType.IMAGE
            )
            try:
                await self.bot.send_message(
                    user_id=user_id, text=view.text, attachments=[photo, *attachments]
                )
                return
            except (MaxError, ClientError, TimeoutError, RuntimeError):
                logger.warning("Не удалось отправить фото; отправляю текст")
        await self.bot.send_message(user_id=user_id, text=view.text, attachments=attachments)


def create_dispatcher(bot: Any, service: Any, settings: Any) -> Dispatcher:
    from maxapi.context import SimpleEventIsolation

    dp = Dispatcher(event_isolation=SimpleEventIsolation())
    controller = BotController(service, settings)
    transport = MAXTransport(bot)

    @dp.bot_started()
    async def bot_started(event):
        view = await controller.handle_message(event.user.user_id, "/start")
        await transport.send(event.user.user_id, view)

    @dp.message_created()
    async def message_created(event):
        message = event.message
        if message.sender is None or message.sender.is_bot:
            return
        uid = message.sender.user_id
        if message.recipient.chat_type != ChatType.DIALOG:
            await bot.send_message(
                chat_id=message.recipient.chat_id,
                text="Бот работает только в личном диалоге. Откройте личный чат с ботом.",
            )
            return
        view = await controller.handle_message(
            uid, message.body.text or "", attachments=message.body.attachments
        )
        await transport.send(uid, view)

    @dp.message_callback()
    async def message_callback(event):
        try:
            await bot.send_callback(callback_id=event.callback.callback_id)
        except (MaxError, ClientError, TimeoutError):
            logger.warning("Не удалось подтвердить callback MAX")
        uid = event.callback.user.user_id
        if event.message is None:
            view = await controller.handle_callback(uid, "home")
            await transport.send(uid, view)
            return
        if event.message.recipient.chat_type != ChatType.DIALOG:
            await bot.send_message(
                chat_id=event.message.recipient.chat_id,
                text="Бот работает только в личном диалоге. Откройте личный чат с ботом.",
            )
            return
        view = await controller.handle_callback(uid, event.callback.payload or "")
        await transport.send(uid, view)

    return dp
