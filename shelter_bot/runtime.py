import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy.engine import make_url

from shelter_bot.backup import backup_sqlite

log = logging.getLogger(__name__)


def sqlite_path(database_url: str) -> Path | None:
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite" and url.database not in (None, ":memory:"):
        return Path(url.database)
    return None


def build_scheduler(service, settings) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=settings.timezone)
    scheduler.add_job(
        service.schedule_maintenance,
        "cron",
        hour=3,
        minute=0,
        id="daily-maintenance",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    if service.vk is not None:

        async def daily_photo_refresh():
            try:
                updated = await service.refresh_photos()
                log.info("Кэш фото VK обновлён для %d собак", updated)
            except Exception:
                log.exception("Не удалось обновить кэш фото VK")

        scheduler.add_job(
            daily_photo_refresh,
            "cron",
            hour=3,
            minute=30,
            id="daily-photo-refresh",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
    source = sqlite_path(settings.database_url)
    if source is not None:

        async def daily_backup():
            try:
                await asyncio.to_thread(
                    backup_sqlite, source, settings.backup_dir, settings.backup_keep_days
                )
                log.info("Резервная копия SQLite создана и проверена")
            except Exception:
                log.exception("Не удалось создать резервную копию SQLite")

        scheduler.add_job(
            daily_backup,
            "cron",
            hour=3,
            minute=15,
            id="daily-backup",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
    return scheduler


@asynccontextmanager
async def resources(settings):
    from maxapi import Bot

    from shelter_bot.bot import create_dispatcher
    from shelter_bot.db import Database
    from shelter_bot.integrations.sheets import SheetsSync
    from shelter_bot.integrations.vk import VkPhotoClient
    from shelter_bot.integrations.worker import IntegrationWorker
    from shelter_bot.service import ShelterService

    path = sqlite_path(settings.database_url)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = Database(settings.database_url)
    bot = None
    task = None
    stop = asyncio.Event()
    scheduler = None
    try:
        await db.initialize(settings.admin_id_list)
        vk = None
        if settings.vk_enabled:
            vk = VkPhotoClient(
                settings.vk_access_token.get_secret_value(), settings.vk_group_id
            )
        service = ShelterService(db, vk=vk)
        bot = Bot(token=settings.max_bot_token.get_secret_value(), auto_check_subscriptions=False)
        dp = create_dispatcher(bot, service, settings)
        sheets = SheetsSync(
            service, settings.google_credentials_json, settings.google_spreadsheet_id
        )
        worker = IntegrationWorker(service, sheets)
        await service.schedule_maintenance()
        task = asyncio.create_task(worker.run(stop), name="integration-worker")
        scheduler = build_scheduler(service, settings)
        scheduler.start()
        if not settings.admin_id_list:
            log.warning("ADMIN_IDS пуст. Узнайте свой MAX ID через /id и настройте администраторов")
        if not sheets.configured:
            log.warning(
                "Google Sheets не подключён; задачи сохраняются для последующей синхронизации"
            )
        yield bot, dp, service
    finally:
        if scheduler and scheduler.running:
            scheduler.shutdown(wait=False)
        stop.set()
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        if bot:
            await bot.close_session()
        await db.close()


async def check_max(settings) -> dict:
    from maxapi import Bot

    bot = Bot(token=settings.max_bot_token.get_secret_value())
    try:
        me = await asyncio.wait_for(bot.get_me(), timeout=25)
        subscriptions = await asyncio.wait_for(bot.get_subscriptions(), timeout=25)
        return {
            "ok": True,
            "max_user_id": me.user_id,
            "username": me.username,
            "name": me.first_name,
            "webhook_count": len(subscriptions.subscriptions),
        }
    finally:
        await bot.close_session()


async def run(settings):
    if not settings.max_bot_token.get_secret_value():
        raise ValueError("Укажите MAX_BOT_TOKEN в .env")
    if settings.mode == "polling":
        async with resources(settings) as (bot, dp, _service):
            subscriptions = await asyncio.wait_for(bot.get_subscriptions(), timeout=25)
            if subscriptions.subscriptions:
                raise RuntimeError(
                    "У бота уже есть webhook-подписка. Polling не запущен; подписка сохранена."
                )
            log.info("MAX бот запущен в режиме разработки polling")
            try:
                await dp.start_polling(bot)
            finally:
                if dp.polling:
                    await dp.stop_polling()
                await dp.shutdown()
    else:
        from aiohttp import web
        from maxapi.webhook.aiohttp import AiohttpMaxWebhook

        async with resources(settings) as (bot, dp, _service):
            adapter = AiohttpMaxWebhook(
                dp=dp, bot=bot, secret=settings.webhook_secret.get_secret_value()
            )
            app = adapter.create_app(path=settings.webhook_path)

            async def health(_request):
                return web.json_response({"ok": True, "transport": "webhook"})

            app.router.add_get("/healthz", health)
            runner = web.AppRunner(app, access_log=None)
            try:
                await runner.setup()
                await web.TCPSite(runner, settings.webhook_host, settings.webhook_port).start()
                log.info("Webhook слушает %s:%d", settings.webhook_host, settings.webhook_port)
                await asyncio.Event().wait()
            finally:
                await runner.cleanup()


async def subscribe(settings):
    from maxapi import Bot

    if settings.mode != "webhook":
        raise ValueError("Для подписки настройте MODE=webhook, URL и secret")
    bot = Bot(token=settings.max_bot_token.get_secret_value())
    try:
        await asyncio.wait_for(
            bot.subscribe_webhook(
                url=settings.webhook_url,
                secret=settings.webhook_secret.get_secret_value(),
                update_types=["message_created", "message_callback", "bot_started"],
            ),
            timeout=25,
        )
        log.info("Webhook-подписка MAX создана")
    finally:
        await bot.close_session()


async def import_dogs(settings, csv_path: str = "seed/dogs.csv", update: bool = False) -> None:
    """Импортирует собак из CSV; при update=True обновляет существующих."""
    import csv
    import json

    from sqlalchemy import select

    from shelter_bot.db import Database
    from shelter_bot.models import Dog

    path = Path(csv_path)
    if not path.is_file():
        raise ValueError(f"CSV-файл не найден: {csv_path}")

    db = Database(settings.database_url)
    try:
        await db.initialize(settings.admin_id_list)
        created = 0
        updated = 0
        skipped = 0
        async with db.transaction() as session:
            with path.open(encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle)
                for row in reader:
                    name = (row.get("name") or "").strip()
                    sector = (row.get("sector") or "").strip()
                    enclosure = (row.get("enclosure") or "").strip()
                    note = (row.get("location_note") or "").strip()
                    kind = (row.get("kind") or "DOG").strip() or "DOG"
                    raw_year = (row.get("birth_year") or "").strip()
                    try:
                        birth_year = int(raw_year) if raw_year else None
                    except ValueError:
                        birth_year = None
                    vk_album_url = (row.get("vk_album_url") or "").strip()
                    if not name or not sector or not enclosure:
                        skipped += 1
                        continue
                    existing = await session.scalar(select(Dog).where(Dog.name == name))
                    if existing is not None:
                        if not update:
                            skipped += 1
                            continue
                        if (
                            existing.sector != sector
                            or existing.enclosure != enclosure
                            or (existing.location_note or "") != note
                            or (existing.kind or "DOG") != kind
                            or existing.birth_year != birth_year
                            or (existing.vk_album_url or "") != vk_album_url
                        ):
                            existing.sector = sector
                            existing.enclosure = enclosure
                            existing.location_note = note
                            existing.kind = kind
                            existing.birth_year = birth_year
                            existing.vk_album_url = vk_album_url
                            updated += 1
                        else:
                            skipped += 1
                        continue
                    session.add(
                        Dog(
                            name=name,
                            sector=sector,
                            enclosure=enclosure,
                            location_note=note,
                            kind=kind,
                            birth_year=birth_year,
                            vk_album_url=vk_album_url,
                        )
                    )
                    created += 1
        print(
            json.dumps(
                {"created": created, "updated": updated, "skipped": skipped},
                ensure_ascii=False,
            )
        )
    finally:
        await db.close()
