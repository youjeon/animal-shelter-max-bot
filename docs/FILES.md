# Описание файлов программы

Этот документ описывает роль и задачи каждого файла с исходным кодом
(`*.py`). Это справочник «что за чем отвечает» — дополняет
[`ARCHITECTURE.md`](ARCHITECTURE.md), где описан поток данных и общие решения.

Все файлы, кроме двух служебных, находятся в пакете `shelter_bot/`; интеграции
вынесены в подпакет `shelter_bot/integrations/`.

---

## Корень пакета `shelter_bot/`

### `__init__.py`

- **Роль:** маркер пакета `shelter_bot`.
- **Задачи:** файл пустой — объявляет каталог пакетом Python, чтобы работали
  импорты вида `from shelter_bot.config import Settings`.

### `__main__.py`

- **Роль:** точка входа при запуске `python -m shelter_bot`.
- **Задачи:** импортирует функцию `cli` из `shelter_bot.main` и вызывает её,
  передавая аргументы командной строки.

### `main.py`

- **Роль:** интерфейс командной строки (CLI) и обвязка запуска.
- **Задачи:**
  - `cli()` — разбор аргументов через `argparse`: команды `run`, `check`,
    `check-max`, `subscribe-webhook`, `backup`; создаёт `Settings`, настраивает
    логирование, раздаёт управление в `runtime`.
  - `run_with_signals()` — асинхронная обёртка с корректной обработкой
    `SIGTERM` (отмена запущенной операции).
  - `process_lock()` — блокировка на основе `fcntl` (файл `data/bot.lock`),
    чтобы в одной папке не могли работать два экземпляра бота.
  - `self_check()` — офлайн-проверка: инициализация БД и диспетчера без выхода
    в сеть, вывод сводки в JSON.
  - Устанавливает `umask(077)`, чтобы файлы БД/логов/бэкапов создавались только
    с правами владельца.

### `config.py`

- **Роль:** конфигурация приложения.
- **Задачи:**
  - `Settings` (наследник `pydantic_settings.BaseSettings`) читает переменные из
    файла `.env`: `MAX_BOT_TOKEN`, `MODE`, `DATABASE_URL`, `ADMIN_IDS`,
    `TIMEZONE`, `STALE_DAYS`, `BOOKING_HORIZON_DAYS`, `GOOGLE_*`, `WEBHOOK_*`,
    `LOG_DIR`, `BACKUP_DIR`, `BACKUP_KEEP_DAYS`.
  - Свойство `admin_id_list` превращает строку `ADMIN_IDS` в кортеж целых чисел.
  - Валидатор `validate_runtime` проверяет часовой пояс, положительность
    `ADMIN_IDS`, корректность `WEBHOOK_PATH`, а для режима webhook — HTTPS в
    `WEBHOOK_URL`, совпадение пути и длину `WEBHOOK_SECRET` (≥ 32 символа).

### `models.py`

- **Роль:** схема данных (ORM-модели SQLAlchemy 2.0).
- **Задачи:** объявляет базовый класс `Base` и модели:
  - `Volunteer` — волонтёры (`max_user_id`, `full_name`, `status`, `registered_at`).
  - `Admin` — администраторы (по `max_user_id`).
  - `Dog` — собаки (кличка, сектор, вольер, ориентиры, фото, `last_walk_date`, `status`).
  - `Booking` — записи на прогулку (волонтёр, собака, дата, статус).
  - `Outbox` — очередь задач интеграции (kind, payload, попытки, статус).
  - `Scheme` — схемы приютов (`key` = `new`/`old`, фото и mime).
  - Частичный уникальный индекс `uq_dog_occupied_day`, запрещающий две активные
    записи на одну собаку в один день.

### `db.py`

- **Роль:** доступ к базе данных.
- **Задачи:**
  - `Database` — создание асинхронного движка и фабрики сессий
    (`create_async_engine`, `async_sessionmaker`).
  - Для SQLite включает `PRAGMA foreign_keys=ON` и `busy_timeout`.
  - `initialize()` — создание таблиц (`Base.metadata.create_all`), досоздание
    недостающих колонок через `ALTER TABLE` и добавление администраторов.
  - `transaction()` — контекст транзакции (с `BEGIN IMMEDIATE` для SQLite).
  - `close()` — корректное завершение движка.

### `runtime.py`

- **Роль:** оркестрация запуска и жизненного цикла.
- **Задачи:**
  - `sqlite_path()` — извлечение пути к файлу SQLite из `DATABASE_URL`.
  - `build_scheduler()` — планировщик APScheduler: ежедневное обслуживание в
    03:00 и резервное копирование SQLite в 03:15.
  - `resources()` — асинхронный контекстный менеджер, который поднимает БД,
    `ShelterService`, бота, диспетчер, `SheetsSync`, фоновый воркер и
    планировщик и корректно всё закрывает.
  - `run()` — главный цикл: проверка токена, запуск polling или webhook.
  - `check_max()` — проверка токена и подписок MAX по сети.
  - `subscribe()` — регистрация webhook-подписки в MAX.

### `bot.py`

- **Роль:** уровень представления и транспорта — обработчики сообщений,
  клавиатуры и отправка ответов в MAX.
- **Задачи:**
  - `PublicPhotoResolver` и `_validate_photo_url` — безопасная загрузка фото
    (только доверенные домены MAX, защита от SSRF).
  - `download_max_photo()` — скачивание фото по URL с проверкой размера и формата.
  - `View` — модель ответа боту: текст, кнопки, фото.
  - `BotController` — вся логика диалога: `handle_message`,
    `handle_callback`, обработка команд (`/walk`, `/confirm`, `/my_walks`,
    `/settings`, `/admin`), постраничные меню, карточка собаки, отчёты и машина
    состояний ввода (`_input`), приём фото (`_receive_photo`).
  - `MAXTransport.send()` — отправка сообщений с inline-клавиатурой и фото.
  - `create_dispatcher()` — регистрация обработчиков maxapi
    (`bot_started`, `message_created`, `message_callback`).

### `dog_menu.py`

- **Роль:** чистые (без БД и SDK мессенджера) функции меню «Собаки».
- **Задачи:**
  - `shelter_of()` / `section_of()` — разбор поля `sector` формата
    «Приют · Сектор».
  - `location_key()` / `name_key()` — ключи сортировки по расположению и алфавиту.
  - `is_stale()` — признак «не гуляла более N дней» (по умолчанию 14).
  - `marks()` — маркеры статуса: 🔵 занята сегодня/завтра, 🟡 не гуляла, 🐱 кошка.
  - `distinct_shelters()/sections()/enclosures()` и `matches_location()` —
    опции и проверка фильтра по месторасположению.

### `service.py`

- **Роль:** доменная (бизнес) логика приюта.
- **Задачи:**
  - `DomainError` — базовое исключение бизнес-ошибок.
  - Вспомогательные валидаторы: `_text`, `_date`, `_identity`, сериализация `_record`.
  - `ShelterService` — операции: `register`, `profile`, `rename`, `dogs`,
    `available_dogs`, `dog`, `book`, `my_walks`, `complete`, `cancel`,
    `add_dog`, `edit_dog`, `archive_dog`, `restore_dog`, `volunteers`,
    `set_blocked`, `grant_admin`, `report`, `request_sync`, `snapshot`,
    `get_dog_photo`, `set_dog_photo` и работа с очередью `outbox`
    (`pending_jobs`, `finish_job`, `fail_job`, `schedule_maintenance`).
  - Проверяет права (администратор/волонтёр), блокировки и конфликты брони.

### `photo_storage.py`

- **Роль:** обработка фотографий собак.
- **Задачи:**
  - `PhotoValidationError` — ошибка валидации фото.
  - `prepare_photo()` — проверка формата (JPEG/PNG/WebP), размера (до 10 МБ),
    разрешения и отсутствия анимации; нормализация (поворот по EXIF) и
    перекодирование в JPEG или PNG с сохранением прозрачности.

### `logging_setup.py`

- **Роль:** настройка логирования.
- **Задачи:**
  - `RedactingFormatter` — маскирует секреты (`[REDACTED]`) в логах.
  - `configure_logging()` — консольный и файловый обработчики
    (`logs/errors.log` с ротацией раз в сутки, 7 файлов), уровни логирования
    для «шумных» библиотек.

### `backup.py`

- **Роль:** резервное копирование базы данных.
- **Задачи:**
  - `backup_sqlite()` — создание копии SQLite в `backups/` с уникальным именем и
    временной меткой, проверка целостности (`PRAGMA integrity_check`), удаление
    устаревших копий по `BACKUP_KEEP_DAYS`.

---

## Подпакет `shelter_bot/integrations/`

### `integrations/__init__.py`

- **Роль:** маркер подпакета `integrations`.
- **Задачи:** файл пустой.

### `integrations/sheets.py`

- **Роль:** интеграция с Google Sheets.
- **Задачи:**
  - Константы `SCOPES` и `COLORS` (цвета ячеек для брони/выгула/секторов).
  - `_formula_separator()` и `_localize_formula()` — учёт локали таблицы
    (`ru_RU` — точка с запятой, `en_US` — запятая) в формулах.
  - `build_projection()` — построение данных для выгрузки: листы «Собаки»,
    «Волонтёры» и календари по месяцам с формулами итогов.
  - `SheetsSync` — открытие таблицы по ID, повторные попытки (`_retry`),
    запись значений/формул/цветов (`_write`) и метод `sync()`.

### `integrations/worker.py`

- **Роль:** фоновый воркер очереди задач.
- **Задачи:**
  - `IntegrationWorker.run_once()` — берёт задачи `outbox` со статусом `PENDING`
    и выполняет их (сейчас — синхронизация Sheets).
  - `run()` — бесконечный цикл с ожиданием по событию остановки, обрабатывающий
    очередь каждые ~2 секунды; ошибки фиксирует через `fail_job` с backoff.

---

## Итоговая карта зависимостей

```text
__main__.py ──► main.py ──► runtime.py ──► bot.py ──► service.py ──► db.py / models.py
                                 │              │
                                 │              └──► photo_storage.py
                                 │
                      config.py ─┘ (настройки везде)
                      logging_setup.py (везде)

runtime.py ──► integrations/worker.py ──► integrations/sheets.py
```

