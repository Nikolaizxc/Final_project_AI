import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.ext import ConversationHandler

import onboarding
import settings


class FakeMessage:
    def __init__(self, text=""):
        self.text = text
        self.replies = []
        self.photos = []
        self.deleted = False

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)

    async def reply_photo(self, photo, caption=None):
        self.photos.append(caption)

    async def delete(self):
        self.deleted = True


class FakeChat:
    def __init__(self):
        self.sent = []

    async def send_message(self, text, **kwargs):
        self.sent.append(text)


class FakeUpdate:
    def __init__(self, uid, text="", message=None):
        self.effective_user = SimpleNamespace(id=uid)
        self.message = message or FakeMessage(text)
        self.effective_chat = FakeChat()


def make_context(user_data=None):
    return SimpleNamespace(user_data=user_data if user_data is not None else {})


# ============================================================
# onboarding.py
# ============================================================


async def test_send_instruction_falls_back_to_text(monkeypatch):
    monkeypatch.setattr(
        onboarding,
        "STEPS",
        [("does/not/exist.png", "Шаг 1"), ("also/missing.png", "Шаг 2")],
    )
    message = FakeMessage()
    update = SimpleNamespace(message=message)

    await onboarding.send_instruction(update)

    assert message.replies == ["Шаг 1", "Шаг 2"]
    assert message.photos == []


async def test_onboarding_start_restricts_allowed_ids(monkeypatch):
    monkeypatch.setattr(onboarding, "ALLOWED_IDS", {1})
    message = FakeMessage("/start")
    update = FakeUpdate(2, message=message)

    result = await onboarding.start(update, make_context())

    assert result == ConversationHandler.END
    assert "нет доступа" in message.replies[0]


async def test_onboarding_start_rejects_existing_user_on_start(monkeypatch):
    monkeypatch.setattr(onboarding, "ALLOWED_IDS", set())
    monkeypatch.setattr(onboarding, "get_user", lambda uid: {"telegram_id": uid})
    send = AsyncMock()
    monkeypatch.setattr(onboarding, "send_instruction", send)
    message = FakeMessage("/start")
    update = FakeUpdate(10, message=message)

    result = await onboarding.start(update, make_context())

    assert result == ConversationHandler.END
    assert "/reconnect" in message.replies[0]
    send.assert_not_awaited()


async def test_onboarding_start_allows_reconnect_for_existing_user(monkeypatch):
    monkeypatch.setattr(onboarding, "ALLOWED_IDS", set())
    monkeypatch.setattr(onboarding, "get_user", lambda uid: {"telegram_id": uid})
    send = AsyncMock()
    monkeypatch.setattr(onboarding, "send_instruction", send)
    message = FakeMessage("/reconnect")
    update = FakeUpdate(10, message=message)

    result = await onboarding.start(update, make_context())

    assert result == onboarding.LOGIN
    send.assert_awaited_once_with(update)
    assert any("логин" in reply for reply in message.replies)


async def test_onboarding_start_new_user(monkeypatch):
    monkeypatch.setattr(onboarding, "ALLOWED_IDS", set())
    monkeypatch.setattr(onboarding, "get_user", lambda uid: None)
    send = AsyncMock()
    monkeypatch.setattr(onboarding, "send_instruction", send)
    message = FakeMessage("/start")
    update = FakeUpdate(10, message=message)

    result = await onboarding.start(update, make_context())

    assert result == onboarding.LOGIN
    send.assert_awaited_once_with(update)


async def test_onboarding_got_login_stores_login():
    message = FakeMessage("  user@yandex.ru  ")
    update = FakeUpdate(10, message=message)
    context = make_context()

    result = await onboarding.got_login(update, context)

    assert result == onboarding.PASSWORD
    assert context.user_data["login"] == "user@yandex.ru"
    assert "пароль" in message.replies[0].lower()


async def test_onboarding_got_password_deletes_message_and_asks_calendar():
    message = FakeMessage("app-password")
    update = FakeUpdate(10, message=message)
    context = make_context({"login": "user"})

    result = await onboarding.got_password(update, context)

    assert result == onboarding.CALENDAR
    assert message.deleted is True
    assert context.user_data["password"] == "app-password"
    assert onboarding.DEFAULT_CALENDAR in update.effective_chat.sent[0]


@pytest.mark.parametrize("calendar_text, expected", [
    (".", onboarding.DEFAULT_CALENDAR),
    ("", onboarding.DEFAULT_CALENDAR),
    ("Учёба 2", "Учёба 2"),
])
async def test_onboarding_got_calendar_success(monkeypatch, calendar_text, expected):
    checks = []
    monkeypatch.setattr(
        onboarding,
        "check_yandex",
        lambda login, password, calendar: (checks.append((login, password, calendar)) or (True, "")),
    )
    saved = []
    monkeypatch.setattr(
        onboarding,
        "save_user",
        lambda *args: saved.append(args),
    )
    monkeypatch.setattr(onboarding, "encrypt_secret", lambda password: f"enc:{password}")

    message = FakeMessage(calendar_text)
    update = FakeUpdate(10, message=message)
    context = make_context({"login": "user", "password": "pwd"})

    result = await onboarding.got_calendar(update, context)

    assert result == ConversationHandler.END
    assert checks == [("user", "pwd", expected)]
    assert saved == [(10, "user", "enc:pwd", expected)]
    assert context.user_data == {}
    assert "Готово" in message.replies[-1]


async def test_onboarding_got_calendar_failure_returns_to_login(monkeypatch):
    monkeypatch.setattr(onboarding, "check_yandex", lambda *args: (False, "неверный пароль"))
    message = FakeMessage("Учёба")
    update = FakeUpdate(10, message=message)
    context = make_context({"login": "user", "password": "pwd"})

    result = await onboarding.got_calendar(update, context)

    assert result == onboarding.LOGIN
    assert "password" not in context.user_data
    assert context.user_data["login"] == "user"
    assert "Не получилось" in message.replies[-1]


async def test_onboarding_cancel_clears_state():
    message = FakeMessage("/cancel")
    update = FakeUpdate(10, message=message)
    context = make_context({"login": "user", "password": "pwd"})

    result = await onboarding.cancel(update, context)

    assert result == ConversationHandler.END
    assert context.user_data == {}
    assert "Отменено" in message.replies[-1]


def test_build_onboarding_handler():
    handler = onboarding.build_onboarding_handler()

    assert isinstance(handler, ConversationHandler)
    commands = set(handler.entry_points[0].commands)
    assert commands == {"start", "reconnect"}


# ============================================================
# settings.py
# ============================================================


async def test_setconfig_requires_user(monkeypatch):
    monkeypatch.setattr(settings, "get_user", lambda uid: None)
    message = FakeMessage("/setconfig")
    update = FakeUpdate(10, message=message)

    result = await settings.setconfig(update, make_context())

    assert result == ConversationHandler.END
    assert "Сначала подключи календарь" in message.replies[0]


async def test_setconfig_starts_configuration(monkeypatch):
    monkeypatch.setattr(
        settings,
        "get_user",
        lambda uid: {
            "timezone": "Europe/Moscow",
            "event_minutes": 90,
            "telegram_history_limit": 40,
        },
    )
    message = FakeMessage("/setconfig")
    update = FakeUpdate(10, message=message)
    context = make_context()

    result = await settings.setconfig(update, context)

    assert result == settings.TZ_STATE
    assert context.user_data["cfg_old"] == {
        "tz": "Europe/Moscow",
        "minutes": 90,
        "messages": 40,
    }
    assert "спб +0" in message.replies[0]


async def test_setconfig_uses_default_message_limit(monkeypatch):
    monkeypatch.setattr(
        settings,
        "get_user",
        lambda uid: {"timezone": "Europe/Moscow", "event_minutes": 90},
    )
    message = FakeMessage("/setconfig")
    update = FakeUpdate(10, message=message)
    context = make_context()

    await settings.setconfig(update, context)

    assert context.user_data["cfg_old"]["messages"] == settings.DEFAULT_MESSAGES


@pytest.mark.parametrize("text, expected_tz", [
    ("4", "Asia/Krasnoyarsk"),
    ("+4", "Asia/Krasnoyarsk"),
    ("-1", "Europe/Kaliningrad"),
    (".", "Europe/Moscow"),
])
async def test_got_timezone_valid(text, expected_tz):
    message = FakeMessage(text)
    update = FakeUpdate(10, message=message)
    context = make_context({
        "cfg_old": {"tz": "Europe/Moscow", "minutes": 90, "messages": 30},
    })

    result = await settings.got_timezone(update, context)

    assert result == settings.MINUTES_STATE
    assert context.user_data["cfg_tz"] == expected_tz
    assert "90" in message.replies[-1]


@pytest.mark.parametrize("text", ["abc", "99", "", "10"])
async def test_got_timezone_invalid(text):
    message = FakeMessage(text)
    update = FakeUpdate(10, message=message)
    context = make_context({
        "cfg_old": {"tz": "Europe/Moscow", "minutes": 90, "messages": 30},
    })

    result = await settings.got_timezone(update, context)

    assert result == settings.TZ_STATE
    assert "cfg_tz" not in context.user_data
    assert "Не знаю такого пояса" in message.replies[-1]


async def test_got_minutes_stores_and_asks_messages(monkeypatch):
    called = []
    monkeypatch.setattr(
        settings,
        "update_user_settings",
        lambda *args: called.append(args) or True,
    )
    message = FakeMessage("60")
    update = FakeUpdate(10, message=message)
    context = make_context({
        "cfg_old": {"tz": "Europe/Moscow", "minutes": 90, "messages": 30},
        "cfg_tz": "Asia/Krasnoyarsk",
    })

    result = await settings.got_minutes(update, context)

    assert result == settings.MESSAGES_STATE
    assert context.user_data["cfg_minutes"] == 60
    assert called == []
    assert "Сколько последних сообщений" in message.replies[-1]
    assert "30" in message.replies[-1]


async def test_got_minutes_keeps_old_value_with_dot():
    message = FakeMessage(".")
    update = FakeUpdate(10, message=message)
    context = make_context({
        "cfg_old": {"tz": "Europe/Moscow", "minutes": 90, "messages": 30},
        "cfg_tz": "Europe/Moscow",
    })

    result = await settings.got_minutes(update, context)

    assert result == settings.MESSAGES_STATE
    assert context.user_data["cfg_minutes"] == 90


@pytest.mark.parametrize("text", ["14", "481", "abc", "", "-5"])
async def test_got_minutes_invalid(monkeypatch, text):
    called = []
    monkeypatch.setattr(
        settings,
        "update_user_settings",
        lambda *args: called.append(args) or True,
    )
    message = FakeMessage(text)
    update = FakeUpdate(10, message=message)
    context = make_context({
        "cfg_old": {"tz": "Europe/Moscow", "minutes": 90, "messages": 30},
        "cfg_tz": "Europe/Moscow",
    })

    result = await settings.got_minutes(update, context)

    assert result == settings.MINUTES_STATE
    assert called == []
    assert "Нужно целое число" in message.replies[-1]


async def test_got_messages_saves_settings(monkeypatch):
    calls = []
    monkeypatch.setattr(
        settings,
        "update_user_settings",
        lambda uid, tz, minutes, messages: (
            calls.append((uid, tz, minutes, messages)) or True
        ),
    )
    message = FakeMessage("50")
    update = FakeUpdate(10, message=message)
    context = make_context({
        "cfg_old": {"tz": "Europe/Moscow", "minutes": 90, "messages": 30},
        "cfg_tz": "Asia/Krasnoyarsk",
        "cfg_minutes": 60,
    })

    result = await settings.got_messages(update, context)

    assert result == ConversationHandler.END
    assert calls == [(10, "Asia/Krasnoyarsk", 60, 50)]
    assert context.user_data == {}
    assert "Сохранено" in message.replies[-1]
    assert "50" in message.replies[-1]


async def test_got_messages_keeps_old_value_with_dot(monkeypatch):
    calls = []
    monkeypatch.setattr(
        settings,
        "update_user_settings",
        lambda uid, tz, minutes, messages: (
            calls.append((uid, tz, minutes, messages)) or True
        ),
    )
    message = FakeMessage(".")
    update = FakeUpdate(10, message=message)
    context = make_context({
        "cfg_old": {"tz": "Europe/Moscow", "minutes": 90, "messages": 30},
        "cfg_tz": "Europe/Moscow",
        "cfg_minutes": 60,
    })

    result = await settings.got_messages(update, context)

    assert result == ConversationHandler.END
    assert calls == [(10, "Europe/Moscow", 60, 30)]


@pytest.mark.parametrize("text", ["0", "101", "abc", "", "-1"])
async def test_got_messages_invalid(monkeypatch, text):
    called = []
    monkeypatch.setattr(
        settings,
        "update_user_settings",
        lambda *args: called.append(args) or True,
    )
    message = FakeMessage(text)
    update = FakeUpdate(10, message=message)
    context = make_context({
        "cfg_old": {"tz": "Europe/Moscow", "minutes": 90, "messages": 30},
        "cfg_tz": "Europe/Moscow",
        "cfg_minutes": 60,
    })

    result = await settings.got_messages(update, context)

    assert result == settings.MESSAGES_STATE
    assert called == []
    assert "Нужно целое число" in message.replies[-1]


async def test_got_messages_handles_save_failure(monkeypatch):
    monkeypatch.setattr(settings, "update_user_settings", lambda *args: False)
    message = FakeMessage("45")
    update = FakeUpdate(10, message=message)
    context = make_context({
        "cfg_old": {"tz": "Europe/Moscow", "minutes": 90, "messages": 30},
        "cfg_tz": "Europe/Moscow",
        "cfg_minutes": 60,
    })

    result = await settings.got_messages(update, context)

    assert result == ConversationHandler.END
    assert "Не удалось сохранить" in message.replies[-1]


async def test_settings_cancel_clears_state():
    message = FakeMessage("/cancel")
    update = FakeUpdate(10, message=message)
    context = make_context({
        "cfg_old": {"tz": "Europe/Moscow", "minutes": 90, "messages": 30},
        "cfg_tz": "Europe/Moscow",
        "cfg_minutes": 60,
    })

    result = await settings.cancel(update, context)

    assert result == ConversationHandler.END
    assert context.user_data == {}
    assert "не изменены" in message.replies[-1]


def test_build_setconfig_handler():
    handler = settings.build_setconfig_handler()

    assert isinstance(handler, ConversationHandler)
    assert set(handler.entry_points[0].commands) == {"setconfig"}
    assert set(handler.states) == {
        settings.TZ_STATE,
        settings.MINUTES_STATE,
        settings.MESSAGES_STATE,
    }
