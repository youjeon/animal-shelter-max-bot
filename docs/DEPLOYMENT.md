# Установка и настройка бота на VDS

Пошаговая инструкция по развёртыванию бота волонтёрского выгула собак на
сервере **213.109.107.112** (Linux). Бот работает в мессенджере **MAX** через
SDK `maxapi` и хранит данные в **SQLite** (по умолчанию), синхронизируя их в
Google Sheets.

---

## 1. Общая схема работы бота

- Волонтёры и администраторы общаются с ботом в личном диалоге MAX.
- Бот получает сообщения одним из двух способов:
  - **polling** — бот сам опрашивает сервер MAX (не требует домен/SSL);
  - **webhook** — MAX присылает обновления на публичный HTTPS-адрес
    (нужны домен и SSL-сертификат).
- Данные хранятся в SQLite (`data/shelter.db`); ежедневно делается резервная
  копия (задача планировщика в 03:15), данные справочников и календаря
  выгружаются в Google Sheets.
- Служебные операции (синхронизация таблиц) выполняются фоновым воркером через
  очередь задач (таблица `outbox`), чтобы не блокировать ответы пользователю.

Точка входа — пакет `shelter_bot`:

```bash
python -m shelter_bot run        # запуск бота (polling или webhook)
python -m shelter_bot check      # локальная проверка (БД, конфигурация, не в сеть)
python -m shelter_bot check-max  # проверка токена MAX по сети
python -m shelter_bot backup     # ручная резервная копия SQLite
python -m shelter_bot subscribe-webhook  # подписка webhook после настройки
```

---

## 2. Требования к серверу

| Компонент | Минимум |
|-----------|---------|
| CPU / RAM | 1 vCPU / 1 GB RAM (до ~200 пользователей) |
| ОС | Ubuntu 20.04+ или Debian 11+ (проверено для Ubuntu 22.04/24.04) |
| Python | **3.11+** (рекомендуется 3.11/3.12) |
| Сеть | исходящий доступ к `*.max.ru` / `*.oneme.ru` и `sheets.googleapis.com` |

Дополнительно (только для режима webhook): домен, указывающий на IP сервера, и
порты 80/443.

> Примечание: код использует `fcntl` (блокировка процесса) и сигналы, поэтому
> работает **только на Linux/macOS**, не на Windows.

---

## 3. Подключение к серверу и права root

```bash
ssh root@213.109.107.112
```

**Важно про права.** Все команды ниже (установка пакетов, создание пользователя,
запуск службы) требуют **root**. Если вы зашли не под root, а под обычным
пользователем (например, `srv1383` у провайдера Timeweb) — выполните команды
`apt`, `useradd`, `systemctl` через `sudo`, либо сразу переключитесь на root:

```bash
sudo -i
```

После `sudo -i` промпт сменится на `root@...` (проверьте `whoami` → `root`), и
команды этого руководства можно выполнять как есть. Если `sudo -i` пишет
«not in the sudoers file», зайдите напрямую через `ssh root@213.109.107.112`
(пароль root приходит от хостинг-провайдера).

> Признак нехватки прав — ошибка при `apt` вида
> `E: Could not open lock file /var/lib/apt/lists/lock ... Permission denied`.
> Она означает, что команда выполняется не от root.

---

## 4. Установка системных компонентов

```bash
# Обновим пакеты
sudo apt update && sudo apt upgrade -y

# Python, виртуальное окружение и вспомогательные инструменты
sudo apt install -y python3 python3-venv python3-pip git curl

# Сборка нативных зависимостей (для Pillow и т.п.)
sudo apt install -y build-essential libjpeg-dev zlib1g-dev
```

Проверьте версию Python — боту нужен **3.11+**:

```bash
python3 --version
```

- Если **3.11 и выше** (на Ubuntu 24.04 это 3.12) — всё готово, используйте `python3` далее.
- Если **3.10 или ниже** (например, Ubuntu 22.04) — установите 3.11:

  ```bash
  sudo apt install -y python3.11 python3.11-venv
  ```

  и в командах ниже пишите `python3.11` вместо `python3`.


---

## 5. Создание пользователя и каталогов

```bash
# Отдельный непривилегированный пользователь
sudo useradd --system --create-home --shell /usr/sbin/nologin shelterbot

# Каталог проекта
sudo mkdir -p /opt/shelter_bot
sudo chown shelterbot:shelterbot /opt/shelter_bot
```

---

## 6. Получение исходного кода

Склонируйте репозиторий в `/opt/shelter_bot`.

> **Про видимость репозитория.** Чтобы `git clone`/`git pull` работали по HTTPS
> **без запроса логина/пароля**, репозиторий должен быть **публичным**
> (GitHub → Settings → Danger Zone → Change visibility → make public). Если он
> приватный, git спросит «Username/Password» и завершится ошибкой
> `Authentication failed`. Сделайте репозиторий публичным (в нём нет секретов —
> `.env` в git не попадает) либо настройте Personal Access Token.

```bash
# Клонировать репозиторий (от пользователя shelterbot, которому принадлежит каталог)
sudo -u shelterbot git clone https://github.com/youjeon/animal-shelter-max-bot.git /opt/shelter_bot
```

> Если предыдущая неудачная попытка оставила непустой каталог `/opt/shelter_bot`,
> сначала очистите его: `rm -rf /opt/shelter_bot`, затем повторите `mkdir`/`chown`
> из шага 5 и клонирование снова.

> Важно про структуру каталогов. Точка входа — пакет `shelter_bot` (именно папка
> с файлами `__init__.py`, `__main__.py`, `bot.py`, `config.py` и др.), а сам бот
> запускается из корня проекта командой `python -m shelter_bot`. Поэтому итоговое
> расположение должно быть таким:

```text
/opt/shelter_bot/                  # корень проекта = рабочий каталог (WorkingDirectory)
├── shelter_bot/                   # ← пакет с исходным кодом
│   ├── __init__.py
│   ├── __main__.py
│   ├── bot.py
│   ├── config.py
│   ├── db.py
│   ├── main.py
│   ├── models.py
│   ├── runtime.py
│   ├── service.py
│   ├── logging_setup.py
│   ├── photo_storage.py
│   ├── backup.py
│   └── integrations/
│       ├── __init__.py
│       ├── sheets.py
│       └── worker.py
├── requirements.txt
├── deploy/
│   ├── shelter-bot.service
│   └── nginx.conf
├── .env.example
├── .env                            # создаётся на шаге 8
├── data/                           # создаётся ботом автоматически
├── logs/                           # создаётся ботом автоматически
└── backups/                        # создаётся ботом автоматически
```


---

## 7. Создание виртуального окружения и установка зависимостей

```bash
cd /opt/shelter_bot

# Виртуальное окружение (python3 = проверенная на шаге 4 версия 3.11+)
sudo -u shelterbot python3 -m venv .venv

# Установка зависимостей
sudo -u shelterbot .venv/bin/pip install --upgrade pip
sudo -u shelterbot .venv/bin/pip install -r requirements.txt
```

---

## 8. Настройка переменных окружения (.env)

```bash
sudo -u shelterbot cp .env.example .env
sudo -u shelterbot chmod 600 .env
sudo -u shelterbot nano .env
```

Минимально необходимые параметры для запуска:

```ini
MAX_BOT_TOKEN=токен_из_панели_разработчика_MAX
MODE=polling
DATABASE_URL=sqlite+aiosqlite:///./data/shelter.db
ADMIN_IDS=ваш_max_user_id
TIMEZONE=Europe/Moscow
```

Полный список и описание всех переменных — в файле
[`.env.example`](../.env.example). Краткая расшифровка:

| Переменная | Описание |
|------------|----------|
| `MAX_BOT_TOKEN` | Токен бота (обязательно) |
| `MODE` | `polling` (по умолчанию) или `webhook` |
| `DATABASE_URL` | DSN БД; по умолчанию SQLite `sqlite+aiosqlite:///./data/shelter.db` |
| `ADMIN_IDS` | MAX user_id администраторов через запятую |
| `TIMEZONE` | Часовой пояс (по умолчанию `Europe/Moscow`) |
| `STALE_DAYS` | Порог «давно без прогулки» для отчёта (по умолчанию 7) |
| `BOOKING_HORIZON_DAYS` | Горизонт записи вперёд, дней (по умолчанию 60) |
| `GOOGLE_CREDENTIALS_JSON` | Путь к JSON сервисного аккаунта Google |
| `GOOGLE_SPREADSHEET_ID` | ID таблицы Google Sheets |
| `WEBHOOK_URL` / `WEBHOOK_SECRET` / `WEBHOOK_PATH` / `WEBHOOK_HOST` / `WEBHOOK_PORT` | Настройки webhook |

### 8.1 Как получить MAX_BOT_TOKEN

1. Зайдите в панель разработчика MAX: <https://dev.max.ru>.
2. Создайте (или выберите) бота и скопируйте его токен.
3. Вставьте токен в `MAX_BOT_TOKEN`.

Проверить токен можно командой:

```bash
sudo -u shelterbot .venv/bin/python -m shelter_bot check-max
```

Она вернёт `user_id`, `username` и имя бота.

### 8.2 Как узнать свой MAX user_id (для ADMIN_IDS)

1. Запустите бота (шаг 9) в режиме polling.
2. Напишите боту в личном диалоге команду `/id`.
3. Бот вернёт ваш `user_id` — укажите его в `ADMIN_IDS` и перезапустите бота.

> Без `ADMIN_IDS` админ-функции недоступны; бот предупредит об этом в журнале.
> Добавить администратора позже можно через `/admin` → «Волонтёры» →
> «Назначить администратором».

### 8.3 Настройка Google Sheets (необязательно)

Интеграция отключена по умолчанию (пустые `GOOGLE_CREDENTIALS_JSON` и
`GOOGLE_SPREADSHEET_ID`) — бот продолжит работать, но не будет выгружать данные
в таблицу. Для включения:

1. В Google Cloud Console создайте сервисный аккаунт и включите Google Sheets API.
2. Скачайте JSON-ключ и положите его, например, в
   `/opt/shelter_bot/google-credentials.json`.
3. Укажите `GOOGLE_CREDENTIALS_JSON=/opt/shelter_bot/google-credentials.json`.
4. Создайте таблицу Google Sheets, откройте к ней доступ сервисному аккаунту
   (email из JSON-файла) как редактору.
5. Укажите `GOOGLE_SPREADSHEET_ID` (взять из URL таблицы).

> Локаль таблицы должна быть `ru_RU` или `en_US` (используется в формулах).

---

## 9. Проверка перед запуском

```bash
cd /opt/shelter_bot
sudo -u shelterbot .venv/bin/python -m shelter_bot check
```

Ожидаемый результат — JSON-строка, например:

```json
{"database": "ok", "max_handlers": 3, "admin_count": 1, "google_configured": false, "network_used": false}
```

Разбор полей:

- `database: ok` — база создана и инициализирована;
- `max_handlers: 3` — зарегистрировано 3 обработчика событий;
- `admin_count` — сколько администраторов взято из `ADMIN_IDS`;
- `google_configured: false` — Google Sheets не подключён (нормально, он опционален);
- `network_used: false` — проверка **офлайн**, токен ещё не проверялся в сети.

### Проверка токена в сети

`check` не обращался в интернет, поэтому отдельно проверьте токен:

```bash
sudo -u shelterbot .venv/bin/python -m shelter_bot check-max
```

Ожидается JSON с `"ok": true`, именем бота (`username`) и `webhook_count: 0`.
Если `webhook_count` больше нуля — у бота уже есть webhook-подписка (см. раздел
14); если ошибка — неверный токен или нет доступа к сети.

### Если `check` падает с ошибкой импорта

Команда `check` не показывает детали и пишет лишь `... Операция не выполнена
(ImportError)`. Чтобы увидеть точную причину, выполните импорты напрямую:

```bash
sudo -u shelterbot /opt/shelter_bot/.venv/bin/python -c "from shelter_bot.bot import create_dispatcher; from shelter_bot.db import Database; from shelter_bot.service import ShelterService; print('ok')"
```

Полный traceback укажет на недостающий модуль. Частый случай —
`ModuleNotFoundError: No module named 'greenlet'` — лечится установкой
дополнения asyncio:

```bash
sudo -u shelterbot .venv/bin/pip install "SQLAlchemy[asyncio]"
```

(в актуальном `requirements.txt` эта зависимость уже учтена).

---

## 10. Запуск в качестве системной службы (systemd)

Скопируйте готовый юнит:

```bash
sudo cp /opt/shelter_bot/deploy/shelter-bot.service /etc/systemd/system/shelter-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now shelter-bot
```

Проверка статуса и журнала:

```bash
sudo systemctl status shelter-bot
sudo journalctl -u shelter-bot -f
```

> Юнит `deploy/shelter-bot.service` предполагает каталог `/opt/shelter_bot` и
> виртуальное окружение `/opt/shelter_bot/.venv`, пользователя `shelterbot`.
> Если пути другие — отредактируйте `WorkingDirectory`, `ExecStart`, `User`/`Group`.

### Полезные команды

```bash
sudo systemctl restart shelter-bot   # перезапуск
sudo systemctl stop shelter-bot      # остановка
sudo systemctl status shelter-bot    # статус
```

### Проверка работы бота

В статусе должно быть `active (running)`. В журнале при успешном старте видны
строки: `MAX бот запущен в режиме разработки polling`, `Бот: @...`,
`Зарегистрировано 3 обработчиков событий`. Затем откройте личный чат с ботом в
MAX и отправьте `/id` — бот должен ответить вашим `user_id`.

### Ожидаемые предупреждения (это нормально)

- `Google Sheets не подключён; задачи сохраняются...` — интеграция с таблицей
  выключена (она опциональна).
- `Integration job ... failed: RuntimeError` — фоновый воркер не может выгрузить
  данные в таблицу Google Sheets, которой нет. Безвредно: задача повторяется с
  экспоненциальной задержкой (вплоть до 1 раза в час). Исчезает после
  подключения Google Sheets (раздел 8.3).


---

## 11. Резервное копирование и логи

- **Логи:** `logs/errors.log` (уровень WARNING и выше, ротация каждую полночь, 7
  файлов). Токены маскируются (`[REDACTED]`). Всё дублируется в журнал systemd.
- **Резервные копии:** создаются автоматически ежедневно в 03:15 (планировщик) в
  каталог `backups/` с проверкой целостности (`PRAGMA integrity_check`). Хранятся
  `BACKUP_KEEP_DAYS` (по умолчанию 14) дней.
- **Ручная копия:**

  ```bash
  sudo -u shelterbot .venv/bin/python -m shelter_bot backup
  ```

- **Ежедневное обслуживание:** в 03:00 запускается задача `schedule_maintenance`
  (ставит синхронизацию таблиц в очередь).

Восстановление: в каталоге `backups/` лежит обычный файл SQLite
(`shelter-<дата>.sqlite3`), который можно скопировать обратно на место
`data/shelter.db` при остановленном боте.

---

## 12. Настройка брандмауэра

Для режима polling достаточно открыть только SSH (порт 22):

```bash
sudo ufw allow OpenSSH
sudo ufw enable
```

Для режима webhook дополнительно открыть 80 и 443:

```bash
sudo ufw allow 'Nginx Full'
```

> Встроенный aiohttp-сервер слушает на `127.0.0.1:8080` и наружу не торчит;
> трафик принимает только nginx.

---

## 13. Режим webhook (необязательно)

Если нужен webhook вместо polling (например, чтобы не держать постоянное
соединение опроса), выполните:

1. Привяжите домен A-записью к IP `213.109.107.112`.
2. Получите SSL-сертификат:

   ```bash
   sudo apt install -y nginx certbot python3-certbot-nginx
   sudo certbot --nginx -d ваш-домен.ru
   ```

3. Установите конфиг nginx:

   ```bash
   sudo cp /opt/shelter_bot/deploy/nginx.conf /etc/nginx/sites-available/shelter-bot
   sudo ln -s /etc/nginx/sites-available/shelter-bot /etc/nginx/sites-enabled/
   sudo nginx -t && sudo systemctl reload nginx
   ```

   Замените `ваш-домен.ru` в `nginx.conf` на реальный домен.

4. Обновите `.env`:

   ```ini
   MODE=webhook
   WEBHOOK_URL=https://ваш-домен.ru/webhook
   WEBHOOK_SECRET=<вывод команды: openssl rand -hex 32>
   WEBHOOK_PATH=/webhook
   WEBHOOK_HOST=127.0.0.1
   WEBHOOK_PORT=8080
   ```

5. Запустите бота и подпишите webhook:

   ```bash
   sudo systemctl restart shelter-bot
   sudo -u shelterbot .venv/bin/python -m shelter_bot subscribe-webhook
   ```

> `WEBHOOK_SECRET` должен быть не короче 32 символов, а путь в `WEBHOOK_URL`
> обязан совпадать с `WEBHOOK_PATH` — это проверяется при старте.

---

## 14. Диагностика частых проблем

| Проблема | Причина / решение |
|----------|-------------------|
| `apt` пишет `Could not open lock file ... Permission denied` | Команда выполняется не от root. Используйте `sudo`, либо `sudo -i`. |
| `git clone` спрашивает «Username/Password» и падает с `Authentication failed` | Репозиторий приватный. Сделайте его публичным (см. раздел 6) либо настройте PAT. |
| `check` завершается с `... Операция не выполнена (ImportError)` | Подробности скрыты. Выполните прямой импорт (раздел 9), чтобы увидеть traceback. Часто не хватает `greenlet` → `pip install "SQLAlchemy[asyncio]"`. |
| `Ошибка конфигурации...` при старте | Неверный `.env`: проверьте `MAX_BOT_TOKEN`, `ADMIN_IDS` (положительные числа), `TIMEZONE`, webhook-настройки (если `MODE=webhook`). |
| Polling не стартует: «у бота уже есть webhook-подписка» | У бота уже зарегистрирован webhook. Либо удалите подписку, либо переключите `MODE=webhook`. |
| `check-max` не отвечает | Нет доступа к `*.max.ru`/`*.oneme.ru`, неверный токен или сетевой файрвол. |
| Фото не загружается | Бот принимает только JPEG/PNG/WebP до 10 МБ и только ссылки с доверенных серверов MAX. Пришлите фото как «изображение», а не файл/ссылку. |
| Google Sheets не обновляется | Не заполнены `GOOGLE_CREDENTIALS_JSON`/`GOOGLE_SPREADSHEET_ID`, аккаунту не выдан доступ, или локаль таблицы не `ru_RU`/`en_US`. См. `journalctl -u shelter-bot`. |
| Бот не отвечает | `sudo systemctl status shelter-bot` и `sudo journalctl -u shelter-bot -n 100`. |

---

## 15. Обновление бота

Вручную:

```bash
cd /opt/shelter_bot
sudo -u shelterbot git pull
sudo -u shelterbot .venv/bin/pip install -r requirements.txt
sudo systemctl restart shelter-bot
```

То же самое делает готовый скрипт `scripts/update.sh`:

```bash
sudo bash /opt/shelter_bot/scripts/update.sh
```

**Автодеплой.** Эти действия можно автоматизировать: при каждом `git push` в
`main` GitHub Actions подключается к серверу по SSH и выполняет `update.sh`
(workflow `.github/workflows/deploy.yml`). Настройка секретов (`VDS_HOST`,
`VDS_USER`, `VDS_SSH_KEY` и др.) описана в
[`docs/AUTODEPLOY.md`](AUTODEPLOY.md).


---

## Приложение: полный список команд CLI

```bash
python -m shelter_bot run             # запуск (polling или webhook, по MODE)
python -m shelter_bot check           # офлайн-проверка БД и конфигурации
python -m shelter_bot check-max       # проверка токена и подписок MAX (сеть)
python -m shelter_bot subscribe-webhook  # регистрация webhook
python -m shelter_bot backup          # ручная резервная копия SQLite
python -m shelter_bot import-dogs seed/dogs.csv            # импорт собак (пропуск существующих)
python -m shelter_bot import-dogs seed/dogs.csv --update   # синхронизация данных с CSV
```



