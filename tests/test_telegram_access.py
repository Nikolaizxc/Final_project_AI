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
    def __init__(self, entity=None, dialogs=None, topics=None):
        self.client = FakeInner(entity or SimpleNamespace(id=4242))
        self.dialogs = dialogs or []
        self.topics = topics or []
        self.topic_requests = []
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

    async def list_forum_topics(self, chat_id):
        self.topic_requests.append(chat_id)
        return self.topics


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


def test_access_allow_topic_and_get(access_db):
    access_db.allow_topic(20, 42, "  вопросы  ", "  Форум  ")

    topics = access_db.get_allowed_topics()

    assert len(topics) == 1
    assert topics[0]["chat_id"] == 20
    assert topics[0]["topic_id"] == 42
    assert topics[0]["title"] == "вопросы"
    assert topics[0]["chat_title"] == "Форум"
    assert access_db.is_topic_allowed(20, 42) is True
    assert access_db.is_topic_allowed(20, 43) is False
    assert access_db.is_chat_allowed(20) is False


def test_access_allow_topic_upserts_title(access_db):
    access_db.allow_topic(20, 42, "Старое", "Форум")
    access_db.allow_topic(20, 42, "Новое", "Форум")

    topics = access_db.get_allowed_topics()

    assert len(topics) == 1
    assert topics[0]["title"] == "Новое"


def test_access_allow_topic_rejects_empty_titles(access_db):
    with pytest.raises(ValueError):
        access_db.allow_topic(20, 42, "   ", "Форум")

    with pytest.raises(ValueError):
        access_db.allow_topic(20, 42, "Тема", "   ")


def test_access_whole_chat_allows_any_topic(access_db):
    access_db.allow_chat(20, "Форум")

    assert access_db.is_topic_allowed(20, 1) is True
    assert access_db.is_topic_allowed(20, 999) is True


def test_access_allow_chat_replaces_topic_permissions(access_db):
    access_db.allow_topic(20, 42, "вопросы", "Форум")
    access_db.allow_chat(20, "Форум")

    assert access_db.is_chat_allowed(20) is True
    assert access_db.get_allowed_topics() == []
    assert access_db.is_topic_allowed(20, 42) is True


def test_access_revoke_chat_removes_topic_permissions(access_db):
    access_db.allow_topic(20, 42, "вопросы", "Форум")

    assert access_db.revoke_chat(20) is False
    assert access_db.get_allowed_topics() == []
    assert access_db.is_topic_allowed(20, 42) is False


def test_access_revoke_topic(access_db):
    access_db.allow_topic(20, 42, "вопросы", "Форум")

    assert access_db.revoke_topic(20, 42) is True
    assert access_db.revoke_topic(20, 42) is False
    assert access_db.is_topic_allowed(20, 42) is False
    assert access_db.get_allowed_topics() == []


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
    assert by_text["Чатов с доступом: 1"].callback_data == "tgaccess:allowed:0"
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


async def test_finish_counts_chats_with_access_instead_of_topics(
    monkeypatch,
    access_db,
):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    access_db.allow_topic(5, 1, "важное", "Суирнеке")
    access_db.allow_topic(5, 2, "Флудилка", "Суирнеке")
    access_db.allow_topic(5, 3, "вопросы", "Суирнеке")
    access_db.allow_chat(10, "Учёба")

    message = FakeMessage()
    query = FakeCallbackQuery("tgaccess:finish", message)
    update = FakeUpdate(100, message=message, callback_query=query)
    context = make_context(user_data={ui.DIALOGS_KEY: []})

    await ui.handle_access_callback(update, context)

    text = query.edits[-1][0]
    assert "Разрешённых чатов: 2" in text
    assert "Разрешённых тем: 3" in text


def test_build_keyboard_counts_unique_chats_with_topic_access(access_db):
    access_db.allow_topic(5, 1, "важное", "Суирнеке")
    access_db.allow_topic(5, 2, "Флудилка", "Суирнеке")
    access_db.allow_topic(5, 3, "вопросы", "Суирнеке")
    dialogs = [{
        "chat_id": 5,
        "title": "Суирнеке",
        "type": "group",
        "is_group": True,
        "is_channel": False,
        "is_forum": True,
    }]

    markup = ui.build_keyboard(dialogs, page=0)
    buttons = [button for row in markup.inline_keyboard for button in row]

    assert any(
        button.text == "Чатов с доступом: 1"
        for button in buttons
    )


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
    assert "Разрешённых чатов: 1" in text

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


# ============================================================
# Forum topics UI
# ============================================================


def test_build_keyboard_forum_opens_topics(access_db):
    dialogs = [{
        "chat_id": 5,
        "title": "Суирнеке",
        "type": "group",
        "is_group": True,
        "is_channel": False,
        "is_forum": True,
    }]

    markup = ui.build_keyboard(dialogs, page=0)
    buttons = [button for row in markup.inline_keyboard for button in row]

    assert buttons[0].text == "☐ Суирнеке"
    assert buttons[0].callback_data == "tgaccess:topics:0:0"


async def test_show_dialogs_puts_topic_chat_first_and_marks_partial(
    monkeypatch,
    access_db,
):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    access_db.allow_topic(4, 42, "вопросы", "Форум")
    dialogs = [
        {
            "chat_id": 1,
            "title": "Обычный чат",
            "type": "user",
            "is_group": False,
            "is_channel": False,
            "is_forum": False,
        },
        {
            "chat_id": 4,
            "title": "Форум",
            "type": "group",
            "is_group": True,
            "is_channel": False,
            "is_forum": True,
        },
    ]
    fake = FakeTelegramClient(dialogs=dialogs)
    monkeypatch.setattr(ui, "TelegramUserClient", lambda: fake)

    message = FakeMessage()
    update = FakeUpdate(100, message=message)
    context = make_context()

    await ui.show_dialogs(update, context)

    stored = context.user_data[ui.DIALOGS_KEY]
    assert [chat["chat_id"] for chat in stored] == [4, 1]

    markup = message.statuses[-1].edits[-1][1]["reply_markup"]
    labels = [
        button.text
        for row in markup.inline_keyboard
        for button in row
    ]
    assert labels[0] == "◐ Форум"
    assert labels[1] == "☐ Обычный чат"
    assert "Чатов с доступом: 1" in labels


async def test_handle_access_callback_opens_topics(monkeypatch, access_db):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    dialog = {
        "chat_id": 5,
        "title": "Суирнеке",
        "type": "group",
        "is_group": True,
        "is_channel": False,
        "is_forum": True,
    }
    topics = [
        {"topic_id": 1, "title": "General", "is_general": True},
        {"topic_id": 42, "title": "вопросы", "is_general": False},
    ]
    fake = FakeTelegramClient(topics=topics)
    monkeypatch.setattr(ui, "TelegramUserClient", lambda: fake)

    message = FakeMessage()
    query = FakeCallbackQuery("tgaccess:topics:0:0", message)
    update = FakeUpdate(100, message=message, callback_query=query)
    context = make_context(user_data={ui.DIALOGS_KEY: [dialog]})

    await ui.handle_access_callback(update, context)

    assert fake.topic_requests == [5]
    assert fake.disconnect_calls == 1
    assert context.user_data[ui.TOPIC_VIEW_KEY]["chat_id"] == 5
    assert context.user_data[ui.TOPIC_VIEW_KEY]["topics"] == topics

    text, kwargs = query.edits[-1]
    assert "Темы форума «Суирнеке»" in text
    assert "Разрешено тем: 0 из 2" in text

    buttons = [
        button
        for row in kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    callbacks = {button.callback_data for button in buttons}
    assert "tgaccess:topic_toggle:1:0" in callbacks
    assert "tgaccess:topic_toggle:42:0" in callbacks
    assert "tgaccess:topic_chat:0" in callbacks
    assert "tgaccess:page:0" in callbacks


async def test_handle_access_callback_toggles_topic(monkeypatch, access_db):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    view = {
        "chat_id": 5,
        "title": "Суирнеке",
        "dialog_page": 0,
        "topics": [
            {"topic_id": 1, "title": "General", "is_general": True},
            {"topic_id": 42, "title": "вопросы", "is_general": False},
        ],
    }
    message = FakeMessage()
    query = FakeCallbackQuery("tgaccess:topic_toggle:42:0", message)
    update = FakeUpdate(100, message=message, callback_query=query)
    context = make_context(user_data={
        ui.DIALOGS_KEY: [],
        ui.TOPIC_VIEW_KEY: view,
    })

    await ui.handle_access_callback(update, context)

    assert access_db.is_topic_allowed(5, 42) is True
    assert "Доступ к теме разрешён" in query.answers[-1][0]
    text, kwargs = query.edits[-1]
    assert "Разрешено тем: 1 из 2" in text
    buttons = [
        button
        for row in kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    assert any(button.text == "☑ вопросы" for button in buttons)

    await ui.handle_access_callback(update, context)

    assert access_db.is_topic_allowed(5, 42) is False
    assert "Доступ к теме отозван" in query.answers[-1][0]


async def test_handle_access_callback_blocks_topic_toggle_when_whole_chat_allowed(
    monkeypatch,
    access_db,
):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    access_db.allow_chat(5, "Суирнеке")
    view = {
        "chat_id": 5,
        "title": "Суирнеке",
        "dialog_page": 0,
        "topics": [
            {"topic_id": 42, "title": "вопросы", "is_general": False},
        ],
    }
    message = FakeMessage()
    query = FakeCallbackQuery("tgaccess:topic_toggle:42:0", message)
    update = FakeUpdate(100, message=message, callback_query=query)
    context = make_context(user_data={
        ui.DIALOGS_KEY: [],
        ui.TOPIC_VIEW_KEY: view,
    })

    await ui.handle_access_callback(update, context)

    assert "Весь чат уже разрешён" in query.answers[-1][0]
    assert access_db.is_topic_allowed(5, 42) is True
    assert query.edits == []


async def test_handle_access_callback_topic_chat_toggles_whole_forum(
    monkeypatch,
    access_db,
):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    access_db.allow_topic(5, 42, "вопросы", "Суирнеке")
    view = {
        "chat_id": 5,
        "title": "Суирнеке",
        "dialog_page": 0,
        "topics": [
            {"topic_id": 42, "title": "вопросы", "is_general": False},
        ],
    }
    message = FakeMessage()
    query = FakeCallbackQuery("tgaccess:topic_chat:0", message)
    update = FakeUpdate(100, message=message, callback_query=query)
    context = make_context(user_data={
        ui.DIALOGS_KEY: [],
        ui.TOPIC_VIEW_KEY: view,
    })

    await ui.handle_access_callback(update, context)

    assert access_db.is_chat_allowed(5) is True
    assert access_db.get_allowed_topics() == []
    assert "Доступ ко всему чату разрешён" in query.answers[-1][0]
    text, kwargs = query.edits[-1]
    assert "разрешён весь чат целиком" in text
    buttons = [
        button
        for row in kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    assert any(button.text == "❌ Запретить весь чат" for button in buttons)

    await ui.handle_access_callback(update, context)

    assert access_db.is_chat_allowed(5) is False
    assert "Доступ ко всему чату отозван" in query.answers[-1][0]


def test_build_topics_keyboard_paginates():
    view = {
        "chat_id": 5,
        "title": "Форум",
        "dialog_page": 1,
        "topics": [
            {"topic_id": i, "title": f"Тема {i}", "is_general": i == 1}
            for i in range(1, 11)
        ],
    }

    markup = ui.build_topics_keyboard(view, page=0)
    buttons = [button for row in markup.inline_keyboard for button in row]
    callbacks = {button.callback_data for button in buttons}

    assert "tgaccess:topic_toggle:1:0" in callbacks
    assert "tgaccess:topic_page:1" in callbacks
    assert "tgaccess:page:1" in callbacks
    assert "tgaccess:topic_page:-1" not in callbacks


async def test_allowed_list_shows_and_revokes_topic(monkeypatch, access_db):
    monkeypatch.setattr(ui, "OWNER_ID", 100)
    access_db.allow_topic(5, 42, "вопросы", "Суирнеке")
    message = FakeMessage()
    query = FakeCallbackQuery("tgaccess:allowed:0", message)
    update = FakeUpdate(100, message=message, callback_query=query)
    context = make_context(user_data={ui.DIALOGS_KEY: []})

    await ui.handle_access_callback(update, context)

    text, kwargs = query.edits[-1]
    assert "Разрешённых чатов: 1" in text
    assert "Разрешённых тем: 1" in text
    buttons = [
        button
        for row in kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    topic_button = next(
        button
        for button in buttons
        if button.callback_data.startswith("tgaccess:revoke_topic:")
    )
    assert topic_button.callback_data == "tgaccess:revoke_topic:5:42:0"
    assert "Суирнеке" in topic_button.text
    assert "вопросы" in topic_button.text

    revoke_query = FakeCallbackQuery("tgaccess:revoke_topic:5:42:0", message)
    revoke_update = FakeUpdate(100, message=message, callback_query=revoke_query)

    await ui.handle_access_callback(revoke_update, context)

    assert access_db.is_topic_allowed(5, 42) is False
    assert "Доступ к теме отозван" in revoke_query.answers[-1][0]
    text, kwargs = revoke_query.edits[-1]
    assert "Разрешённых чатов пока нет" in text
    buttons = [
        button
        for row in kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    assert not any(
        button.callback_data.startswith("tgaccess:revoke_topic:")
        for button in buttons
    )
