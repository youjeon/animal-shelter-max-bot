import asyncio
import logging
import re
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from shelter_bot.integrations.vk import VkError, download_vk_photo
from shelter_bot.models import Admin, Booking, Dog, Outbox, Scheme, Volunteer
from shelter_bot.photo_storage import PhotoValidationError, prepare_photo, prepare_scheme

log = logging.getLogger(__name__)

PHOTO_CACHE_TTL = timedelta(hours=24)
SCHEME_KEYS = ("new", "old")
CONFIRM_WINDOW_DAYS = 30


class DomainError(Exception):
    pass


def _today():
    return datetime.now(ZoneInfo("Europe/Moscow")).date()


def _now():
    return datetime.now(UTC).replace(tzinfo=None)


def _record(row):
    def serialize(value):
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=UTC)
            return value.astimezone(UTC).isoformat()
        return value.isoformat() if isinstance(value, date) else value

    result = {
        column.name: serialize(getattr(row, column.name))
        for column in row.__table__.columns
        if column.name != "photo_data"
    }
    if isinstance(row, Dog):
        result["has_photo"] = row.photo_mime is not None
    return result


def _text(value, title, max_length=200, empty=False):
    if not isinstance(value, str):
        raise DomainError(f"{title}: нужен текст.")
    value = " ".join(value.split())
    if (not value and not empty) or len(value) > max_length:
        raise DomainError(f"{title}: укажите от 1 до {max_length} символов.")
    return value


def _date(value):
    if not isinstance(value, date) or isinstance(value, datetime):
        raise DomainError("Укажите корректную дату прогулки.")
    return value


def _identity(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise DomainError("Некорректный MAX user_id.")
    return value


_ALBUM_URL_RE = re.compile(r"album-\d+_(\d+)")


def _album_id_from_url(url):
    if not url:
        return None
    match = _ALBUM_URL_RE.search(url)
    return int(match.group(1)) if match else None


def _birth_year(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise DomainError("Год рождения: укажите число, например 2020.") from None
    if not isinstance(value, int) or not 1990 <= value <= datetime.now().year:
        raise DomainError("Год рождения: укажите корректный год (1990 — текущий).")
    return value


def confirm_window_ok(value, today, days=CONFIRM_WINDOW_DAYS):
    """True, если дата в окне подтверждения: сегодня или не более `days` дней назад."""
    return today - timedelta(days=days) <= value <= today


class ShelterService:
    def __init__(self, db, vk=None):
        self.db = db
        self.vk = vk

    async def _actor(self, session, user_id, admin=False, lock=False):
        _identity(user_id)
        query = select(Volunteer).where(Volunteer.max_user_id == user_id)
        if lock:
            query = query.with_for_update()
        volunteer = await session.scalar(query)
        if volunteer is not None and volunteer.status == "BLOCKED":
            raise DomainError("Ваш доступ заблокирован. Обратитесь к администратору.")
        is_admin = await session.get(Admin, user_id) is not None
        if admin and not is_admin:
            raise DomainError("Это действие доступно только администратору.")
        if not admin and volunteer is None and not is_admin:
            raise DomainError("Сначала зарегистрируйтесь через /start.")
        return volunteer, is_admin

    @staticmethod
    def _enqueue(session, kind="sheets", payload=None):
        session.add(Outbox(kind=kind, payload=payload or {}, available_at=_now()))

    @asynccontextmanager
    async def _dog_transaction(self):
        try:
            async with self.db.transaction() as session:
                yield session
        except IntegrityError as exc:
            raise DomainError("Собака с таким именем уже существует.") from exc

    async def _dog(self, session, dog_id, lock=False):
        query = select(Dog).where(Dog.id == dog_id)
        if lock:
            query = query.with_for_update()
        dog = await session.scalar(query)
        if dog is None:
            raise DomainError("Собака не найдена.")
        return dog

    async def _booking(self, session, user_id, booking_id):
        volunteer, _ = await self._actor(session, user_id, lock=True)
        booking = await session.get(Booking, booking_id)
        if booking is None or volunteer is None or booking.volunteer_id != volunteer.id:
            raise DomainError("Запись не найдена или принадлежит другому волонтёру.")
        await self._dog(session, booking.dog_id, lock=True)
        booking = await session.scalar(
            select(Booking)
            .where(Booking.id == booking_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if booking is None or volunteer is None or booking.volunteer_id != volunteer.id:
            raise DomainError("Запись не найдена или принадлежит другому волонтёру.")
        return booking

    async def _booking_dict(self, session, booking):
        dog = await session.get(Dog, booking.dog_id)
        volunteer = await session.get(Volunteer, booking.volunteer_id)
        return {**_record(booking), "dog_name": dog.name, "full_name": volunteer.full_name}

    async def register(self, user_id, full_name):
        _identity(user_id)
        full_name = _text(full_name, "ФИО")
        try:
            async with self.db.transaction() as session:
                volunteer = await session.scalar(
                    select(Volunteer).where(Volunteer.max_user_id == user_id).with_for_update()
                )
                if volunteer is not None and volunteer.status == "BLOCKED":
                    raise DomainError("Ваш доступ заблокирован. Обратитесь к администратору.")
                if volunteer is None:
                    volunteer = Volunteer(max_user_id=user_id, full_name=full_name)
                    session.add(volunteer)
                    await session.flush()
                    self._enqueue(session)
                return {
                    **_record(volunteer),
                    "is_admin": await session.get(Admin, user_id) is not None,
                }
        except IntegrityError as exc:
            existing = await self.profile(user_id)
            if existing is None:
                raise DomainError("Не удалось сохранить регистрацию.") from exc
            if existing["status"] == "BLOCKED":
                raise DomainError("Ваш доступ заблокирован. Обратитесь к администратору.") from exc
            return existing

    async def profile(self, user_id):
        _identity(user_id)
        async with self.db.sessions() as session:
            volunteer = await session.scalar(
                select(Volunteer).where(Volunteer.max_user_id == user_id)
            )
            if volunteer is None:
                return None
            return {**_record(volunteer), "is_admin": await session.get(Admin, user_id) is not None}

    async def rename(self, user_id, full_name):
        full_name = _text(full_name, "ФИО")
        async with self.db.transaction() as session:
            volunteer, _ = await self._actor(session, user_id, lock=True)
            if volunteer is None:
                raise DomainError("Сначала зарегистрируйтесь через /start.")
            volunteer.full_name = full_name
            self._enqueue(session)
            return {**_record(volunteer), "is_admin": await session.get(Admin, user_id) is not None}

    async def dogs(self, user_id, include_archived=False):
        async with self.db.sessions() as session:
            _, admin = await self._actor(session, user_id)
            if include_archived and not admin:
                raise DomainError("Архив доступен только администратору.")
            query = select(Dog).order_by(Dog.sector, Dog.enclosure, Dog.name, Dog.id)
            if not include_archived:
                query = query.where(Dog.status == "ACTIVE")
            return [_record(dog) for dog in await session.scalars(query)]

    async def available_dogs(self, user_id, walk_date):
        walk_date = _date(walk_date)
        async with self.db.sessions() as session:
            await self._actor(session, user_id)
            occupied = select(Booking.dog_id).where(
                Booking.walk_date == walk_date, Booking.status.in_(("BOOKED", "COMPLETED"))
            )
            query = (
                select(Dog)
                .where(Dog.status == "ACTIVE", Dog.id.not_in(occupied))
                .order_by(Dog.sector, Dog.enclosure, Dog.name, Dog.id)
            )
            return [_record(dog) for dog in await session.scalars(query)]

    async def dog(self, user_id, dog_id):
        async with self.db.sessions() as session:
            _, admin = await self._actor(session, user_id)
            dog = await self._dog(session, dog_id)
            if dog.status != "ACTIVE" and not admin:
                raise DomainError("Собака находится в архиве.")
            return _record(dog)

    async def dogs_overview(self, user_id, today=None):
        """Возвращает (список активных собак, множество занятых сегодня/завтра)."""
        today = _date(today) if today is not None else _today()
        tomorrow = today + timedelta(days=1)
        async with self.db.sessions() as session:
            await self._actor(session, user_id)
            dogs = [
                _record(d)
                for d in await session.scalars(
                    select(Dog).where(Dog.status == "ACTIVE").order_by(Dog.id)
                )
            ]
            near = set(
                await session.scalars(
                    select(Booking.dog_id).where(
                        Booking.status == "BOOKED",
                        Booking.walk_date.in_((today, tomorrow)),
                    )
                )
            )
        return dogs, near

    async def book(self, user_id, dog_id, walk_date):
        walk_date = _date(walk_date)
        if walk_date < _today():
            raise DomainError("Нельзя записаться на прошедшую дату.")
        try:
            async with self.db.transaction() as session:
                volunteer, _ = await self._actor(session, user_id, lock=True)
                if volunteer is None:
                    raise DomainError("Сначала зарегистрируйтесь через /start.")
                dog = await self._dog(session, dog_id, lock=True)
                if dog.status != "ACTIVE":
                    raise DomainError("Собака находится в архиве.")
                booking = Booking(volunteer_id=volunteer.id, dog_id=dog.id, walk_date=walk_date)
                session.add(booking)
                await session.flush()
                self._enqueue(session)
                return await self._booking_dict(session, booking)
        except IntegrityError as exc:
            raise DomainError("На эту дату собака уже записана на прогулку.") from exc

    async def my_walks(self, user_id, confirmable=False):
        async with self.db.sessions() as session:
            volunteer, _ = await self._actor(session, user_id)
            if volunteer is None:
                return []
            query = select(Booking).where(Booking.volunteer_id == volunteer.id)
            if confirmable:
                query = query.where(
                    Booking.status == "BOOKED",
                    Booking.walk_date <= _today(),
                    Booking.walk_date >= _today() - timedelta(days=CONFIRM_WINDOW_DAYS),
                )
            query = query.order_by(Booking.walk_date.desc(), Booking.id.desc())
            return [await self._booking_dict(session, b) for b in await session.scalars(query)]

    async def complete(self, user_id, booking_id, today=None):
        today = _date(today) if today is not None else _today()
        async with self.db.transaction() as session:
            booking = await self._booking(session, user_id, booking_id)
            if booking.status == "CANCELLED":
                raise DomainError("Отменённую запись нельзя подтвердить.")
            if booking.walk_date > today:
                raise DomainError("Будущую прогулку пока нельзя подтвердить.")
            if not confirm_window_ok(booking.walk_date, today):
                raise DomainError(
                    f"Подтвердить можно только прогулку за сегодня или последние "
                    f"{CONFIRM_WINDOW_DAYS} дней."
                )
            if booking.status != "COMPLETED":
                dog = await self._dog(session, booking.dog_id, lock=True)
                booking.status = "COMPLETED"
                booking.confirmed_at = datetime.now(UTC)
                if dog.last_walk_date is None or booking.walk_date > dog.last_walk_date:
                    dog.last_walk_date = booking.walk_date
                self._enqueue(session)
            return await self._booking_dict(session, booking)

    async def cancel(self, user_id, booking_id):
        async with self.db.transaction() as session:
            booking = await self._booking(session, user_id, booking_id)
            if booking.status == "COMPLETED":
                raise DomainError("Завершённую прогулку нельзя отменить.")
            if booking.status != "CANCELLED":
                booking.status = "CANCELLED"
                self._enqueue(session)
            return await self._booking_dict(session, booking)

    async def complete_walk(self, user_id, dog_id, walk_date, today=None):
        """Подтверждает прогулку без предварительной записи.

        Допустимые даты — сегодня и прошедшие дни в пределах CONFIRM_WINDOW_DAYS.
        """
        today = _date(today) if today is not None else _today()
        walk_date = _date(walk_date)
        if walk_date > today:
            raise DomainError("Нельзя подтвердить прогулку на будущую дату.")
        if not confirm_window_ok(walk_date, today):
            raise DomainError(
                f"Подтвердить можно только за сегодня или последние {CONFIRM_WINDOW_DAYS} дней."
            )
        try:
            async with self.db.transaction() as session:
                volunteer, _ = await self._actor(session, user_id, lock=True)
                if volunteer is None:
                    raise DomainError("Сначала зарегистрируйтесь через /start.")
                dog = await self._dog(session, dog_id, lock=True)
                if dog.status != "ACTIVE":
                    raise DomainError("Собака находится в архиве.")
                booking = Booking(
                    volunteer_id=volunteer.id,
                    dog_id=dog.id,
                    walk_date=walk_date,
                    status="COMPLETED",
                    confirmed_at=datetime.now(UTC),
                )
                session.add(booking)
                await session.flush()
                if dog.last_walk_date is None or walk_date > dog.last_walk_date:
                    dog.last_walk_date = walk_date
                self._enqueue(session)
                return await self._booking_dict(session, booking)
        except IntegrityError as exc:
            raise DomainError(
                "На эту дату с этой собакой уже есть прогулка (запись или подтверждение)."
            ) from exc

    async def add_dog(self, admin_id, name, sector, enclosure, vk_group="legacy", location_note="", birth_year=None, vk_album_url=""):
        fields = self._dog_fields(
            {
                "name": name,
                "sector": sector,
                "enclosure": enclosure,
                "vk_group": vk_group,
                "location_note": location_note,
                "birth_year": birth_year,
                "vk_album_url": vk_album_url,
            }
        )
        async with self._dog_transaction() as session:
            await self._actor(session, admin_id, admin=True, lock=True)
            dog = Dog(**fields)
            session.add(dog)
            await session.flush()
            self._enqueue(session)
            return _record(dog)

    @staticmethod
    def _dog_fields(fields):
        labels = {
            "name": "Кличка",
            "sector": "Сектор",
            "enclosure": "Вольер",
            "vk_group": "Группа VK",
            "location_note": "Ориентиры",
            "vk_album_url": "Альбом VK",
            "birth_year": "Год рождения",
        }
        limits = {
            "name": 200,
            "sector": 100,
            "enclosure": 100,
            "vk_group": 200,
            "location_note": 2000,
            "vk_album_url": 500,
        }
        allowed = labels.keys()
        if not fields or fields.keys() - allowed:
            raise DomainError("Недопустимые поля карточки собаки.")
        result = {}
        for key, value in fields.items():
            if key == "birth_year":
                result[key] = _birth_year(value)
            else:
                result[key] = _text(
                    value,
                    labels[key],
                    max_length=limits[key],
                    empty=key in {"location_note", "vk_album_url"},
                )
        return result

    async def edit_dog(self, admin_id, dog_id, **fields):
        fields = self._dog_fields(fields)
        async with self._dog_transaction() as session:
            await self._actor(session, admin_id, admin=True, lock=True)
            dog = await self._dog(session, dog_id, lock=True)
            for key, value in fields.items():
                setattr(dog, key, value)
            self._enqueue(session)
            return _record(dog)

    async def archive_dog(self, admin_id, dog_id, force=False):
        async with self.db.transaction() as session:
            await self._actor(session, admin_id, admin=True, lock=True)
            dog = await self._dog(session, dog_id, lock=True)
            future = list(
                await session.scalars(
                    select(Booking)
                    .where(
                        Booking.dog_id == dog_id,
                        Booking.status == "BOOKED",
                        Booking.walk_date >= _today(),
                    )
                    .with_for_update()
                )
            )
            if future and not force:
                raise DomainError(
                    f"Есть активные записи на сегодня или будущие даты: {len(future)}. "
                    "Подтвердите архивирование и отмену записей."
                )
            for booking in future:
                booking.status = "CANCELLED"
            dog.status = "ARCHIVED"
            self._enqueue(session)
            return _record(dog)

    async def restore_dog(self, admin_id, dog_id):
        async with self.db.transaction() as session:
            await self._actor(session, admin_id, admin=True, lock=True)
            dog = await self._dog(session, dog_id, lock=True)
            dog.status = "ACTIVE"
            self._enqueue(session)
            return _record(dog)

    async def volunteers(self, admin_id):
        async with self.db.sessions() as session:
            await self._actor(session, admin_id, admin=True)
            rows = await session.execute(
                select(Volunteer, func.count(Booking.id))
                .outerjoin(
                    Booking,
                    (Booking.volunteer_id == Volunteer.id) & (Booking.status == "COMPLETED"),
                )
                .group_by(Volunteer.id)
                .order_by(Volunteer.id)
            )
            admin_ids = set(await session.scalars(select(Admin.max_user_id)))
            return [
                {**_record(v), "completed_count": count, "is_admin": v.max_user_id in admin_ids}
                for v, count in rows
            ]

    async def volunteer_detail(self, admin_id, target_user_id):
        async with self.db.sessions() as session:
            await self._actor(session, admin_id, admin=True)
            volunteer = await session.scalar(
                select(Volunteer).where(Volunteer.max_user_id == target_user_id)
            )
            if volunteer is None:
                raise DomainError("Волонтёр не найден.")
            volunteer_record = {
                **_record(volunteer),
                "is_admin": await session.get(Admin, target_user_id) is not None,
            }
            bookings = [
                await self._booking_dict(session, b)
                for b in await session.scalars(
                    select(Booking)
                    .where(Booking.volunteer_id == volunteer.id)
                    .order_by(Booking.walk_date.desc(), Booking.id.desc())
                )
            ]
        today = _today()
        upcoming = [
            b for b in bookings
            if b["status"] == "BOOKED" and date.fromisoformat(b["walk_date"]) >= today
        ]
        past = [b for b in bookings if date.fromisoformat(b["walk_date"]) < today]
        completed = [b for b in bookings if b["status"] == "COMPLETED"]
        return {
            "volunteer": volunteer_record,
            "upcoming": upcoming,
            "past": past,
            "completed": completed,
        }

    async def set_blocked(self, admin_id, target_user_id, blocked):
        async with self.db.transaction() as session:
            target = await self._admin_target(session, admin_id, target_user_id)
            if target is None:
                raise DomainError("Волонтёр не найден.")
            target.status = "BLOCKED" if blocked else "ACTIVE"
            self._enqueue(session)

    async def grant_admin(self, admin_id, target_user_id):
        async with self.db.transaction() as session:
            target = await self._admin_target(session, admin_id, target_user_id)
            if target is None:
                raise DomainError("Сначала волонтёр должен зарегистрироваться.")
            if await session.get(Admin, target_user_id) is None:
                session.add(Admin(max_user_id=target_user_id))
                self._enqueue(session)

    async def _admin_target(self, session, admin_id, target_user_id):
        _identity(admin_id)
        _identity(target_user_id)
        volunteers = {
            volunteer.max_user_id: volunteer
            for volunteer in await session.scalars(
                select(Volunteer)
                .where(Volunteer.max_user_id.in_((admin_id, target_user_id)))
                .order_by(Volunteer.max_user_id)
                .with_for_update()
            )
        }
        await self._actor(session, admin_id, admin=True, lock=False)
        return volunteers.get(target_user_id)

    async def report(self, admin_id, month, stale_days=7):
        month = _date(month)
        if not isinstance(stale_days, int) or stale_days < 0:
            raise DomainError("Срок без прогулок должен быть неотрицательным числом дней.")
        start = month.replace(day=1)
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        async with self.db.sessions() as session:
            await self._actor(session, admin_id, admin=True)
            completed = (
                Booking.status == "COMPLETED",
                Booking.walk_date >= start,
                Booking.walk_date < end,
            )
            total = await session.scalar(select(func.count(Booking.id)).where(*completed))
            volunteers = await session.execute(
                select(Volunteer, func.count(Booking.id))
                .join(Booking, Booking.volunteer_id == Volunteer.id)
                .where(*completed)
                .group_by(Volunteer.id)
                .order_by(func.count(Booking.id).desc(), Volunteer.id)
                .limit(10)
            )
            dogs = await session.execute(
                select(Dog, func.count(Booking.id))
                .join(Booking, Booking.dog_id == Dog.id)
                .where(*completed)
                .group_by(Dog.id)
                .order_by(func.count(Booking.id).desc(), Dog.id)
                .limit(10)
            )
            stale = await session.scalars(
                select(Dog)
                .where(
                    Dog.status == "ACTIVE",
                    Dog.kind == "DOG",
                    (Dog.last_walk_date.is_(None))
                    | (Dog.last_walk_date < _today() - timedelta(days=stale_days)),
                )
                .order_by(Dog.last_walk_date.asc(), Dog.id)
            )
            cat_visits = await session.scalar(
                select(func.count(Booking.id))
                .join(Dog, Booking.dog_id == Dog.id)
                .where(Dog.kind == "CAT", *completed)
            )
            return {
                "total": total,
                "cat_visits": cat_visits,
                "top_volunteers": [{**_record(v), "completed_count": n} for v, n in volunteers],
                "top_dogs": [{**_record(d), "completed_count": n} for d, n in dogs],
                "stale_dogs": [_record(d) for d in stale],
            }

    async def request_sync(self, admin_id):
        async with self.db.transaction() as session:
            await self._actor(session, admin_id, admin=True, lock=True)
            self._enqueue(session)

    async def request_photos(self, admin_id, dog_id=None):
        async with self.db.transaction() as session:
            await self._actor(session, admin_id, admin=True, lock=True)
            if dog_id is not None:
                await self._dog(session, dog_id)
            self._enqueue(session, kind="photos", payload={"dog_id": dog_id} if dog_id is not None else {})

    async def refresh_photos(self, dog_id=None) -> int:
        if self.vk is None:
            return 0
        async with self.db.sessions() as session:
            query = select(Dog).where(Dog.status == "ACTIVE")
            if dog_id is not None:
                query = query.where(Dog.id == dog_id)
            dogs = [d for d in await session.scalars(query)]
        updated = 0
        for dog in dogs:
            try:
                if await self._resolve_photo_url(dog.id):
                    updated += 1
            except VkError:
                log.warning("Не удалось обновить фото VK для собаки %s", dog.id)
            await asyncio.sleep(0.35)  # уважение к лимиту VK (~3 запроса/сек)
        return updated

    def _photo_cache_fresh(self, dog) -> bool:
        if not dog.photo_url or dog.photo_cached_at is None:
            return False
        cached = dog.photo_cached_at
        if cached.tzinfo is None:
            cached = cached.replace(tzinfo=UTC)
        return datetime.now(UTC) - cached.astimezone(UTC) < PHOTO_CACHE_TTL

    async def _resolve_photo_url(self, dog_id) -> str | None:
        vk = self.vk
        if vk is None:
            return None
        async with self.db.sessions() as session:
            dog = await session.get(Dog, dog_id)
            if dog is None:
                return None
            if self._photo_cache_fresh(dog):
                return dog.photo_url
            album_id = dog.vk_album_id
            album_url = dog.vk_album_url
            name = dog.name
        if album_id is None:
            album_id = _album_id_from_url(album_url)
        if album_id is None:
            album_id = await vk.find_album_id(name)
            if album_id is None:
                return None
        url = await vk.latest_photo_url(album_id)
        if url is None:
            return None
        async with self.db.transaction() as session:
            dog = await session.get(Dog, dog_id)
            if dog is None:
                return None
            if self._photo_cache_fresh(dog):
                return dog.photo_url
            dog.vk_album_id = album_id
            dog.photo_url = url
            dog.photo_cached_at = datetime.now(UTC)
        return url

    async def _stored_photo(self, dog_id):
        async with self.db.sessions() as session:
            dog = await session.get(Dog, dog_id)
            if dog is None or dog.photo_mime is None:
                return None
            content = await session.scalar(select(Dog.photo_data).where(Dog.id == dog_id))
            if content is None:
                return None
            return content, dog.photo_mime

    async def snapshot(self):
        async with self.db.sessions() as session:
            if self.db.is_sqlite:
                await session.execute(text("BEGIN"))
            else:
                await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            return {
                "dogs": [_record(d) for d in await session.scalars(select(Dog).order_by(Dog.id))],
                "volunteers": [
                    _record(v)
                    for v in await session.scalars(select(Volunteer).order_by(Volunteer.id))
                ],
                "bookings": [
                    await self._booking_dict(session, b)
                    for b in await session.scalars(select(Booking).order_by(Booking.id))
                ],
            }

    async def get_dog_photo(self, user_id, dog_id):
        async with self.db.sessions() as session:
            _, admin = await self._actor(session, user_id)
            dog = await self._dog(session, dog_id)
            if dog.status != "ACTIVE" and not admin:
                raise DomainError("Собака находится в архиве.")
        if self.vk is not None:
            try:
                url = await self._resolve_photo_url(dog_id)
            except VkError as exc:
                log.warning("Не удалось получить фото собаки %s из VK: %s", dog_id, type(exc).__name__)
                url = None
            if url:
                try:
                    return await download_vk_photo(url)
                except VkError as exc:
                    raise DomainError("Не удалось загрузить фото собаки из VK.") from exc
        return await self._stored_photo(dog_id)

    async def set_dog_photo(self, admin_id, dog_id, content):
        async with self.db.sessions() as session:
            await self._actor(session, admin_id, admin=True)
            await self._dog(session, dog_id)
        try:
            normalized, mime = await asyncio.to_thread(prepare_photo, content)
        except PhotoValidationError as exc:
            raise DomainError(str(exc)) from exc
        async with self.db.transaction() as session:
            await self._actor(session, admin_id, admin=True, lock=True)
            dog = await self._dog(session, dog_id, lock=True)
            dog.photo_data = normalized
            dog.photo_mime = mime
            dog.photo_updated_at = datetime.now(UTC)
            self._enqueue(session)
            return _record(dog)

    async def schemes(self):
        """Возвращает словарь загруженных схем {key: record}."""
        async with self.db.sessions() as session:
            result = {}
            for scheme in await session.scalars(select(Scheme).order_by(Scheme.key)):
                if scheme.photo_mime is not None:
                    result[scheme.key] = _record(scheme)
            return result

    async def get_scheme_photo(self, key):
        """Возвращает (bytes, mime) схемы либо None."""
        if key not in SCHEME_KEYS:
            raise DomainError("Неизвестный тип схемы.")
        async with self.db.sessions() as session:
            scheme = await session.get(Scheme, key)
            if scheme is None or scheme.photo_mime is None:
                return None
            content = await session.scalar(select(Scheme.photo_data).where(Scheme.key == key))
            if content is None:
                return None
            return content, scheme.photo_mime

    async def set_scheme(self, admin_id, key, content):
        if key not in SCHEME_KEYS:
            raise DomainError("Неизвестный тип схемы.")
        try:
            normalized, mime = await asyncio.to_thread(prepare_scheme, content)
        except PhotoValidationError as exc:
            raise DomainError(str(exc)) from exc
        async with self.db.transaction() as session:
            await self._actor(session, admin_id, admin=True, lock=True)
            scheme = await session.get(Scheme, key, with_for_update=True)
            if scheme is None:
                scheme = Scheme(key=key)
                session.add(scheme)
                await session.flush()
            scheme.photo_data = normalized
            scheme.photo_mime = mime
            scheme.updated_at = datetime.now(UTC)
            self._enqueue(session)
        return {"key": key, "photo_mime": mime}

    async def pending_jobs(self, limit=10):
        async with self.db.sessions() as session:
            jobs = await session.scalars(
                select(Outbox)
                .where(Outbox.status == "PENDING", Outbox.available_at <= _now())
                .order_by(Outbox.id)
                .limit(max(0, min(limit, 1000)))
            )
            return [
                {"id": j.id, "kind": j.kind, "payload": j.payload, "attempts": j.attempts}
                for j in jobs
            ]

    async def finish_job(self, job_id):
        async with self.db.transaction() as session:
            job = await session.get(Outbox, job_id, with_for_update=True)
            if job is not None:
                job.status = "DONE"
                job.last_error = None

    async def fail_job(self, job_id, error):
        async with self.db.transaction() as session:
            job = await session.get(Outbox, job_id, with_for_update=True)
            if job is not None and job.status == "PENDING":
                job.attempts += 1
                job.available_at = _now() + timedelta(
                    seconds=min(3600, 15 * 2 ** min(job.attempts, 8))
                )
                job.last_error = "Ошибка внешней интеграции; повтор запланирован."

    async def schedule_maintenance(self):
        async with self.db.transaction() as session:
            self._enqueue(session)
