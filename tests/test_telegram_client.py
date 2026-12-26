import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import telegram_client.client as client_mod


class FakeMessage:
    def __init__(self, message_id, text, date, reply_to=None, from_id=None):
        self.id = message_id
        self.message = text
        self.sender_id = 42
        self.date = date
        self.reply_to = reply_to
        self.from_id = from_id


class FakeInner:
    def __init__(
        self,
        messages=None,
        dialogs=None,
        delay=0,
        topics=None,
        topic_search_results=None,
    ):
        self.messages = messages or {}
        self.dialogs = dialogs or []
        self.delay = delay
        self.topics = list(topics or [])
        self.topic_search_results = topic_search_results or {}
        self.calls = []
        self.dialog_calls = []
        self.raw_requests = []
        self.input_entities = []

    async def iter_messages(self, chat_id, search=None, limit=None, reply_to=None):
        self.calls.append({
            "chat_id": int(chat_id),
            "search": search,
            "limit": limit,
            "reply_to": reply_to,
        })
        items = list(self.messages.get(int(chat_id), []))
        if search:
            items = [
                item for item in items
                if search.lower() in (item.message or "").lower()
            ]
        for item in items[:limit]:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield item

    async def iter_dialogs(self, limit=None):
        self.dialog_calls.append(limit)
        for dialog in self.dialogs[:limit]:
            yield dialog

    async def get_input_entity(self, chat_id):
        self.input_entities.append(int(chat_id))
        return SimpleNamespace(chat_id=int(chat_id))

    async def __call__(self, request):
        self.raw_requests.append(request)
        name = type(request).__name__
        if name == "GetForumTopicsRequest":
            return SimpleNamespace(
                topics=list(self.topics),
                messages=[],
                count=len(self.topics),
            )
        if name == "SearchRequest":
            return SimpleNamespace(
                messages=list(
                    self.topic_search_results.get(request.top_msg_id, [])
                )
            )
        raise AssertionError(f"Unexpected raw request: {name}")


@pytest.fixture
def session_state():
    return {
        "active": 0,
        "max_active": 0,
        "connect_calls": 0,
        "disconnect_calls": 0,
        "events": [],
    }


@pytest.fixture
def patched_session(monkeypatch, session_state):
    async def connect(self):
        session_state["active"] += 1
        session_state["connect_calls"] += 1
        session_state["max_active"] = max(
            session_state["max_active"],
            session_state["active"],
        )
        session_state["events"].append(("connect", id(self)))
        await asyncio.sleep(0.005)

    async def disconnect(self):
        if session_state["active"] > 0:
            session_state["active"] -= 1
        session_state["disconnect_calls"] += 1
        session_state["events"].append(("disconnect", id(self)))

    monkeypatch.setattr(client_mod.TelegramUserClient, "connect", connect)
    monkeypatch.setattr(client_mod.TelegramUserClient, "disconnect", disconnect)
    return session_state


def make_client(inner):
    client = client_mod.TelegramUserClient()
    client.client = inner
    return client


def test_client_init_uses_shared_module_lock_not_own_lock():
    first = client_mod.TelegramUserClient()
    second = client_mod.TelegramUserClient()

    assert not hasattr(first, "lock")
    assert not hasattr(second, "lock")
    assert isinstance(client_mod.TELEGRAM_SESSION_LOCK, asyncio.Lock)


async def test_list_allowed_chats(access_db):
    access_db.allow_chat(10, "Чат")

    result = await client_mod.TelegramUserClient().list_allowed_chats()

    assert [(item["chat_id"], item["title"]) for item in result] == [(10, "Чат")]


async def test_search_rejects_empty_query():
    with pytest.raises(ValueError, match="пустой"):
        await client_mod.TelegramUserClient().search_allowed_messages("   ")


async def test_search_returns_empty_without_allowed_chats(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "get_allowed_chats", lambda: [])
    monkeypatch.setattr(client_mod, "get_allowed_topics", lambda: [])
    client = make_client(FakeInner())

    result = await client.search_allowed_messages("test")

    assert result == []
    assert patched_session["connect_calls"] == 0


async def test_search_rechecks_access_per_chat(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "get_allowed_chats", lambda: [
        {"chat_id": 1, "title": "A"},
        {"chat_id": 2, "title": "B"},
    ])
    monkeypatch.setattr(client_mod, "get_allowed_topics", lambda: [])
    monkeypatch.setattr(client_mod, "is_chat_allowed", lambda chat_id: chat_id == 2)
    now = datetime(2026, 12, 25, 12, 0, 0)
    inner = FakeInner(messages={
        1: [FakeMessage(1, "test old", now)],
        2: [FakeMessage(2, "test new", now)],
    })
    client = make_client(inner)

    result = await client.search_allowed_messages("test", limit=5)

    assert [item["chat_id"] for item in result] == [2]
    assert [call["chat_id"] for call in inner.calls] == [2]


async def test_search_merges_chats_and_sorts_by_date(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "get_allowed_chats", lambda: [
        {"chat_id": 1, "title": "A"},
        {"chat_id": 2, "title": "B"},
    ])
    monkeypatch.setattr(client_mod, "get_allowed_topics", lambda: [])
    monkeypatch.setattr(client_mod, "is_chat_allowed", lambda chat_id: True)
    now = datetime(2026, 12, 25, 12, 0, 0)
    old_a = [
        FakeMessage(i, "test old", now - timedelta(days=30, minutes=i))
        for i in range(25)
    ]
    fresh_b = [FakeMessage(100, "test fresh", now)]
    inner = FakeInner(messages={1: old_a, 2: fresh_b})
    client = make_client(inner)

    result = await client.search_allowed_messages("test", limit=5)

    assert len(result) == 5
    assert result[0]["chat_id"] == 2
    assert result[0]["text"] == "test fresh"
    assert [item["chat_id"] for item in result] == [2, 1, 1, 1, 1]
    # На каждый чат отдельный лимит, а не общий остаток.
    assert [call["limit"] for call in inner.calls] == [5, 5]


async def test_search_uses_per_chat_cap_for_multiple_chats(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "get_allowed_chats", lambda: [
        {"chat_id": 1, "title": "A"},
        {"chat_id": 2, "title": "B"},
    ])
    monkeypatch.setattr(client_mod, "get_allowed_topics", lambda: [])
    monkeypatch.setattr(client_mod, "is_chat_allowed", lambda chat_id: True)
    now = datetime(2026, 12, 25, 12, 0, 0)
    inner = FakeInner(messages={
        1: [FakeMessage(i, "test", now) for i in range(25)],
        2: [FakeMessage(100 + i, "test", now) for i in range(25)],
    })
    client = make_client(inner)

    result = await client.search_allowed_messages("test", limit=30)

    assert len(result) == 30
    assert [call["limit"] for call in inner.calls] == [20, 20]


async def test_search_single_chat_uses_requested_limit(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "get_allowed_chats", lambda: [
        {"chat_id": 1, "title": "A"},
    ])
    monkeypatch.setattr(client_mod, "get_allowed_topics", lambda: [])
    monkeypatch.setattr(client_mod, "is_chat_allowed", lambda chat_id: True)
    now = datetime(2026, 12, 25, 12, 0, 0)
    inner = FakeInner(messages={
        1: [FakeMessage(i, "test", now) for i in range(25)],
    })
    client = make_client(inner)

    result = await client.search_allowed_messages("test", limit=25)

    assert len(result) == 25
    assert inner.calls[0]["limit"] == 25


async def test_get_chat_history_denied_before_connect(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "is_chat_allowed", lambda chat_id: False)
    client = make_client(FakeInner())

    with pytest.raises(PermissionError, match="не разрешён"):
        await client.get_chat_history(1)

    assert patched_session["connect_calls"] == 0


async def test_get_chat_history_rechecks_access_after_connect(
    monkeypatch,
    patched_session,
):
    checks = iter([True, False])
    monkeypatch.setattr(client_mod, "is_chat_allowed", lambda chat_id: next(checks))
    client = make_client(FakeInner(messages={
        1: [FakeMessage(1, "text", datetime(2026, 12, 25))],
    }))

    with pytest.raises(PermissionError, match="больше не разрешён"):
        await client.get_chat_history(1)

    assert patched_session["connect_calls"] == 1
    assert patched_session["disconnect_calls"] == 1
    assert client.client.calls == []


async def test_get_chat_history_clamps_limit_skips_empty_and_orders_old_to_new(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "is_chat_allowed", lambda chat_id: True)
    dates = [
        datetime(2026, 12, 25, 12, 0, 0),
        datetime(2026, 12, 24, 12, 0, 0),
        datetime(2026, 12, 23, 12, 0, 0),
    ]
    messages = [
        FakeMessage(1, "new", dates[0]),
        FakeMessage(2, "", dates[1]),
        FakeMessage(3, "old", dates[2]),
    ]
    inner = FakeInner(messages={5: messages})
    client = make_client(inner)

    result = await client.get_chat_history(5, limit=500)

    assert inner.calls[0]["limit"] == client_mod.MAX_HISTORY
    assert [item["message_id"] for item in result] == [3, 1]
    assert result[0]["date"] == dates[2].isoformat()
    assert result[0]["chat_id"] if "chat_id" in result[0] else True


async def test_get_chat_history_result_fields(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "is_chat_allowed", lambda chat_id: True)
    date = datetime(2026, 12, 25, 12, 0, 0)
    client = make_client(FakeInner(messages={1: [FakeMessage(10, "hello", date)]}))

    result = await client.get_chat_history("1", limit=1)

    assert result == [{
        "message_id": 10,
        "text": "hello",
        "sender_id": 42,
        "date": date.isoformat(),
    }]


async def test_list_dialogs_maps_types_filters_unknown_and_clamps_limit(
    monkeypatch,
    patched_session,
):
    dialogs = [
        SimpleNamespace(
            id=1, name="User", entity=object(),
            is_user=True, is_group=False, is_channel=False,
        ),
        SimpleNamespace(
            id=2, name="Group", entity=object(),
            is_user=False, is_group=True, is_channel=False,
        ),
        SimpleNamespace(
            id=3, name=None, entity=object(),
            is_user=False, is_group=False, is_channel=True,
        ),
        SimpleNamespace(
            id=4, name="Unknown", entity=object(),
            is_user=False, is_group=False, is_channel=False,
        ),
    ]
    inner = FakeInner(dialogs=dialogs)
    client = make_client(inner)

    result = await client.list_dialogs(limit=500)

    assert inner.dialog_calls == [100]
    assert result == [
        {
            "chat_id": 1,
            "title": "User",
            "type": "user",
            "is_group": False,
            "is_channel": False,
            "is_forum": False,
        },
        {
            "chat_id": 2,
            "title": "Group",
            "type": "group",
            "is_group": True,
            "is_channel": False,
            "is_forum": False,
        },
        {
            "chat_id": 3,
            "title": "Без названия",
            "type": "channel",
            "is_group": False,
            "is_channel": True,
            "is_forum": False,
        },
    ]


async def test_shared_lock_serializes_different_instances(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "is_chat_allowed", lambda chat_id: True)
    now = datetime(2026, 12, 25, 12, 0, 0)
    first = make_client(FakeInner(messages={1: [FakeMessage(1, "a", now)]}, delay=0.01))
    second = make_client(FakeInner(messages={1: [FakeMessage(2, "b", now)]}, delay=0.01))

    await asyncio.gather(
        first.get_chat_history(1),
        second.get_chat_history(1),
    )

    assert patched_session["connect_calls"] == 2
    assert patched_session["disconnect_calls"] == 2
    assert patched_session["max_active"] == 1
    assert [event for event, _ in patched_session["events"]] == [
        "connect", "disconnect", "connect", "disconnect",
    ]


async def test_connect_requires_credentials(monkeypatch):
    monkeypatch.delenv("TG_API_ID", raising=False)
    monkeypatch.delenv("TG_API_HASH", raising=False)

    with pytest.raises(RuntimeError, match="TG_API_ID"):
        await client_mod.TelegramUserClient().connect()


async def test_connect_disconnects_when_session_not_authorized(monkeypatch):
    monkeypatch.setenv("TG_API_ID", "12345")
    monkeypatch.setenv("TG_API_HASH", "hash")
    created = {}

    class FakeTelethonClient:
        def __init__(self, session, api_id, api_hash):
            self.session = session
            self.connected = False
            self.disconnected = False
            created["client"] = self

        def is_connected(self):
            return self.connected

        async def connect(self):
            self.connected = True

        async def disconnect(self):
            self.connected = False
            self.disconnected = True

        async def is_user_authorized(self):
            return False

    monkeypatch.setattr(client_mod, "TelegramClient", FakeTelethonClient)

    with pytest.raises(RuntimeError, match="не авторизован"):
        await client_mod.TelegramUserClient().connect()

    assert created["client"].disconnected is True

# ============================================================
# Forum topics
# ============================================================


async def test_list_forum_topics_maps_topics_and_uses_raw_request(
    patched_session,
):
    inner = FakeInner(topics=[
        SimpleNamespace(id=1, title="General", closed=None, pinned=None),
        SimpleNamespace(id=42, title="вопросы", closed=True, pinned=True),
        SimpleNamespace(id=43, title="Флудилка", closed=False, pinned=False),
    ])
    client = make_client(inner)

    result = await client.list_forum_topics(-100123, limit=50)

    assert result == [
        {
            "topic_id": 1,
            "title": "General",
            "closed": False,
            "pinned": False,
            "is_general": True,
        },
        {
            "topic_id": 42,
            "title": "вопросы",
            "closed": True,
            "pinned": True,
            "is_general": False,
        },
        {
            "topic_id": 43,
            "title": "Флудилка",
            "closed": False,
            "pinned": False,
            "is_general": False,
        },
    ]
    assert inner.input_entities == [-100123]
    assert len(inner.raw_requests) == 1
    request = inner.raw_requests[0]
    assert type(request).__name__ == "GetForumTopicsRequest"
    assert request.limit == 50
    assert patched_session["connect_calls"] == 1
    assert patched_session["disconnect_calls"] == 1


async def test_get_chat_history_topic_denied_before_connect(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "is_topic_allowed", lambda chat_id, topic_id: False)
    client = make_client(FakeInner())

    with pytest.raises(PermissionError, match="Тема не разрешена"):
        await client.get_chat_history(5, topic_id=42)

    assert patched_session["connect_calls"] == 0


async def test_get_chat_history_without_topic_does_not_use_topic_access(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "is_chat_allowed", lambda chat_id: False)
    monkeypatch.setattr(client_mod, "is_topic_allowed", lambda chat_id, topic_id: True)
    client = make_client(FakeInner())

    with pytest.raises(PermissionError, match="Чат не разрешён"):
        await client.get_chat_history(5)

    assert patched_session["connect_calls"] == 0


async def test_get_chat_history_topic_passes_reply_to_and_marks_topic(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "is_topic_allowed", lambda chat_id, topic_id: True)
    dates = [
        datetime(2026, 12, 25, 12, 0, 0),
        datetime(2026, 12, 24, 12, 0, 0),
    ]
    inner = FakeInner(messages={
        5: [
            FakeMessage(1, "new", dates[0]),
            FakeMessage(2, "old", dates[1]),
        ]
    })
    client = make_client(inner)

    result = await client.get_chat_history(5, limit=5, topic_id=42)

    assert inner.calls[0]["reply_to"] == 42
    assert [item["message_id"] for item in result] == [2, 1]
    assert all(item["topic_id"] == 42 for item in result)


async def test_get_chat_history_general_topic_filters_other_topics(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "is_topic_allowed", lambda chat_id, topic_id: True)
    now = datetime(2026, 12, 25, 12, 0, 0)
    topic_reply = SimpleNamespace(
        forum_topic=True,
        reply_to_top_id=42,
        reply_to_msg_id=42,
    )
    ordinary_reply = SimpleNamespace(
        forum_topic=False,
        reply_to_top_id=None,
        reply_to_msg_id=5,
    )
    inner = FakeInner(messages={
        5: [
            FakeMessage(3, "general new", now, reply_to=ordinary_reply),
            FakeMessage(2, "other topic", now, reply_to=topic_reply),
            FakeMessage(1, "general old", now),
        ]
    })
    client = make_client(inner)

    result = await client.get_chat_history(5, limit=2, topic_id=1)

    assert inner.calls[0]["reply_to"] is None
    assert inner.calls[0]["limit"] == 50
    assert [item["message_id"] for item in result] == [1, 3]
    assert all(item["topic_id"] == 1 for item in result)


async def test_search_uses_topic_filter_for_allowed_topic(
    monkeypatch,
    patched_session,
):
    monkeypatch.setattr(client_mod, "get_allowed_chats", lambda: [])
    monkeypatch.setattr(client_mod, "get_allowed_topics", lambda: [{
        "chat_id": 5,
        "topic_id": 42,
        "title": "вопросы",
        "chat_title": "Суирнеке",
    }])
    monkeypatch.setattr(
        client_mod,
        "is_topic_allowed",
        lambda chat_id, topic_id: chat_id == 5 and topic_id == 42,
    )
    now = datetime(2026, 12, 25, 12, 0, 0)
    inner = FakeInner(topic_search_results={
        42: [
            FakeMessage(
                10,
                "test question",
                now,
                from_id=SimpleNamespace(user_id=77),
            )
        ]
    })
    client = make_client(inner)

    result = await client.search_allowed_messages("test", limit=5)

    assert len(inner.raw_requests) == 1
    request = inner.raw_requests[0]
    assert type(request).__name__ == "SearchRequest"
    assert request.top_msg_id == 42
    assert request.q == "test"
    assert result == [{
        "chat_id": 5,
        "chat_title": "Суирнеке",
        "topic_id": 42,
        "topic_title": "вопросы",
        "message_id": 10,
        "text": "test question",
        "sender_id": 77,
        "date": now.isoformat(),
    }]
