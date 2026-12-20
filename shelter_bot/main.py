import argparse
import asyncio
import json
import logging
import os
import signal
import sys
from contextlib import contextmanager
from pathlib import Path

from shelter_bot.config import Settings
from shelter_bot.logging_setup import configure_logging


async def run_with_signals(operation):
    loop = asyncio.get_running_loop()
    main_task = asyncio.current_task()
    received_sigterm = False

    def terminate():
        nonlocal received_sigterm
        if not received_sigterm:
            received_sigterm = True
            main_task.cancel()

    loop.add_signal_handler(signal.SIGTERM, terminate)
    try:
        await operation
    except asyncio.CancelledError:
        if not received_sigterm:
            raise
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


@contextmanager
def process_lock():
    import fcntl

    Path("data").mkdir(exist_ok=True, mode=0o700)
    with open("data/bot.lock", "w") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("В этой папке бот уже запущен") from None
        yield


async def self_check(settings):
    from shelter_bot.bot import create_dispatcher
    from shelter_bot.db import Database
    from shelter_bot.runtime import sqlite_path

    path = sqlite_path(settings.database_url)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = Database(settings.database_url)
    try:
        await db.initialize(settings.admin_id_list)
        from maxapi import Bot

        from shelter_bot.service import ShelterService

        bot = Bot(token="offline-check-placeholder")
        try:
            dispatcher = create_dispatcher(bot, ShelterService(db), settings)
            print(
                json.dumps(
                    {
                        "database": "ok",
                        "max_handlers": len(dispatcher.event_handlers),
                        "admin_count": len(settings.admin_id_list),
                        "google_configured": bool(
                            settings.google_credentials_json and settings.google_spreadsheet_id
                        ),
                        "network_used": False,
                    },
                    ensure_ascii=False,
                )
            )
        finally:
            await bot.close_session()
    finally:
        await db.close()


def cli():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="MAX бот волонтёрского выгула")
    parser.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=[
            "run",
            "check",
            "check-max",
            "subscribe-webhook",
            "backup",
            "import-dogs",
        ],
    )
    parser.add_argument(
        "import_file",
        nargs="?",
        default=None,
        help="CSV-файл для команды import-dogs (по умолчанию seed/dogs.csv)",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="Обновлять данные существующих собак из CSV (для import-dogs)",
    )
    args = parser.parse_args()
    try:
        settings = Settings()
    except (ValueError, KeyError):
        print(
            "Ошибка конфигурации: проверьте .env, ADMIN_IDS, часовой пояс и настройки webhook.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    configure_logging(settings)
    from shelter_bot import runtime

    try:
        if args.command == "check-max":
            print(json.dumps(asyncio.run(runtime.check_max(settings)), ensure_ascii=False))
        elif args.command == "subscribe-webhook":
            asyncio.run(runtime.subscribe(settings))
        elif args.command == "import-dogs":
            asyncio.run(runtime.import_dogs(settings, args.import_file or "seed/dogs.csv", update=args.update))
        elif args.command == "backup":
            from shelter_bot.backup import backup_sqlite

            source = runtime.sqlite_path(settings.database_url)
            if source is None:
                raise ValueError(
                    "Для PostgreSQL используйте pg_dump; встроенный backup только SQLite"
                )
            print(backup_sqlite(source, settings.backup_dir, settings.backup_keep_days))
        elif args.command == "check":
            with process_lock():
                asyncio.run(self_check(settings))
        else:
            with process_lock():
                asyncio.run(run_with_signals(runtime.run(settings)))
    except KeyboardInterrupt:
        pass
    except Exception as error:
        logging.getLogger(__name__).error("Операция не выполнена (%s)", type(error).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    cli()
