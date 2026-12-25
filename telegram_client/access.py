
import sqlite3
from contextlib import contextmanager

from pathlib import Path


BASE_DIR = Path(__file__).resolve().parents[1]
DB_PATH = BASE_DIR / "data" / "telegram_access.db"


@contextmanager
def get_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row

    try:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS allowed_chats (
                chat_id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)

        yield connection
        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()


def allow_chat(chat_id: int, title: str):
    """Добавляет чат в список разрешённых."""

    if not title.strip():
        raise ValueError("Название чата не может быть пустым")

    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO allowed_chats (chat_id, title)
            VALUES (?, ?)
            ON CONFLICT(chat_id)
            DO UPDATE SET title = excluded.title
            """,
            (int(chat_id), title.strip())
        )


def revoke_chat(chat_id: int):
    """Удаляет чат из списка разрешённых."""

    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM allowed_chats WHERE chat_id = ?",
            (int(chat_id),)
        )

        return cursor.rowcount > 0


def is_chat_allowed(chat_id: int) -> bool:
    """Проверяет разрешение на доступ к чату."""

    with get_connection() as connection:
        result = connection.execute(
            "SELECT 1 FROM allowed_chats WHERE chat_id = ?",
            (int(chat_id),)
        ).fetchone()

        return result is not None


def get_allowed_chats():
    """Возвращает список разрешённых чатов."""

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT chat_id, title, added_at
            FROM allowed_chats
            ORDER BY title
            """
        ).fetchall()

        return [dict(row) for row in rows]
