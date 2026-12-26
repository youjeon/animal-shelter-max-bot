# Скилл: создание и настройка бота для мессенджера MAX

> Накопленный практический опыт по проекту «animal-shelter-max-bot» — бот
> волонтёрского выгула собак для мессенджера **MAX**. Этот файл — «скилл»:
> сжатая выжимка того, как повторить создание, настройку и развёртывание бота,
> не наступая на известные грабли. Подробности — в связанных документах.

## 1. Что это за проект

- Бот приюта: волонтёры записываются на выгул собак и визиты к кошкам,
  подтверждают/отменяют записи; администратор ведёт собак, волонтёров, фото,
  возраст собак и отчёты.
- **Стек:** Python **3.11+** · `maxapi` (SDK MAX) · SQLAlchemy 2.0 (async) +
  SQLite · APScheduler · gspread (Google Sheets) · aiohttp · pydantic-settings ·
  Pillow · VK API (фото собак из альбомов).
- **Режим работы:** по умолчанию `polling` (проще — без домена/SSL); `webhook`
  как опция (есть готовый nginx-конфиг).

## 2. Чек-лист развёртывания с нуля

1. Подключиться и получить root: `ssh root@IP`, при заходе под обычным
   пользователем — `sudo -i`.
2. Установить пакеты: `apt install python3 python3-venv python3-pip git curl`
   + `build-essential libjpeg-dev zlib1g-dev`; проверить `python3 --version`
   (**нужно 3.11+**, иначе `apt install python3.11 python3.11-venv`).
3. Создать пользователя `shelterbot` и каталог `/opt/shelter_bot` (chown на shelterbot).
4. Сделать репозиторий **публичным** и склонировать его в `/opt/shelter_bot`.
5. Создать venv и установить зависимости (`pip install -r requirements.txt` —
   там уже `SQLAlchemy[asyncio]`, который ставит `greenlet`).
6. Создать `.env` из `.env.example`, вписать `MAX_BOT_TOKEN` и `ADMIN_IDS`.
7. Проверить: `python -m shelter_bot check` (офлайн) и `check-max` (токен в сети).
8. Установить systemd-службу (`deploy/shelter-bot.service`), `enable --now`.
9. Проверить в MAX: команда `/id`, затем `/admin` для администратора.

Полная пошаговая инструкция — [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

## 3. Ключевые решения и почему

| Решение | Обоснование |
|---------|-------------|
| SQLite (по умолчанию) | ноль затрат на старте; PostgreSQL — только при большой нагрузке |
| `MODE=polling` | не нужны домен/SSL/nginx; для мелкого бота достаточно |
| Паттерн Outbox для Sheets | медленная интеграция не блокирует ответ пользователю |
| `SecretStr` + маскирование в логах | токен не попадает в `journalctl`/`logs` |
| fcntl-блокировка процесса | защита от двойного запуска бота |
| Фото из VK-альбомов (опция) | фото не раздувает БД и обновляется само — берётся последнее из альбома |

## 4. Известные грабли (важно!)

| Проблема | Причина | Решение |
|----------|---------|---------|
| `apt: Could not open lock file ... Permission denied` | команда не от root | `sudo` перед командой или `sudo -i` |
| `git clone` просит «Username/Password», падает с `Authentication failed` | репозиторий приватный | сделать репо публичным (секретов в нём нет) |
| `check` → `ImportError` без деталей | не хватает зависимости (чаще `greenlet`) | `pip install "SQLAlchemy[asyncio]"`; для диагностики — прямой импорт (см. п.5) |
| `from datetime import UTC` не работает | Python старее 3.11 | пересоздать venv на 3.11+ |
| `/admin` отвечает «Доступ разрешён только администратору» | ваш `user_id` не в `ADMIN_IDS` | вписать ID в `.env` и `systemctl restart shelter-bot` |
| В журнале `Integration job ... failed` + `Google Sheets не подключён` | Sheets не настроен (опционально) | безвредно; исчезает после подключения Sheets |
| Автодеплой падает на первом запуске | первичная установка не сделана | сначала выполнить чек-лист п.1, автодеплой обновляет уже установленного бота |

## 5. Диагностика

- `python -m shelter_bot check` — офлайн-проверка БД/конфигурации/обработчиков.
- `python -m shelter_bot check-max` — проверка токена и подписок MAX по сети.
- `sudo journalctl -u shelter-bot -f` — живой журнал службы.
- Чтобы увидеть **точную** причину `ImportError` (он скрыт), выполнить импорты
  напрямую:

  ```bash
  sudo -u shelterbot /opt/shelter_bot/.venv/bin/python -c "from shelter_bot.bot import create_dispatcher; from shelter_bot.db import Database; from shelter_bot.service import ShelterService; print('ok')"
  ```

## 6. Безопасность

- Токены (MAX, VK, webhook-секрет) живут **только** в `/opt/shelter_bot/.env`
  (права `600`); `.env` в `.gitignore` и никогда не коммитится.
- В логах секреты маскируются как `[REDACTED]`.
- root на сервере всегда может прочитать `.env` — уровень безопасности
  ограничивается защитой самого сервера.

## 7. Автодеплой

При `git push` в `main` GitHub Actions деплоит на VDS через SSH
(`.github/workflows/deploy.yml` → `scripts/update.sh`). Настройка секретов
(`VDS_HOST`, `VDS_USER`, `VDS_SSH_KEY`) — в [`docs/AUTODEPLOY.md`](docs/AUTODEPLOY.md).

## 8. Фото собак из VK-альбомов

Вместо ручной загрузки фото в БД бот может брать фото из альбомов группы VK.

- **Настройка:** `.env` — `VK_ACCESS_TOKEN` (сервисный ключ или пользовательский
  токен со scope `photos`) и `VK_GROUP_ID` (отрицательное `owner_id`).
- **Сопоставление:** альбом берётся из явной ссылки в карточке собаки
  (`vk_album_url`, формата `vk.com/album-…_…`) либо ищется по кличке (заголовок
  альбома = кличка, без учёта регистра); найденный `vk_album_id` кэшируется в БД.
- **Показ:** при записи/просмотре бот берёт последнее фото из альбома
  (`photos.get` с `count=1&rev=1`), скачивает с CDN и отправляет волонтёру.
- **Кэш:** `photo_url`/`photo_cached_at` живут ~24 ч (CDN-ссылки VK протухают);
  обновление — ежедневно в 03:30 и кнопкой «Обновить из VK-альбома» в админ-меню.
- **Фолбэк:** без VK бот работает по-старому (ручная загрузка фото); если у собаки
  нет альбома, остаётся загруженное вручную фото.
- **Безопасность:** скачивание разрешено только с доверенных хостов VK
  (`*.userapi.com`, `vk.com`, `vk.me`, `vkuser.net`) и с защитой от SSRF.

## 9. Импорт собак из справочника (xlsx → CSV)

Первичное наполнение и синхронизация таблицы `dogs`:

1. Локально сконвертировать xlsx в CSV: `python scripts/gen_dogs_csv.py <файл.xlsx>`
   (запишет `seed/dogs.csv`). Маппинг: Кличка → `name`, «Приют · Сектор» → `sector`,
   Вольер → `enclosure`, Примечание → `location_note`, вид (`DOG`/`CAT`) → `kind`;
   `birth_year` и `vk_album_url` при импорте пустые; дубли имён дедуплицируются.
2. Закоммитить и запушить `seed/dogs.csv`.
3. На сервере:
   - `python -m shelter_bot import-dogs seed/dogs.csv` — добавить новых;
   - `python -m shelter_bot import-dogs seed/dogs.csv --update` — синхронизировать
     поля `sector`/`enclosure`/`location_note`/`kind`/`birth_year`/`vk_album_url`
     существующих (фото, статус и даты прогулок не трогает).

## 10. Связанные документы

- [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) — полная инструкция установки.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — устройство и поток данных.
- [`docs/FILES.md`](docs/FILES.md) — роль и задачи каждого `.py`.
- [`docs/AUTODEPLOY.md`](docs/AUTODEPLOY.md) — автодеплой на VDS.
