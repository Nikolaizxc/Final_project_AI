import os
import re
import hashlib
import threading
from datetime import datetime
import uuid
import asyncio
import numpy as np
from embeddings import to_blob, embedd_document, from_blob
from db import get_active_notes, add_note_index, note_exists, log_error


from db import get_active_notes            # см. раздел 3

NOTES_DIR = "notes"                        # относительный путь, как у БД: запускай из папки проекта
_lock = threading.Lock()
_MARK = re.compile(r"^<!-- note:([0-9a-fA-F-]{36}) -->$", re.MULTILINE)


def note_path(telegram_id: int) -> str:
    return os.path.join(NOTES_DIR, f"{telegram_id}.md")


def note_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


_WORD_RE = re.compile(r"[a-zа-я0-9]+")
_URL_RE = re.compile(r"https?://\S+")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")
MIN_SIMILAR_JACCARD = 0.6
MIN_SIMILAR_EMBEDDING = 0.9


def normalize_note_text(text: str | None) -> str:
    """Приводит текст к виду для сравнения: регистр, ё, пунктуация, пробелы."""
    value = (text or "").casefold().replace("ё", "е")
    value = re.sub(r"[^\w\s]", " ", value)
    return " ".join(value.split())


def _note_refs(text: str) -> tuple[set[str], set[str]]:
    """Ссылки и почты: если они различаются, заметки точно разные."""
    low = (text or "").casefold()
    return set(_URL_RE.findall(low)), set(_EMAIL_RE.findall(low))


def notes_are_similar(a: str | None, b: str | None) -> bool:
    """Похожи ли заметки по смыслу, несмотря на пунктуацию/мелкую переформулировку."""
    na, nb = normalize_note_text(a), normalize_note_text(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if _note_refs(a or "") != _note_refs(b or ""):
        return False
    ta, tb = set(_WORD_RE.findall(na)), set(_WORD_RE.findall(nb))
    if not ta or not tb:
        return False
    jaccard = len(ta & tb) / len(ta | tb)
    return jaccard >= MIN_SIMILAR_JACCARD


def has_similar_note(telegram_id: int, text: str, embedding=None) -> bool:
    """Ищет среди активных заметок пользователя такую же или почти такую же."""
    active = get_active_notes(telegram_id)
    if not active:
        return False
    texts = {n["note_id"]: n["text"] for n in read_notes(telegram_id)}
    for row in active:
        existing = texts.get(row["note_id"])
        if not existing or not notes_are_similar(text, existing):
            continue
        blob = row.get("embedding")
        if embedding is not None and blob:
            try:
                vec = from_blob(blob)
                if len(vec) == len(embedding):
                    sim = float(np.dot(vec, np.asarray(embedding, dtype=np.float32)))
                    # Слова похожи, но эмбеддинги далеки — это разные заметки.
                    if sim >= MIN_SIMILAR_EMBEDDING:
                        return True
                    continue
            except Exception:
                pass
        return True
    return False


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
        if await asyncio.to_thread(has_similar_note, uid, text, emb):
            return "duplicate"
        blob = to_blob(emb)
        await asyncio.to_thread(append_note, uid, note_id, subject, text)
        await asyncio.to_thread(add_note_index, uid, note_id, subject, valid_until, text, blob)
    except Exception as e:
        await asyncio.to_thread(log_error, uid, message_id, "notes", type(e).__name__)
        return "error"
    return "saved"