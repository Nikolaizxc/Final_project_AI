import sqlite3

import db


def test_init_db_adds_history_limit_column_to_old_users_table(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "old.db"
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE users (
                telegram_id      INTEGER PRIMARY KEY,
                yandex_login     TEXT NOT NULL,
                yandex_password  TEXT NOT NULL,
                calendar_name    TEXT NOT NULL DEFAULT 'Учёба',
                timezone         TEXT NOT NULL DEFAULT 'Europe/Moscow',
                created_at       TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at       TEXT NOT NULL DEFAULT (datetime('now')),
                event_minutes    INTEGER NOT NULL DEFAULT 90,
                account_rep      INTEGER NOT NULL DEFAULT 10000,
                "junk_window"    INTEGER NOT NULL DEFAULT 0,
                "window_n"       INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.commit()
    finally:
        conn.close()

    db.init_db()
    db.save_user(10, "login", "encrypted", "Учёба")

    user = db.get_user(10)

    assert user["telegram_history_limit"] == 30


def test_update_user_settings_saves_history_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    db.init_db()
    db.save_user(10, "login", "encrypted", "Учёба")

    assert db.get_user(10)["telegram_history_limit"] == 30
    assert db.update_user_settings(
        10,
        "Asia/Krasnoyarsk",
        60,
        45,
    ) is True

    user = db.get_user(10)

    assert user["timezone"] == "Asia/Krasnoyarsk"
    assert user["event_minutes"] == 60
    assert user["telegram_history_limit"] == 45
    assert db.update_user_settings(
        999,
        "Europe/Moscow",
        90,
        30,
    ) is False
