# Animal Shelter MAX Bot

Бот для автоматизации волонтёрского выгула собак в приюте. Работает в
мессенджере **MAX** (через SDK [`maxapi`](https://pypi.org/project/maxapi/)).

Бот позволяет волонтёрам записываться на прогулку с собакой, подтверждать или
отменять записи, а администраторам приюта — вести учёт собак и волонтёров,
загружать фотографии и формировать отчёты. Данные справочников и календаря
выгружаются в Google Sheets.

## Возможности

- Регистрация волонтёра через `/start` (имя и фамилия).
- Запись на прогулку `/walk`: выбор даты и свободной собаки, показ карточки с
  фото и расположением.
- Подтверждение `/confirm` и отмена выгула; автообновление даты последней
  прогулки собаки.
- Админ-панель `/admin`: добавление/редактирование/архивирование собак, загрузка
  фото, управление волонтёрами и правами, отчёт за месяц.
- Синхронизация календаря и справочников в Google Sheets через фоновую очередь
  задач (не блокирует ответы).
- Ежедневное обслуживание (03:00) и резервное копирование SQLite (03:15).

## Технологии

Python 3.11+, `maxapi` (SDK MAX), SQLAlchemy 2.0 (async) + SQLite,
APScheduler, gspread (Google Sheets), aiohttp, pydantic-settings.

## Структура репозитория

```text
.
├── shelter_bot/          # исходный код (пакет)
│   ├── bot.py            #   обработчики, клавиатуры, транспорт (MAX)
│   ├── service.py        #   доменная логика
│   ├── db.py, models.py  #   доступ к данным (SQLAlchemy 2.0, async)
│   ├── config.py         #   настройки из .env
│   ├── main.py           #   CLI-точка входа
│   ├── runtime.py        #   оркестрация: polling/webhook, планировщик
│   ├── photo_storage.py  #   обработка фотографий
│   ├── logging_setup.py  #   логирование с маскированием секретов
│   ├── backup.py         #   резервное копирование SQLite
│   └── integrations/     #   Google Sheets и фоновый воркер очереди задач
├── docs/                 # документация (установка, архитектура)
├── tests/                # тесты (pytest)
├── deploy/               # systemd-юнит и конфиг nginx
├── scripts/              # вспомогательные скрипты
├── .github/workflows/    # CI (тесты) и автодеплой на VDS
├── requirements.txt      # основные зависимости
├── requirements-dev.txt  # зависимости для разработки и тестов
└── .env.example          # образец конфигурации
```

## Документация

- **[SKILL.md](SKILL.md)** — накопленный опыт: чек-лист, решения и известные грабли.
- **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)** — пошаговая инструкция по установке
  и настройке бота на VDS (сервер 213.109.107.112).
- **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** — внутреннее устройство, модули
  и поток данных.
- **[docs/FILES.md](docs/FILES.md)** — роль и задачи каждого файла `.py`.
- **[docs/AUTODEPLOY.md](docs/AUTODEPLOY.md)** — настройка автодеплоя на VDS.
- **[.env.example](.env.example)** — описание всех переменных окружения.

## Автодеплой

При каждом push в ветку `main` GitHub Actions разворачивает бот на сервере через
SSH (`.github/workflows/deploy.yml`). Подробности и первичная настройка — в
[`docs/AUTODEPLOY.md`](docs/AUTODEPLOY.md).

## Тестирование

```bash
pip install -r requirements-dev.txt
pytest
```

Подробнее о структуре кода — в [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Быстрый старт (локально)

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # заполните MAX_BOT_TOKEN и ADMIN_IDS
.venv/bin/python -m shelter_bot check
.venv/bin/python -m shelter_bot run
```
