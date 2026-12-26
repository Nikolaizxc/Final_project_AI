import asyncio
from types import SimpleNamespace

import pytest

import telegram_access_ui as ui


class FakeStatus:
    def __init__(self, text=""):
        self.text = text
        self.edits = []

    async def edit_text(self, text, **kwargs):
        self.text = text
        self.edits.append((text, kwargs))
        return self


class FakeMessage:
    def __init__(self, text=""):
        self.text = text
        self.replies = []
        self.statuses = []
        self.deleted = False

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        status = FakeStatus(text)
        self.statuses.append(status)
        return status

    async def delete(self):
        self.deleted = True


class FakeCallbackQuery:
    def __init__(self, data, message):
        self.data = data
        self.message = message
        self.answers = []
        self.edits = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text, **kwargs):
        self.edits.append((text, kwargs))
        self.message.text = text


class FakeUpdate:
    def __init__(self, uid, message=None, callback_query=None):
        self.effective_user = SimpleNamespace(id=uid)
        self.message = message
        self.effective_message = message
        self.callback_query = callback_query


class FakeInner:
    def __init__(self, entity):
        self.entity = entity
        self.requested = []

    async def get_entity(self, username):
        self.requested.append(username)
        return self.entity


class FakeTelegramClient:
    def __init__(self, entity=None, dialogs=None):
        self.client = FakeInner(entity or SimpleNamespace(id=4242))
        self.dialogs = dialogs or []
        self.connect_calls = 0
        self.disconnect_calls = 0
        self.dialog_limits = []

    async def connect(self):
        self.connect_calls += 1

    async def disconnect(self):
        self.disconnect_calls += 1

    async def list_dialogs(self, limit=100):
        self.dialog_limits.append(limit)
        return self.dialogs


def make_context(args=None, user_data=None):
    return SimpleNamespace(args=args or [], user_data=user_data if user_data is not None else {})


# ============================================================
# access.py
# ============================================================


def test_access_allow_and_get(access_db):
    access_db.allow_chat(20, "  Второй чат  ")
    access_db.allow_chat(10, "Первый чат")

    chats = access_db.get_allowed_chats()

    assert [(c["chat_id"], c["title"]) for c in chats] == [
        (20, "Второй чат"),
        (10, "Первый чат"),
    ]
    assert access_db.is_chat_allowed(10) is True
    assert access_db.is_chat_allowed(999) is False


def test_access_allow_upserts_title(access_db):
    access_db.allow_chat(10, "Старое название")
    access_db.allow_chat(10, "Новое название")

    chats = access_db.get_allowed_chats()

    assert len(chats) == 1
    assert chats[0]["title"] == "Новое название"


def test_access_allow_rejects_empty_title(access_db):
    with pytest.raises(ValueError):
        access_db.allow_chat(10, "   ")


def test_access_revoke(access_db):
    access_db.allow_chat(10, "Чат")

    assert access_db.revoke_chat(10) is True
    assert access_db.revoke_chat(10) is False
    assert access_db.is_chat_allowed(10) is False


# ============================================================
# telegram_access_ui.py
# ============================================================


def test_is_owner(monkeypatch):
    monkeypatch.setattr(ui, "OWNER_ID", 100)

    assert ui.is_owner(FakeUpdate(100)) is True
    assert ui.is_owner(FakeUpdate(200)) is False

    monkeypatch.setattr(ui, "OWNER_ID", 0)
    assert ui.is_owner(FakeUpdate(0)) is False


async def test_add_chat_by_link_requires_owner(monkeypatch):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    message = FakeMessage()
    update = FakeUpdate(200, message=message)

    await ui.add_chat_by_link(update, make_context(["_valid_user"]))

    assert message.replies == ["У вас нет доступа к этой команде."]


async def test_add_chat_by_link_requires_username(monkeypatch):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    message = FakeMessage()
    update = FakeUpdate(100, message=message)

    await ui.add_chat_by_link(update, make_context([]))

    assert "Укажите username" in message.replies[0]


@pytest.mark.parametrize("raw", [
    "abc",
    "@abc",
    "user-name",
    "https://t.me/abc",
    "https://t.me/+privateinvite",
    "a" * 33,
])
async def test_add_chat_by_link_rejects_invalid_username(monkeypatch, raw):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    monkeypatch.setattr(ui, "TelegramUserClient", lambda: pytest.fail("клиент не должен создаваться"))

    message = FakeMessage()
    update = FakeUpdate(100, message=message)

    await ui.add_chat_by_link(update, make_context([raw]))

    assert "Некорректный username" in message.replies[0]


async def test_add_chat_by_link_accepts_link_with_query(monkeypatch, access_db):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    fake = FakeTelegramClient(entity=SimpleNamespace(id=555))
    monkeypatch.setattr(ui, "TelegramUserClient", lambda: fake)
    monkeypatch.setattr(ui, "get_display_name", lambda entity: "Учебный чат")

    message = FakeMessage()
    update = FakeUpdate(100, message=message)

    await ui.add_chat_by_link(
        update,
        make_context(["https://t.me/valid_user?start=1"]),
    )

    assert fake.client.requested == ["valid_user"]
    assert fake.connect_calls == 1
    assert fake.disconnect_calls == 1
    assert access_db.is_chat_allowed(555) is True
    assert "Чат добавлен" in message.replies[-1]


async def test_add_chat_by_link_uses_shared_session_lock(monkeypatch, access_db):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    fake = FakeTelegramClient(entity=SimpleNamespace(id=556))
    monkeypatch.setattr(ui, "TelegramUserClient", lambda: fake)
    monkeypatch.setattr(ui, "get_display_name", lambda entity: "Чат")

    message = FakeMessage()
    update = FakeUpdate(100, message=message)
    lock = ui.TELEGRAM_SESSION_LOCK

    await lock.acquire()
    task = asyncio.create_task(
        ui.add_chat_by_link(update, make_context(["_valid_user"]))
    )
    await asyncio.sleep(0.05)

    assert fake.connect_calls == 0, "операция должна ждать общий Telegram-lock"

    lock.release()
    await asyncio.wait_for(task, timeout=2)

    assert fake.connect_calls == 1
    assert fake.disconnect_calls == 1


async def test_add_chat_by_link_handles_entity_error(monkeypatch, access_db):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    fake = FakeTelegramClient()
    monkeypatch.setattr(ui, "TelegramUserClient", lambda: fake)

    async def boom(username):
        raise ValueError("Username не найден")

    fake.client.get_entity = boom

    message = FakeMessage()
    update = FakeUpdate(100, message=message)

    await ui.add_chat_by_link(update, make_context(["_valid_user"]))

    assert "Ошибка" in message.replies[-1]
    assert fake.disconnect_calls == 1
    assert access_db.get_allowed_chats() == []


async def test_show_dialogs_requires_owner(monkeypatch):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    message = FakeMessage()
    update = FakeUpdate(200, message=message)

    await ui.show_dialogs(update, make_context())

    assert "нет доступа" in message.replies[0]


async def test_show_dialogs_success(monkeypatch, access_db):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    dialogs = [
        {
            "chat_id": 1,
            "title": "Друзья",
            "type": "user",
            "is_group": False,
            "is_channel": False,
        },
    ]
    fake = FakeTelegramClient(dialogs=dialogs)
    monkeypatch.setattr(ui, "TelegramUserClient", lambda: fake)

    message = FakeMessage()
    update = FakeUpdate(100, message=message)
    context = make_context()

    await ui.show_dialogs(update, context)

    assert context.user_data[ui.DIALOGS_KEY] == dialogs
    assert fake.dialog_limits == [100]
    assert "Страница: 1/1" in message.statuses[-1].text
    assert fake.disconnect_calls == 1


async def test_show_dialogs_puts_allowed_chats_first(monkeypatch, access_db):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    access_db.allow_chat(4, "Разрешённый 4")
    access_db.allow_chat(2, "Разрешённый 2")
    dialogs = [
        {
            "chat_id": i,
            "title": f"Чат {i}",
            "type": "user",
            "is_group": False,
            "is_channel": False,
        }
        for i in range(1, 7)
    ]
    fake = FakeTelegramClient(dialogs=dialogs)
    monkeypatch.setattr(ui, "TelegramUserClient", lambda: fake)

    message = FakeMessage()
    update = FakeUpdate(100, message=message)
    context = make_context()

    await ui.show_dialogs(update, context)

    stored = context.user_data[ui.DIALOGS_KEY]
    assert [chat["chat_id"] for chat in stored] == [2, 4, 1, 3, 5, 6]

    markup = message.statuses[-1].edits[-1][1]["reply_markup"]
    labels = [
        button.text
        for row in markup.inline_keyboard
        for button in row
    ]
    assert labels[0] == "☑ Чат 2"
    assert labels[1] == "☑ Чат 4"
    assert labels[2] == "☐ Чат 1"


def test_build_keyboard_marks_allowed_and_navigation(access_db):
    access_db.allow_chat(2, "B")
    dialogs = [
        {"chat_id": i, "title": f"Чат {i}", "type": "user", "is_group": False, "is_channel": False}
        for i in range(1, 11)
    ]

    markup = ui.build_keyboard(dialogs, page=0)
    buttons = [button for row in markup.inline_keyboard for button in row]
    by_text = {button.text: button for button in buttons}

    assert "☑ Чат 2" in by_text
    assert "☐ Чат 1" in by_text
    assert by_text["Разрешено: 1"].callback_data == "tgaccess:allowed:0"
    assert any(button.callback_data == "tgaccess:page:1" for button in buttons)
    assert not any(button.callback_data == "tgaccess:page:-1" for button in buttons)


async def test_handle_access_callback_toggle(monkeypatch, access_db):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    message = FakeMessage()
    query = FakeCallbackQuery("tgaccess:toggle:0:0", message)
    update = FakeUpdate(100, message=message, callback_query=query)
    context = make_context(user_data={
        ui.DIALOGS_KEY: [
            {"chat_id": 777, "title": "Разрешённый чат", "type": "user", "is_group": False, "is_channel": False}
        ]
    })

    await ui.handle_access_callback(update, context)
    assert access_db.is_chat_allowed(777) is True
    assert "Доступ разрешён" in query.answers[-1][0]

    await ui.handle_access_callback(update, context)
    assert access_db.is_chat_allowed(777) is False
    assert "Доступ отозван" in query.answers[-1][0]


async def test_handle_access_callback_finish(monkeypatch, access_db):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    message = FakeMessage()
    query = FakeCallbackQuery("tgaccess:finish", message)
    update = FakeUpdate(100, message=message, callback_query=query)
    context = make_context(user_data={ui.DIALOGS_KEY: []})

    await ui.handle_access_callback(update, context)

    assert query.answers[-1][0] == "Настройки сохранены"
    assert "Настройки доступа сохранены" in query.edits[-1][0]


def test_build_allowed_keyboard_shows_revoke_buttons_and_navigation():
    allowed = [
        {"chat_id": i, "title": f"Чат {i}"}
        for i in range(1, 11)
    ]

    markup = ui.build_allowed_keyboard(allowed, page=0)
    buttons = [button for row in markup.inline_keyboard for button in row]
    callbacks = {button.callback_data for button in buttons}

    assert "tgaccess:revoke:1:0" in callbacks
    assert "tgaccess:allowed:1" in callbacks
    assert "tgaccess:page:0" in callbacks
    assert "tgaccess:allowed:-1" not in callbacks
    assert all(not button.text.startswith("❌ Чат 9") for button in buttons)


async def test_handle_access_callback_opens_allowed_list(monkeypatch, access_db):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    access_db.allow_chat(777, "Разрешённый чат")
    message = FakeMessage()
    query = FakeCallbackQuery("tgaccess:allowed:0", message)
    update = FakeUpdate(100, message=message, callback_query=query)
    context = make_context(user_data={ui.DIALOGS_KEY: []})

    await ui.handle_access_callback(update, context)

    assert query.answers[-1][0] is None
    text, kwargs = query.edits[-1]
    assert "Разрешённые Telegram-чаты" in text
    assert "Всего разрешено: 1" in text

    buttons = [
        button
        for row in kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    revoke = [
        button for button in buttons
        if button.callback_data == "tgaccess:revoke:777:0"
    ]
    assert len(revoke) == 1
    assert "Разрешённый чат" in revoke[0].text


async def test_handle_access_callback_revokes_from_allowed_list(
    monkeypatch,
    access_db,
):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    access_db.allow_chat(777, "Разрешённый чат")
    message = FakeMessage()
    query = FakeCallbackQuery("tgaccess:revoke:777:0", message)
    update = FakeUpdate(100, message=message, callback_query=query)
    context = make_context(user_data={ui.DIALOGS_KEY: []})

    await ui.handle_access_callback(update, context)

    assert access_db.is_chat_allowed(777) is False
    assert "Доступ отозван" in query.answers[-1][0]
    text, kwargs = query.edits[-1]
    assert "Разрешённых чатов пока нет" in text

    buttons = [
        button
        for row in kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    assert not any(
        button.callback_data.startswith("tgaccess:revoke:")
        for button in buttons
    )
    assert any(button.callback_data == "tgaccess:page:0" for button in buttons)
