import logging
from logging.handlers import TimedRotatingFileHandler


class RedactingFormatter(logging.Formatter):
    def __init__(self, fmt=None, secrets=()):
        super().__init__(fmt)
        self.secrets = tuple(value for value in secrets if value)

    def format(self, record):
        rendered = super().format(record)
        for value in self.secrets:
            rendered = rendered.replace(value, "[REDACTED]")
        return rendered


def configure_logging(settings):
    settings.log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    formatter = RedactingFormatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s",
        secrets=(
            settings.max_bot_token.get_secret_value(),
            settings.webhook_secret.get_secret_value(),
            settings.vk_access_token.get_secret_value(),
        ),
    )
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    file = TimedRotatingFileHandler(
        settings.log_dir / "errors.log", when="midnight", backupCount=7, encoding="utf-8"
    )
    file.setLevel(logging.WARNING)
    file.setFormatter(formatter)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers[:] = [console, file]
    for name in ("httpx", "httpcore", "aiohttp.access"):
        logging.getLogger(name).setLevel(logging.WARNING)
