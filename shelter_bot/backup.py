import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path


def backup_sqlite(source: Path, directory: Path, keep_days: int = 14) -> Path:
    source = Path(source).resolve(strict=True)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    destination = directory / f"shelter-{stamp}.sqlite3"
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with (
            sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True) as origin,
            sqlite3.connect(destination) as target,
        ):
            origin.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Проверка резервной копии SQLite не пройдена")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    cutoff = datetime.now(UTC) - timedelta(days=keep_days)
    for old in directory.glob("shelter-*.sqlite3"):
        if datetime.fromtimestamp(old.stat().st_mtime, UTC) < cutoff:
            old.unlink()
    return destination
