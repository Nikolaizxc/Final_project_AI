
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
        connection.execute("""
            CREATE TABLE IF NOT EXISTS allowed_topics (
                chat_id INTEGER NOT NULL,
                topic_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                chat_title TEXT NOT NULL,
                added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (chat_id, topic_id)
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
    """Добавляет чат в список разрешённых целиком."""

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
        # Доступ ко всему чату включает все темы, поэтому отдельные
        # разрешения на темы больше не нужны.
        connection.execute(
            "DELETE FROM allowed_topics WHERE chat_id = ?",
            (int(chat_id),)
        )


def revoke_chat(chat_id: int):
    """Удаляет чат из списка разрешённых, включая доступ к его темам."""

    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM allowed_chats WHERE chat_id = ?",
            (int(chat_id),)
        )
        connection.execute(
            "DELETE FROM allowed_topics WHERE chat_id = ?",
            (int(chat_id),)
        )

        return cursor.rowcount > 0


def is_chat_allowed(chat_id: int) -> bool:
    """Проверяет доступ ко всему чату целиком."""

    with get_connection() as connection:
        result = connection.execute(
            "SELECT 1 FROM allowed_chats WHERE chat_id = ?",
            (int(chat_id),)
        ).fetchone()

        return result is not None


def get_allowed_chats():
    """Возвращает список разрешённых чатов целиком."""

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT chat_id, title, added_at
            FROM allowed_chats
            ORDER BY title
            """
        ).fetchall()

        return [dict(row) for row in rows]


def allow_topic(
    chat_id: int,
    topic_id: int,
    title: str,
    chat_title: str,
):
    """Разрешает чтение одной темы форума."""

    if not title.strip():
        raise ValueError("Название темы не может быть пустым")
    if not chat_title.strip():
        raise ValueError("Название чата не может быть пустым")

    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO allowed_topics (chat_id, topic_id, title, chat_title)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(chat_id, topic_id)
            DO UPDATE SET
                title = excluded.title,
                chat_title = excluded.chat_title
            """,
            (
                int(chat_id),
                int(topic_id),
                title.strip(),
                chat_title.strip(),
            )
        )


def revoke_topic(chat_id: int, topic_id: int):
    """Удаляет разрешение на одну тему форума."""

    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM allowed_topics WHERE chat_id = ? AND topic_id = ?",
            (int(chat_id), int(topic_id))
        )

        return cursor.rowcount > 0


def is_topic_allowed(chat_id: int, topic_id: int) -> bool:
    """Проверяет доступ к теме с учётом разрешения на весь чат."""

    if is_chat_allowed(chat_id):
        return True

    with get_connection() as connection:
        result = connection.execute(
            """
            SELECT 1 FROM allowed_topics
            WHERE chat_id = ? AND topic_id = ?
            """,
            (int(chat_id), int(topic_id))
        ).fetchone()

        return result is not None


def get_allowed_topics():
    """Возвращает список разрешённых тем форумов."""

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT chat_id, topic_id, title, chat_title, added_at
            FROM allowed_topics
            ORDER BY chat_title, title
            """
        ).fetchall()

        return [dict(row) for row in rows]
