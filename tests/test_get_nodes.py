from types import SimpleNamespace

import get_nodes


class FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)


class FakeUpdate:
    def __init__(self, uid):
        self.effective_user = SimpleNamespace(id=uid)
        self.message = FakeMessage()


async def test_notes_command_requires_user(monkeypatch):
    monkeypatch.setattr(get_nodes, "get_user", lambda uid: None)
    update = FakeUpdate(10)

    await get_nodes.notes_cmd(update, SimpleNamespace())

    assert update.message.replies == ["Сначала подключи календарь: /start"]


async def test_notes_command_reports_empty(monkeypatch):
    monkeypatch.setattr(get_nodes, "get_user", lambda uid: {"telegram_id": uid})
    monkeypatch.setattr(get_nodes, "active_notes_with_text", lambda uid: [])
    update = FakeUpdate(10)

    await get_nodes.notes_cmd(update, SimpleNamespace())

    assert update.message.replies == ["Заметок пока нет."]


async def test_notes_command_formats_and_splits_long_output(monkeypatch):
    monkeypatch.setattr(get_nodes, "get_user", lambda uid: {"telegram_id": uid})
    items = [
        {
            "subject": "Физика",
            "valid_until": "2026-12-31",
            "text": "Текст заметки " * 600,
        },
        {
            "subject": None,
            "valid_until": None,
            "text": "Вторая заметка",
        },
    ]
    monkeypatch.setattr(get_nodes, "active_notes_with_text", lambda uid: items)
    update = FakeUpdate(10)

    await get_nodes.notes_cmd(update, SimpleNamespace())

    assert len(update.message.replies) >= 2
    assert all(len(chunk) <= 4000 for chunk in update.message.replies)
    full = "".join(update.message.replies)
    assert "📝 Физика (до 2026-12-31)" in full
    assert "📝 без предмета" in full
    assert "Вторая заметка" in full
