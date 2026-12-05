# Автодеплой на VDS

Автоматическое развёртывание бота: при каждом `git push` в ветку `main`
GitHub Actions подключается к серверу **213.109.107.112** по SSH и выполняет
`scripts/update.sh` (обновление исходников, установка зависимостей, перезапуск
systemd-службы).

## Как это устроено

```text
git push (main) ──► GitHub Actions (.github/workflows/deploy.yml)
                        │  SSH по ключу VDS_SSH_KEY
                        ▼
                  VDS: scripts/update.sh
                        │  git pull + pip install +
                        ▼        systemctl restart shelter-bot
```

Workflow использует action [`appleboy/ssh-action`](https://github.com/appleboy/ssh-action)
и читает параметры подключения из секретов репозитория.

## Требуемые секреты GitHub

| Секрет | Значение |
|--------|----------|
| `VDS_HOST` | IP/домен сервера: `213.109.107.112` |
| `VDS_USER` | пользователь для SSH: `root` (или sudo-пользователь) |
| `VDS_PORT` | порт SSH, обычно `22` |
| `VDS_SSH_KEY` | приватный SSH-ключ деплоя |

> Если `VDS_USER` — не `root`, у него должен быть настроен `sudo` без пароля
> (NOPASSWD), т.к. `scripts/update.sh` вызывает `sudo`.

## Настройка (однократно)

На своей машине выполните вспомогательный скрипт:

```bash
bash scripts/setup-autodeploy.sh
```

Он сгенерирует ключ `~/.ssh/shelter-bot-deploy` и выведет пошаговые инструкции.
Коротко:

1. **Установить открытый ключ на VDS:**

   ```bash
   ssh-copy-id -i ~/.ssh/shelter-bot-deploy.pub root@213.109.107.112
   ```

2. **Добавить секреты в GitHub** (Settings → Secrets and variables → Actions →
   New repository secret): `VDS_HOST`, `VDS_USER`, `VDS_PORT`, `VDS_SSH_KEY`
   (содержимое приватного ключа).

Готово. Теперь каждый push в `main` запускает деплой; статус виден во вкладке
Actions.

## Ручной запуск

Деплой можно запустить вручную без нового коммита: вкладка **Actions →
Deploy to VDS → Run workflow**.

## Проверка

После деплоя статус службы можно посмотреть на сервере:

```bash
sudo systemctl status shelter-bot
sudo journalctl -u shelter-bot -n 50
```

## Безопасность

- Храните приватный ключ только в секретах GitHub и не публикуйте его в
  репозитории.
- Используйте отдельный ключ именно для деплоя (не переиспользуйте личный).
- При необходимости сузьте права SSH-пользователя: дайте ему доступ только к
  командам обновления через `sudoers`, либо выполните деплой через выделенного
  пользователя с ограниченной оболочкой.
