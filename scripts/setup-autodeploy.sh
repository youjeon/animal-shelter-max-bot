#!/usr/bin/env bash
# Настройка автодеплоя: генерирует SSH-ключ для GitHub Actions и выводит
# инструкции по его установке на VDS и в GitHub Secrets.
#
# Запуск:  bash scripts/setup-autodeploy.sh

set -euo pipefail

KEY_PATH="${KEY_PATH:-$HOME/.ssh/shelter-bot-deploy}"
VDS_USER="${VDS_USER:-root}"
VDS_HOST="${VDS_HOST:-213.109.107.112}"

# 1. Ключ для деплоя
if [[ ! -f "$KEY_PATH" ]]; then
  ssh-keygen -t ed25519 -C "shelter-bot-deploy" -f "$KEY_PATH" -N ""
  echo "Сгенерирован ключ: $KEY_PATH"
else
  echo "Ключ уже существует: $KEY_PATH (повторная генерация пропущена)"
fi

echo
echo "=================================================================="
echo "ШАГ 1. Скопируйте ОТКРЫТЫЙ ключ на VDS (добавит его в authorized_keys):"
echo "  ssh-copy-id -i ${KEY_PATH}.pub ${VDS_USER}@${VDS_HOST}"
echo
echo "  Либо вручную: добавьте содержимое ${KEY_PATH}.pub в конец"
echo "  ~/.ssh/authorized_keys пользователя '${VDS_USER}' на VDS."
echo
echo "ШАГ 2. Добавьте секреты в репозиторий GitHub:"
echo "  GitHub → Settings → Secrets and variables → Actions → New repository secret"
echo "    VDS_HOST=${VDS_HOST}"
echo "    VDS_USER=${VDS_USER}"
echo "    VDS_PORT=22"
echo "    VDS_SSH_KEY=<содержимое ПРИВАТНОГО ключа ${KEY_PATH}>"
echo
echo "После этого любой push в ветку main автоматически развернёт бот на VDS."
echo "=================================================================="
echo
echo "Открытый ключ (содержимое ${KEY_PATH}.pub):"
cat "${KEY_PATH}.pub"
