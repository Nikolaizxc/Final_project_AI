import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from telegram.ext import ConversationHandler

import note_mode as nm


class FakeStatus:
    def __init__(self, text=""):
        self.text = text
        self.edits = []

    async def edit_text(self, text, **kwargs):
        self.text = text
        self.edits.append(text)
        return self


class FakeMessage:
    def __init__(self, text="", photo=None, document=None, caption=None):
        self.text = text
        self.photo = photo
        self.document = document
        self.caption = caption
        self.replies = []
        self.statuses = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        status = FakeStatus(text)
        self.statuses.append(status)
        return status


class FakeUpdate:
    def __init__(self, uid, message):
        self.effective_user = SimpleNamespace(id=uid)
        self.message = message


class FakeTgFile:
    def __init__(self, data):
        self.data = data

    async def download_as_bytearray(self):
        return bytearray(self.data)


class FakeFile:
    def __init__(self, data=b"image", file_size=5, mime_type="image/jpeg"):
        self.data = data
        self.file_size = file_size
        self.mime_type = mime_type
        self.get_file_calls = 0

    async def get_file(self):
        self.get_file_calls += 1
        return FakeTgFile(self.data)


def make_context(user_data=None, bot_data=None):
    return SimpleNamespace(
        user_data=user_data if user_data is not None else {},
        bot_data=bot_data if bot_data is not None else {},
    )


def note_json(**overrides):
    data = {
        "kind": "text",
        "subject": "Физика",
        "text": "Конспект по физике",
        "valid_until": "2026-12-31",
    }
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


# ============================================================
# extract_note_from_image
# ============================================================


def test_extract_note_from_image_success(monkeypatch):
    calls = []

    def fake_generate(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=note_json(text="  Конспект по физике  "))

    monkeypatch.setattr(
        nm,
        "client",
        SimpleNamespace(models=SimpleNamespace(generate_content=fake_generate)),
    )

    result = nm.extract_note_from_image(
        b"image",
        "image/png",
        "подпись",
        ZoneInfo("Europe/Moscow"),
    )

    assert result == {
        "ok": True,
        "subject": "Физика",
        "text": "Конспект по физике",
        "valid_until": "2026-12-31",
        "model": nm.VISION_MODELS["default"],
    }
    assert calls[0]["model"] == nm.VISION_MODELS["default"]
    assert calls[0]["config"].response_schema is nm.NoteImage


def test_extract_note_from_image_rejects_non_text(monkeypatch):
    monkeypatch.setattr(
        nm,
        "client",
        SimpleNamespace(
            models=SimpleNamespace(
                generate_content=lambda **kwargs: SimpleNamespace(
                    text=note_json(kind="other", text="")
                )
            )
        ),
    )

    result = nm.extract_note_from_image(
        b"image",
        "image/jpeg",
        "",
        ZoneInfo("Europe/Moscow"),
    )

    assert result["ok"] is False
    assert "нет читаемого текста" in result["reason"]


def test_extract_note_from_image_rejects_bad_date(monkeypatch):
    monkeypatch.setattr(
        nm,
        "client",
        SimpleNamespace(
            models=SimpleNamespace(
                generate_content=lambda **kwargs: SimpleNamespace(
                    text=note_json(valid_until="31.12.2026")
                )
            )
        ),
    )

    result = nm.extract_note_from_image(
        b"image",
        "image/jpeg",
        "",
        ZoneInfo("Europe/Moscow"),
    )

    assert result["ok"] is False
    assert "ValueError" in result["reason"]


# ============================================================
# /note handlers
# ============================================================


async def test_note_start_requires_user(monkeypatch):
    monkeypatch.setattr(nm, "get_user", lambda uid: None)
    message = FakeMessage("/note")
    update = FakeUpdate(10, message)

    result = await nm.note_start(update, make_context())

    assert result == ConversationHandler.END
    assert message.replies == ["Сначала подключи календарь: /start"]


async def test_note_start_asks_for_note(monkeypatch):
    monkeypatch.setattr(nm, "get_user", lambda uid: {"timezone": "Europe/Moscow"})
    message = FakeMessage("/note")
    update = FakeUpdate(10, message)

    result = await nm.note_start(update, make_context())

    assert result == nm.WAIT
    assert "Отправь фото" in message.replies[0]


async def test_note_start_saves_inline_text(monkeypatch):
    monkeypatch.setattr(nm, "get_user", lambda uid: {"timezone": "Europe/Moscow"})
    save = AsyncMock(return_value="saved")
    monkeypatch.setattr(nm, "save_note", save)
    message = FakeMessage("/note  моя заметка  ")
    update = FakeUpdate(10, message)

    result = await nm.note_start(update, make_context())

    assert result == ConversationHandler.END
    save.assert_awaited_once_with(10, None, None, "моя заметка")
    assert message.replies[-1] == nm.REPLIES["saved"]


async def test_note_text_rejects_too_short(monkeypatch):
    save = AsyncMock(return_value="saved")
    monkeypatch.setattr(nm, "save_note", save)
    message = FakeMessage("ab")
    update = FakeUpdate(10, message)

    result = await nm.note_text(update, make_context())

    assert result == nm.WAIT
    save.assert_not_awaited()


async def test_note_text_saves_and_truncates(monkeypatch):
    save = AsyncMock(return_value="duplicate")
    monkeypatch.setattr(nm, "save_note", save)
    message = FakeMessage("x" * (nm.MAX_TEXT + 100))
    update = FakeUpdate(10, message)

    result = await nm.note_text(update, make_context())

    assert result == ConversationHandler.END
    save.assert_awaited_once_with(10, None, None, "x" * nm.MAX_TEXT)
    assert message.replies[-1] == nm.REPLIES["duplicate"]


async def test_note_photo_rejects_too_large_by_reported_size(monkeypatch):
    document = FakeFile(file_size=nm.MAX_BYTES + 1)
    message = FakeMessage(document=document)
    update = FakeUpdate(10, message)

    result = await nm.note_photo(update, make_context())

    assert result == nm.WAIT
    assert "слишком большой" in message.replies[0]
    assert len(message.statuses) == 1
    assert message.statuses[0].text == message.replies[0]


async def test_note_photo_success(monkeypatch):
    monkeypatch.setattr(nm, "get_user", lambda uid: {"timezone": "Europe/Moscow"})
    extract = lambda *args, **kwargs: {
        "ok": True,
        "subject": "Физика",
        "text": "Текст заметки",
        "valid_until": "2026-12-31",
    }
    monkeypatch.setattr(nm, "extract_note_from_image", extract)
    save = AsyncMock(return_value="saved")
    monkeypatch.setattr(nm, "save_note", save)

    photo = FakeFile(data=b"image-bytes")
    message = FakeMessage(photo=[photo], caption="подпись")
    update = FakeUpdate(10, message)
    context = make_context(bot_data={"ai_sem": asyncio.Semaphore(1)})

    result = await nm.note_photo(update, context)

    assert result == ConversationHandler.END
    assert photo.get_file_calls == 1
    save.assert_awaited_once_with(10, None, "Физика", "Текст заметки", "2026-12-31")
    status = message.statuses[-1]
    assert "Сохранил: Физика (до 2026-12-31)" in status.text
    assert "Текст заметки" in status.text


async def test_note_photo_extract_failure_logs_and_replies(monkeypatch):
    monkeypatch.setattr(nm, "get_user", lambda uid: {"timezone": "Europe/Moscow"})
    monkeypatch.setattr(
        nm,
        "extract_note_from_image",
        lambda *args, **kwargs: {"ok": False, "reason": "плохая картинка"},
    )
    logged = []
    monkeypatch.setattr(nm, "log_error", lambda *args: logged.append(args))
    save = AsyncMock()
    monkeypatch.setattr(nm, "save_note", save)

    message = FakeMessage(photo=[FakeFile()])
    update = FakeUpdate(10, message)
    context = make_context(bot_data={"ai_sem": asyncio.Semaphore(1)})

    result = await nm.note_photo(update, context)

    assert result == ConversationHandler.END
    save.assert_not_awaited()
    assert logged == [(10, None, "ai", "плохая картинка")]
    assert "Не получилось" in message.statuses[-1].text


async def test_note_other_and_cancel():
    message = FakeMessage("sticker")
    update = FakeUpdate(10, message)

    assert await nm.note_other(update, make_context()) == nm.WAIT
    assert "Жду фото или текст заметки" in message.replies[-1]

    assert await nm.note_cancel(update, make_context()) == ConversationHandler.END
    assert message.replies[-1] == "Отменено."


def test_build_note_handler_has_timeout():
    handler = nm.build_note_handler()

    assert isinstance(handler, ConversationHandler)
    assert handler.conversation_timeout == 300
