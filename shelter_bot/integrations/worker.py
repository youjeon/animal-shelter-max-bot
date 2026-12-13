import asyncio
import logging

logger = logging.getLogger(__name__)


class IntegrationWorker:
    def __init__(self, service, sheets):
        self.service = service
        self.sheets = sheets
        self._lock = asyncio.Lock()

    async def run_once(self) -> int:
        completed = 0
        async with self._lock:
            for job in await self.service.pending_jobs(limit=10):
                kind = job["kind"]
                try:
                    if kind == "sheets":
                        if self.sheets is None or not self.sheets.configured:
                            raise RuntimeError("Google Sheets не подключён")
                        await self.sheets.sync()
                    elif kind == "photos":
                        if self.service.vk is None:
                            raise RuntimeError("VK не подключён")
                        dog_id = (job.get("payload") or {}).get("dog_id")
                        await self.service.refresh_photos(dog_id=dog_id)
                    else:
                        raise ValueError("Неизвестный вид задачи интеграции")
                except Exception as exc:
                    if kind == "sheets" and (self.sheets is None or not self.sheets.configured):
                        error = "Google Sheets не подключён: настройте credentials"
                    else:
                        error = f"Ошибка интеграции {kind}: {type(exc).__name__}"
                    logger.warning("Integration job %s failed: %s", job["id"], type(exc).__name__)
                    await self.service.fail_job(job["id"], error)
                else:
                    await self.service.finish_job(job["id"])
                    completed += 1
        return completed

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.run_once()
            except Exception as exc:
                logger.warning("Outbox temporarily unavailable: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=2.0)
            except TimeoutError:
                pass
