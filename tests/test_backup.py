"""Тесты резервного копирования SQLite (backup.py)."""

import sqlite3

from shelter_bot.backup import backup_sqlite


def test_backup_creates_consistent_copy(tmp_path):
    source = tmp_path / "shelter.db"
    conn = sqlite3.connect(source)
    conn.execute("CREATE TABLE dogs (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO dogs (name) VALUES ('Буран')")
    conn.commit()
    conn.close()

    backup_dir = tmp_path / "backups"
    dest = backup_sqlite(source, backup_dir, keep_days=14)

    assert dest.exists()
    assert dest.parent == backup_dir
    assert dest.name.startswith("shelter-") and dest.name.endswith(".sqlite3")

    conn = sqlite3.connect(dest)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("SELECT name FROM dogs").fetchone()[0] == "Буран"
    conn.close()
