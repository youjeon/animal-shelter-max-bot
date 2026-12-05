#!/usr/bin/env bash
# Обновление бота на сервере: синхронизация исходников, установка зависимостей и
# перезапуск systemd-службы. Используйте после `git push` или правок на сервере.
#
# Запуск:  sudo bash scripts/update.sh
# Пути и имя службы можно переопределить через переменные окружения.

set -euo pipefail

APP_DIR="${APP_DIR:-/opt/shelter_bot}"
SERVICE="${SERVICE:-shelter-bot}"
RUN_USER="${RUN_USER:-shelterbot}"

cd "$APP_DIR"

echo "==> Обновление исходников из репозитория"
sudo -u "$RUN_USER" git pull

echo "==> Установка зависимостей"
sudo -u "$RUN_USER" .venv/bin/pip install -r requirements.txt

echo "==> Перезапуск службы $SERVICE"
sudo systemctl restart "$SERVICE"

echo "==> Статус службы"
sudo systemctl --no-pager --lines=20 status "$SERVICE"
