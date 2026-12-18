import os
import re
import hashlib
import threading
from datetime import datetime
import uuid
import asyncio
from embeddings import to_blob, embedd_document
from db import get_active_notes, add_note_index, note_exists, log_error


from db import get_active_notes            # см. раздел 3

NOTES_DIR = "notes"                        # относительный путь, как у БД: запускай из папки проекта
_lock = threading.Lock()
_MARK = re.compile(r"^<!-- note:([0-9a-fA-F-]{36}) -->$", re.MULTILINE)


def note_path(telegram_id: int) -> str:
    return os.path.join(NOTES_DIR, f"{telegram_id}.md")


def note_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _escape(text: str) -> str:
    """Строки, похожие на разметку, помечаем обратным слешем."""
    return "\n".join(
        "\\" + line if line.lstrip().startswith(("#", "<!--", "\\")) else line
        for line in text.splitlines()
    )


def _unescape(text: str) -> str:
    return "\n".join(line[1:] if line.startswith("\\") else line for line in text.splitlines())


def append_note(telegram_id: int, note_id: str, subject: str | None, text: str) -> str:
    """Дописывает заметку в файл пользователя. Возвращает хеш текста."""
    os.makedirs(NOTES_DIR, exist_ok=True)
    title = re.sub(r"\s+", " ", subject or "без предмета").strip()[:80]
    block = (
        f"\n<!-- note:{note_id} -->\n"
        f"## {title} ({datetime.now():%Y-%m-%d %H:%M})\n\n"
        f"{_escape(text.strip())}\n"
    )
    with _lock:
        with open(note_path(telegram_id), "a", encoding="utf-8") as f:
            f.write(block)
    return note_hash(text)


def read_notes(telegram_id: int) -> list[dict]:
    """Читает все заметки из файла: [{'note_id', 'header', 'text'}, ...]."""
    path = note_path(telegram_id)
    if not os.path.exists(path):
        return []
    with _lock:
        with open(path, encoding="utf-8") as f:
            content = f.read()

    parts = _MARK.split(content)             # [до первого, id1, тело1, id2, тело2, ...]
    notes = []
    for i in range(1, len(parts) - 1, 2):
        header, _, text = parts[i + 1].strip("\n").partition("\n")
        notes.append({
            "note_id": parts[i],
            "header": header.removeprefix("## "),
            "text": _unescape(text.strip("\n")),
        })
    return notes


def active_notes_with_text(telegram_id: int) -> list[dict]:
    """Активные заметки (по БД) с текстом из файла. Это вход для RAG и команды /notes."""
    texts = {n["note_id"]: n["text"] for n in read_notes(telegram_id)}
    result = []
    for row in get_active_notes(telegram_id):
        if row["note_id"] in texts:
            row["text"] = texts[row["note_id"]]
            result.append(row)
    return result

async def save_note(uid: int, message_id: int | None, subject: str | None,
                    text: str, valid_until: str | None = None) -> str:
    """Возвращает 'saved', 'duplicate' или 'error'."""
    h = note_hash(text)
    if await asyncio.to_thread(note_exists, uid, h):
        return "duplicate"
    note_id = str(uuid.uuid4())
    try:
        emb = await asyncio.to_thread(embedd_document, text)
        blob = to_blob(emb)
        await asyncio.to_thread(append_note, uid, note_id, subject, text)
        await asyncio.to_thread(add_note_index, uid, note_id, subject, valid_until, text, blob)
    except Exception as e:
        await asyncio.to_thread(log_error, uid, message_id, "notes", type(e).__name__)
        return "error"
    return "saved"