from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.ext import ApplicationHandlerStop

import bot


class FakeStatus:
    def __init__(self, text=""):
        self.text = text
        self.edits = []

    async def edit_text(self, text, **kwargs):
        self.text = text
        self.edits.append(text)
        return self


class FakeMessage:
    def __init__(self, text=""):
        self.text = text
        self.replies = []
        self.statuses = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        status = FakeStatus(text)
        self.statuses.append(status)
        return status


class FakeUpdate:
    def __init__(self, uid, text=""):
        self.effective_user = SimpleNamespace(id=uid)
        self.message = FakeMessage(text)


def make_context(args=None):
    return SimpleNamespace(
        args=args or [],
        user_data={},
    )


async def test_telegram_agent_start_denied_for_non_owner(monkeypatch):
    monkeypatch.setattr(bot, "TG_AGENT_OWNER_ID", 100)
    update = FakeUpdate(200)
    context = make_context()

    await bot.telegram_agent_start(update, context)

    assert "нет доступа" in update.message.replies[0]
    assert "telegram_agent_mode" not in context.user_data


async def test_telegram_agent_start_enables_mode(monkeypatch):
    monkeypatch.setattr(bot, "TG_AGENT_OWNER_ID", 100)
    update = FakeUpdate(100)
    context = make_context()

    await bot.telegram_agent_start(update, context)

    assert context.user_data["telegram_agent_mode"] is True
    assert "Режим Telegram-агента включён" in update.message.replies[0]


async def test_telegram_agent_start_with_inline_question(monkeypatch):
    monkeypatch.setattr(bot, "TG_AGENT_OWNER_ID", 100)
    runner = AsyncMock()
    monkeypatch.setattr(bot, "run_telegram_agent", runner)
    update = FakeUpdate(100)
    context = make_context(args=["найди", "дедлайн"])

    await bot.telegram_agent_start(update, context)

    assert context.user_data["telegram_agent_mode"] is False
    runner.assert_awaited_once_with(update, "найди дедлайн")


async def test_telegram_agent_stop(monkeypatch):
    monkeypatch.setattr(bot, "TG_AGENT_OWNER_ID", 100)
    update = FakeUpdate(100)
    context = make_context()
    context.user_data["telegram_agent_mode"] = True

    await bot.telegram_agent_stop(update, context)

    assert context.user_data["telegram_agent_mode"] is False
    assert "выключен" in update.message.replies[0]


async def test_telegram_agent_stop_denied_for_non_owner(monkeypatch):
    monkeypatch.setattr(bot, "TG_AGENT_OWNER_ID", 100)
    update = FakeUpdate(200)
    context = make_context()
    context.user_data["telegram_agent_mode"] = True

    await bot.telegram_agent_stop(update, context)

    assert context.user_data["telegram_agent_mode"] is True
    assert "нет доступа" in update.message.replies[0]


async def test_run_telegram_agent_truncates_answer(monkeypatch):
    answer = "A" * 5000
    monkeypatch.setattr(bot, "get_user", lambda uid: None)
    ask = AsyncMock(return_value=answer)
    monkeypatch.setattr(bot, "ask_telegram_agent", ask)
    update = FakeUpdate(100, "вопрос")

    await bot.run_telegram_agent(update, "вопрос")

    status = update.message.statuses[-1]
    assert status.edits == ["A" * 4000]
    ask.assert_awaited_once_with(
        "вопрос",
        message_limit=bot.DEFAULT_TELEGRAM_MESSAGE_LIMIT,
    )


async def test_run_telegram_agent_uses_user_message_limit(monkeypatch):
    monkeypatch.setattr(
        bot,
        "get_user",
        lambda uid: {"telegram_history_limit": 55},
    )
    ask = AsyncMock(return_value="ответ")
    monkeypatch.setattr(bot, "ask_telegram_agent", ask)
    update = FakeUpdate(100, "вопрос")

    await bot.run_telegram_agent(update, "вопрос")

    ask.assert_awaited_once_with("вопрос", message_limit=55)


async def test_run_telegram_agent_handles_value_error(monkeypatch):
    monkeypatch.setattr(bot, "get_user", lambda uid: None)
    monkeypatch.setattr(
        bot,
        "ask_telegram_agent",
        AsyncMock(side_effect=ValueError("Слишком короткий вопрос")),
    )
    update = FakeUpdate(100, "a")

    await bot.run_telegram_agent(update, "a")

    status = update.message.statuses[-1]
    assert status.edits == ["Некорректный запрос: Слишком короткий вопрос"]


async def test_run_telegram_agent_handles_unexpected_error(monkeypatch):
    monkeypatch.setattr(bot, "get_user", lambda uid: None)
    monkeypatch.setattr(
        bot,
        "ask_telegram_agent",
        AsyncMock(side_effect=RuntimeError("boom")),
    )
    monkeypatch.setattr(bot.traceback, "print_exception", lambda *args, **kwargs: None)
    update = FakeUpdate(100, "вопрос")

    await bot.run_telegram_agent(update, "вопрос")

    status = update.message.statuses[-1]
    assert "Не удалось выполнить запрос" in status.edits[0]
    assert "RuntimeError" in status.edits[0]


async def test_handle_telegram_agent_message_ignores_non_owner(monkeypatch):
    monkeypatch.setattr(bot, "TG_AGENT_OWNER_ID", 100)
    monkeypatch.setattr(bot, "run_telegram_agent", AsyncMock())
    update = FakeUpdate(200, "вопрос")
    context = make_context()
    context.user_data["telegram_agent_mode"] = True

    result = await bot.handle_telegram_agent_message(update, context)

    assert result is None
    bot.run_telegram_agent.assert_not_awaited()


async def test_handle_telegram_agent_message_ignores_inactive_mode(monkeypatch):
    monkeypatch.setattr(bot, "TG_AGENT_OWNER_ID", 100)
    monkeypatch.setattr(bot, "run_telegram_agent", AsyncMock())
    update = FakeUpdate(100, "вопрос")
    context = make_context()

    result = await bot.handle_telegram_agent_message(update, context)

    assert result is None
    bot.run_telegram_agent.assert_not_awaited()


async def test_handle_telegram_agent_message_intercepts_active_mode(monkeypatch):
    monkeypatch.setattr(bot, "TG_AGENT_OWNER_ID", 100)
    runner = AsyncMock()
    monkeypatch.setattr(bot, "run_telegram_agent", runner)
    update = FakeUpdate(100, "  вопрос  ")
    context = make_context()
    context.user_data["telegram_agent_mode"] = True

    with pytest.raises(ApplicationHandlerStop):
        await bot.handle_telegram_agent_message(update, context)

    runner.assert_awaited_once_with(update, "вопрос")


async def test_handle_telegram_agent_message_ignores_empty_text(monkeypatch):
    monkeypatch.setattr(bot, "TG_AGENT_OWNER_ID", 100)
    runner = AsyncMock()
    monkeypatch.setattr(bot, "run_telegram_agent", runner)
    update = FakeUpdate(100, "   ")
    context = make_context()
    context.user_data["telegram_agent_mode"] = True

    result = await bot.handle_telegram_agent_message(update, context)

    assert result is None
    runner.assert_not_awaited()
