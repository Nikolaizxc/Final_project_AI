import sqlite3
from contextlib import closing
import hashlib
#создано ии
DB_PATH = "planner.db"


def get_connection() -> sqlite3.Connection:
    """Новое подключение. Вызывай в каждой функции БД и закрывай после работы."""
    conn = sqlite3.connect(DB_PATH, timeout=10)   # ждать до 10 с, если файл занят
    conn.row_factory = sqlite3.Row                # строки читаются как словарь
    conn.execute("PRAGMA foreign_keys = ON")      # без этого внешние ключи не проверяются
    return conn


SCHEMA = """
-- Пользователи бота
CREATE TABLE IF NOT EXISTS users (
    telegram_id      INTEGER PRIMARY KEY,
    yandex_login     TEXT NOT NULL,
    yandex_password  TEXT NOT NULL,                 -- ЗАШИФРОВАНО (Fernet), не открытый текст
    calendar_name    TEXT NOT NULL DEFAULT 'Учёба',
    timezone         TEXT NOT NULL DEFAULT 'Europe/Moscow',
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now')),
    event_minutes    INTEGER NOT NULL DEFAULT 90,
    telegram_history_limit INTEGER NOT NULL DEFAULT 30,
    account_rep      INTEGER NOT NULL DEFAULT 10000,
    "junk_window"	INTEGER NOT NULL DEFAULT 0,
	"window_n"	INTEGER NOT NULL DEFAULT 0
);

-- Каждое входящее сообщение
CREATE TABLE IF NOT EXISTS messages (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id    INTEGER NOT NULL REFERENCES users(telegram_id),
    tg_message_id  INTEGER NOT NULL,                -- id сообщения в Telegram
    text           TEXT NOT NULL,
    received_at    TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'new'
                   CHECK (status IN ('new', 'done', 'clarify', 'junk', 'error', 'rejected')),
    UNIQUE (telegram_id, tg_message_id)             -- защита от повторной обработки
);

-- Ответы модели: по строке на каждое дело в сообщении
CREATE TABLE IF NOT EXISTS ai_results (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id     INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    model          TEXT NOT NULL,                   -- какая модель ответила
    attempt        INTEGER NOT NULL DEFAULT 1,
    type           TEXT NOT NULL
                   CHECK (type IN ('deadline', 'event', 'reschedule', 'question','question-date',  'info', 'junk', 'cancel')),
    subject        TEXT,
    date           TEXT,                            -- YYYY-MM-DD (для переноса: новая дата)
    old_date       TEXT,                            -- только для reschedule
    time           TEXT,                            -- HH:MM или NULL
    summary        TEXT,
    confidence     REAL CHECK (confidence BETWEEN 0 AND 1),
    quality_score  REAL,                            -- оценка метрикой на триграммах
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- События, реально созданные в календаре
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    result_id     INTEGER REFERENCES ai_results(id) ON DELETE SET NULL,
    telegram_id   INTEGER NOT NULL REFERENCES users(telegram_id),
    subject       TEXT NOT NULL DEFAULT '',         -- '' если предмет не указан
    date          TEXT NOT NULL,
    time          TEXT NOT NULL DEFAULT '',         -- '' = событие на весь день
    summary       TEXT,
    calendar_uid  TEXT,                             -- UID события в календаре
    calendar_url  TEXT,
    status        TEXT NOT NULL DEFAULT 'active'
                  CHECK (status IN ('active', 'lost', 'deleted')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (telegram_id, subject, date, time)       -- защита от дубликатов
);

-- История переносов
CREATE TABLE IF NOT EXISTS event_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    old_date    TEXT NOT NULL,
    old_time    TEXT NOT NULL DEFAULT '',
    new_date    TEXT NOT NULL,
    new_time    TEXT NOT NULL DEFAULT '',
    changed_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Ошибки по этапам (вместо errors.log)
CREATE TABLE IF NOT EXISTS errors (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id   INTEGER REFERENCES messages(id) ON DELETE SET NULL,
    telegram_id  INTEGER,                           -- без внешнего ключа: могут быть и незнакомые
    stage        TEXT NOT NULL
                 CHECK (stage IN ('input', 'ai', 'quality', 'calendar', 'notes', 'db')),
    reason       TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Индекс заметок для RAG (сами тексты лежат в notes.md)
CREATE TABLE IF NOT EXISTS notes_index (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    note_id      TEXT NOT NULL UNIQUE,              -- идентификатор блока в notes.md
    telegram_id  INTEGER NOT NULL REFERENCES users(telegram_id),
    subject      TEXT,
    valid_until  TEXT,                              -- NULL = бессрочно
    status       TEXT NOT NULL DEFAULT 'active'
                 CHECK (status IN ('active', 'archived')),
    text_hash    TEXT NOT NULL,                     -- чтобы заметить изменение текста
    embedding    BLOB,                              -- вектор (numpy tobytes)
    indexed      INTEGER NOT NULL DEFAULT 0,        -- 0 = эмбеддинг ещё не посчитан
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Индексы для быстрых запросов
CREATE INDEX IF NOT EXISTS idx_messages_user   ON messages(telegram_id);
CREATE INDEX IF NOT EXISTS idx_results_message ON ai_results(message_id);
CREATE INDEX IF NOT EXISTS idx_events_search   ON events(telegram_id, status, date);
CREATE INDEX IF NOT EXISTS idx_errors_created  ON errors(created_at);
CREATE INDEX IF NOT EXISTS idx_notes_user      ON notes_index(telegram_id, status);
"""


def init_db() -> None:
    with closing(get_connection()) as conn:
        conn.execute("PRAGMA journal_mode = WAL")   # удобнее при нескольких потоках
        conn.executescript(SCHEMA)

        # Миграция для старых БД: добавляем колонку, если её ещё нет.
        user_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(users)")
        }
        if "telegram_history_limit" not in user_columns:
            conn.execute(
                "ALTER TABLE users ADD COLUMN telegram_history_limit "
                "INTEGER NOT NULL DEFAULT 30"
            )

        conn.commit()


def get_user(user_id):
    with closing(get_connection()) as conn:
        row = conn.execute("SELECT * FROM users WHERE telegram_id=?", (user_id,)).fetchone() 
        if row:
            return dict(row)
        return None


def save_user(telegram_id: int, login: str, encrypted_password: str,
              calendar_name: str) -> None:
    with closing(get_connection()) as conn:
        with conn:      # сохранит изменения, а при ошибке откатит
            conn.execute(
                """
                INSERT INTO users (telegram_id, yandex_login, yandex_password, calendar_name)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(telegram_id) DO UPDATE SET
                    yandex_login    = excluded.yandex_login,
                    yandex_password = excluded.yandex_password,
                    calendar_name   = excluded.calendar_name,
                    updated_at      = datetime('now')
                """,
                (telegram_id, login, encrypted_password, calendar_name),
            )

def save_message(telegram_id: int, tg_message_id: int, text: str,
                 received_at: str) -> int | None:
    
    with closing(get_connection()) as conn:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO messages (telegram_id, tg_message_id, text, received_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(telegram_id, tg_message_id) DO NOTHING
                """,
                (telegram_id, tg_message_id, text, received_at),
            )
            if cur.rowcount == 0:      # сработал UNIQUE: это сообщение уже обрабатывали
                return None
            return cur.lastrowid


def save_result(message_id: int, item: dict) -> int:
    """Сохраняет один разобранный элемент (дело) и возвращает его id."""
    with closing(get_connection()) as conn:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO ai_results
                    (message_id, model, attempt, type, subject, date, old_date,
                     time, summary, confidence, quality_score)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (message_id, item.get("model", "unknown"), item.get("attempt", 1),
                 item["type"], item.get("subject"), item.get("date"), item.get("old_date"),
                 item.get("time"), item.get("summary"), item.get("confidence"),
                 item.get("quality_score")),
            )
            return cur.lastrowid


def _normalize_subject(subject: str | None) -> str:
    """Нормализует предмет для проверки дубликатов: регистр и пробелы."""
    return " ".join((subject or "").split()).casefold()


def reserve_event(telegram_id: int, item: dict, result_id: int | None) -> int | None:
    """Резервирует место под событие. None, если такое уже есть (защита от дубликатов)."""
    subject = _normalize_subject(item.get("subject"))
    date = item["date"]
    time_value = item.get("time") or ""
    with closing(get_connection()) as conn:
        with conn:
            # SQLite UNIQUE сравнивает предмет с учётом регистра, поэтому
            # проверяем совпадение в Python: «Английский язык» и
            # «английский язык» — одно и то же событие.
            rows = conn.execute(
                "SELECT subject FROM events "
                "WHERE telegram_id = ? AND date = ? AND time = ?",
                (telegram_id, date, time_value),
            ).fetchall()
            if any(_normalize_subject(row["subject"]) == subject for row in rows):
                return None
            cur = conn.execute(
                """
                INSERT INTO events (result_id, telegram_id, subject, date, time, summary)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(telegram_id, subject, date, time) DO NOTHING
                """,
                (result_id, telegram_id, subject, date,
                 time_value, item.get("summary")),
            )
            if cur.rowcount == 0:
                return None
            return cur.lastrowid


def finish_event(event_id: int, url: str | None, uid: str | None = None) -> None:
    """Событие создано в календаре: сохраняем ссылку."""
    with closing(get_connection()) as conn:
        with conn:
            conn.execute(
                "UPDATE events SET calendar_url = ?, calendar_uid = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (url, uid, event_id),
            )


def drop_event(event_id: int) -> None:
    """Календарь отказал: убираем резерв. Удаляет только незавершённые записи."""
    with closing(get_connection()) as conn:
        with conn:
            conn.execute(
                "DELETE FROM events WHERE id = ? AND calendar_uid IS NULL", (event_id,))


def add_note_index(telegram_id: int, note_id: str, subject: str | None,
                   valid_until: str | None, text: str, embedding) -> None:
    text_hash = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
    with closing(get_connection()) as conn:
        with conn:
            conn.execute(
                "INSERT INTO notes_index (note_id, telegram_id, subject, valid_until, text_hash, embedding) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (note_id, telegram_id, subject, valid_until, text_hash, embedding),
            )
    

def note_exists(telegram_id: int, text_hash: str) -> bool:
    with closing(get_connection()) as conn:
        row = conn.execute(
            "SELECT 1 FROM notes_index WHERE telegram_id = ? AND text_hash = ? "
            "AND status = 'active' LIMIT 1",
            (telegram_id, text_hash),
        ).fetchone()
    return row is not None
def get_active_notes(telegram_id: int) -> list[dict]:
    """Заметки, у которых не вышел срок и нет статуса archived."""
    with closing(get_connection()) as conn:
        rows = conn.execute(
            """
            SELECT * FROM notes_index
            WHERE telegram_id = ? AND status = 'active'
              AND (valid_until IS NULL OR valid_until >= date('now', 'localtime'))
            ORDER BY created_at
            """,
            (telegram_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def archive_expired_notes() -> int:
    """Переводит просроченные заметки в archived. Ничего не удаляет."""
    with closing(get_connection()) as conn:
        with conn:
            cur = conn.execute(
                "UPDATE notes_index SET status = 'archived' "
                "WHERE status = 'active' AND valid_until IS NOT NULL "
                "AND valid_until < date('now', 'localtime')"
            )
            return cur.rowcount

def cleanup_stale_reservations(minutes: int = 10) -> int:
    """Если бот упал между резервом и созданием события, запись зависает
    и блокирует повторную попытку. Вызывай при старте бота."""
    with closing(get_connection()) as conn:
        with conn:
            cur = conn.execute(
                "DELETE FROM events WHERE calendar_uid IS NULL "
                "AND created_at < datetime('now', ?)",
                (f"-{minutes} minutes",),
            )
            return cur.rowcount


def log_error(telegram_id: int | None, message_id: int | None,
              stage: str, reason: str) -> None:
    """Пишет ошибку в таблицу. Сам никогда не падает, чтобы не скрыть исходную ошибку."""
    try:
        with closing(get_connection()) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO errors (message_id, telegram_id, stage, reason) "
                    "VALUES (?, ?, ?, ?)",
                    (message_id, telegram_id, stage, reason[:500]),
                )
    except Exception as e:
        import sys
        print(f"log_error не сработал: {type(e).__name__}", file=sys.stderr)

def find_event_candidates(telegram_id: int, old_date: str, window_days: int = 1) -> list[dict]:
    #print(telegram_id)
    """Активные события пользователя около старой даты. Предмет сравнивай в Python своей метрикой."""
    with closing(get_connection()) as conn:
        #conn.set_trace_callback(print)
        rows = conn.execute(
            """
            SELECT * FROM events
            WHERE telegram_id = ? AND status = 'active'
              AND date BETWEEN date(?, ?) AND date(?, ?)
            """,
            (telegram_id, old_date, f"-{window_days} days", old_date, f"+{window_days} days"),
        ).fetchall()
    #print(rows)
    return [dict(r) for r in rows]


def find_events_on_period(telegram_id: int, first_date: str, second_date: str) -> list[dict]:
    #print(telegram_id)
    """Активные события пользователя на даты"""
    with closing(get_connection()) as conn:

        rows = conn.execute(
            """
            SELECT * FROM events
            WHERE telegram_id = ? AND status = 'active'
              AND date BETWEEN date(?) AND date(?)
            """,
            (telegram_id, first_date, second_date),
        ).fetchall()
    return [dict(r) for r in rows]
def set_reputation(telegram_id: int, n_rep: int):
    """изменить репутацию"""
    with closing(get_connection()) as conn:

        conn.execute(
            
            "UPDATE users SET account_rep = MAX(0, MIN(10000, account_rep + ?)) WHERE telegram_id = ?",
            (n_rep,telegram_id,),
        )
        conn.commit()
    return "YES"


def check_junk(telegram_id: int, is_junk: bool, reset_on_trigger: bool = True) -> bool:
    """Записывает результат сообщения в окно из последних 5.
    Возвращает True только если все 5 последних сообщений были junk."""
    with closing(get_connection()) as conn:
        with conn:                                    # обновление и чтение в одной транзакции
            cur = conn.execute(
                "UPDATE users "
                "SET junk_window = ((junk_window << 1) | ?) & 31, "
                "    window_n = MIN(window_n + 1, 5) "
                "WHERE telegram_id = ?",
                (1 if is_junk else 0, telegram_id),
            )
            if cur.rowcount == 0:                     # такого пользователя нет
                return False
            row = conn.execute(
                "SELECT junk_window, window_n FROM users WHERE telegram_id = ?",
                (telegram_id,),
            ).fetchone()

            triggered = row["window_n"] == 5 and row["junk_window"] == 31
            if triggered and reset_on_trigger:        # сбрасываем окно, чтобы штраф был один раз
                conn.execute(
                    "UPDATE users SET junk_window = 0, window_n = 0 WHERE telegram_id = ?",
                    (telegram_id,),
                )
    return triggered


def delete_event_row(event_id: int, telegram_id: int) -> bool:
    """Удаляет событие из БД. Вызывай ПОСЛЕ того, как календарь подтвердил удаление.
    telegram_id нужен, чтобы нельзя было удалить чужое событие."""
    with closing(get_connection()) as conn:
        with conn:
            cur = conn.execute(
                "DELETE FROM events WHERE id = ? AND telegram_id = ?",
                (event_id, telegram_id),
            )
            return cur.rowcount > 0


def get_active_events(telegram_id: int | None = None) -> list[dict]:
    """Активные события для сверки с календарём (всех пользователей или одного)."""
    with closing(get_connection()) as conn:
        if telegram_id is None:
            rows = conn.execute(
                "SELECT * FROM events WHERE status = 'active' ORDER BY telegram_id, id"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM events WHERE telegram_id = ? AND status = 'active' ORDER BY id",
                (telegram_id,),
            ).fetchall()
    return [dict(r) for r in rows]


def delete_events_by_ids(telegram_id: int, event_ids: list[int]) -> int:
    """Удаляет несколько активных событий пользователя. Возвращает число удалённых строк."""
    if not event_ids:
        return 0
    placeholders = ",".join("?" for _ in event_ids)
    with closing(get_connection()) as conn:
        with conn:
            cur = conn.execute(
                f"DELETE FROM events WHERE telegram_id = ? AND status = 'active' "
                f"AND id IN ({placeholders})",
                (telegram_id, *event_ids),
            )
            return cur.rowcount


        
def apply_reschedule(event_id: int, new_date: str, new_time: str | None) -> bool:
    """Переносит событие в БД и пишет историю. new_time=None значит «время не менять».
    Вызывай ПОСЛЕ того, как календарь подтвердил изменение."""
    with closing(get_connection()) as conn:
        try:
            with conn:
                row = conn.execute(
                    "SELECT date, time FROM events WHERE id = ? AND status = 'active'",
                    (event_id,),
                ).fetchone()
                if row is None:
                    return False
                final_time = row["time"] if new_time is None else new_time
                conn.execute(
                    "INSERT INTO event_history (event_id, old_date, old_time, new_date, new_time) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (event_id, row["date"], row["time"], new_date, final_time),
                )
                conn.execute(
                    "UPDATE events SET date = ?, time = ?, updated_at = datetime('now') "
                    "WHERE id = ?",
                    (new_date, final_time, event_id),
                )
            return True
        except sqlite3.IntegrityError:      # такое событие уже есть на новую дату
            return False


def mark_event_lost(event_id: int) -> None:
    """В календаре события уже нет (удалили вручную)."""
    with closing(get_connection()) as conn:
        with conn:
            conn.execute(
                "UPDATE events SET status = 'lost', updated_at = datetime('now') WHERE id = ?",
                (event_id,),
            )


def update_user_settings(
    telegram_id: int,
    timezone: str,
    event_minutes: int,
    telegram_history_limit: int,
) -> bool:
    with closing(get_connection()) as conn:
        with conn:
            cur = conn.execute(
                "UPDATE users SET timezone = ?, event_minutes = ?, "
                "telegram_history_limit = ?, "
                "updated_at = datetime('now') WHERE telegram_id = ?",
                (timezone, event_minutes, telegram_history_limit, telegram_id),
            )
            return cur.rowcount > 0

def set_message_status(message_id: int, status: str) -> None:
    with closing(get_connection()) as conn:
        with conn:
            conn.execute("UPDATE messages SET status = ? WHERE id = ?", (status, message_id))
if __name__ == "__main__":
    init_db()
    with closing(get_connection()) as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
    print("Таблицы:", [r["name"] for r in rows])
    #print(get_user(5438107051), type(get_user(5438107051)))
    # save_user(1, "test", "gAAAA_fake", "Учёба")
    # save_user(1, "test2", "gAAAA_fake2", "Учёба")
    # print(get_user(1))
    # print(save_message(1, 100, "тест", "2026-12-12T10:00:00"))   # например, 1
    # print(save_message(1, 100, "тест", "2026-12-12T10:00:00"))   # None, дубликат
    # print(save_message(1, 101, "тест2", "2026-12-12T10:01:00"))
    # mid = save_message(1, 200, "тест", "2026-12-12T10:00:00")
    # rid = save_result(mid, {"type": "event", "subject": "физика", "date": "2026-12-15","time": "15:00", "summary": "тест", "confidence": 0.9})
    # print(reserve_event(1, {"subject": "физика", "date": "2026-12-15","time": "15:00", "summary": "тест"}, rid))    # число
    # print(reserve_event(1, {"subject": "физика", "date": "2026-12-15","time": "15:00", "summary": "тест"}, rid)) 

