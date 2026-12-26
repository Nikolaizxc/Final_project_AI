import asyncio
import json
from types import SimpleNamespace

import pytest
from google.genai import types

import agent.telegram_agent as ta


def make_tool(name, description="desc", schema=None):
    return SimpleNamespace(
        name=name,
        description=description,
        input_schema=schema or {"type": "object", "properties": {}},
    )


def tool_result(data=None, texts=None, is_error=False):
    return SimpleNamespace(
        structured_content=data,
        content=[SimpleNamespace(text=text) for text in (texts or [])],
        is_error=is_error,
    )


class FakeSession:
    def __init__(self, tools, result=None, error=None, delay=0):
        self.tools = tools
        self.result = result
        self.error = error
        self.delay = delay
        self.calls = []

    async def list_tools(self):
        return SimpleNamespace(tools=self.tools)

    async def call_tool(self, name, arguments=None):
        self.calls.append((name, arguments))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.result


def text_response(text):
    return SimpleNamespace(text=text, candidates=[], function_calls=[])


def tool_response(*calls):
    parts = [
        types.Part.from_function_call(name=name, args=args)
        for name, args in calls
    ]
    content = types.Content(role="model", parts=parts)
    function_calls = [
        SimpleNamespace(name=name, args=args)
        for name, args in calls
    ]
    return SimpleNamespace(
        text=None,
        candidates=[SimpleNamespace(content=content)],
        function_calls=function_calls,
    )


def function_parts(contents):
    result = []
    for content in contents:
        for part in getattr(content, "parts", []) or []:
            if getattr(part, "function_response", None):
                result.append(part.function_response)
    return result


# ============================================================
# _serialize_tool_result
# ============================================================


def test_serialize_structured_content():
    raw = ta._serialize_tool_result(tool_result(data={"chat_id": 1, "allowed": True}))

    assert json.loads(raw) == {"chat_id": 1, "allowed": True}


def test_serialize_error_wraps_data():
    raw = ta._serialize_tool_result(tool_result(data={"reason": "denied"}, is_error=True))

    assert json.loads(raw) == {"error": {"reason": "denied"}}


def test_serialize_plain_text_content():
    raw = ta._serialize_tool_result(tool_result(texts=["plain text"]))

    assert "plain text" in raw
    assert len(raw) <= ta.MAX_TOOL_RESULT_LENGTH


def test_serialize_truncates_long_result():
    raw = ta._serialize_tool_result(tool_result(texts=["x" * (ta.MAX_TOOL_RESULT_LENGTH + 100)]))

    assert len(raw) == ta.MAX_TOOL_RESULT_LENGTH


# ============================================================
# _get_tool_declarations
# ============================================================


def test_get_tool_declarations_filters_and_maps_fields():
    schema = {"type": "object", "properties": {"chat_id": {"type": "integer"}}}
    tools = [
        make_tool("get_status", "status"),
        make_tool("check_chat_access", "", schema),
    ]

    declarations = ta._get_tool_declarations(tools)

    assert [item.name for item in declarations] == ["check_chat_access"]
    assert declarations[0].description == "check_chat_access"
    assert declarations[0].parameters_json_schema == schema


# ============================================================
# _run_agent
# ============================================================


async def test_run_agent_requires_declared_tools():
    session = FakeSession(tools=[make_tool("get_status")])

    with pytest.raises(RuntimeError, match="не предоставил инструменты"):
        await ta._run_agent(session, "вопрос")


async def test_run_agent_returns_direct_answer(monkeypatch):
    async def fake_generate(contents, config):
        return text_response("Короткий ответ")

    monkeypatch.setattr(ta, "_generate_with_retry", fake_generate)
    session = FakeSession(tools=[make_tool("list_allowed_chats")])

    result = await ta._run_agent(session, "вопрос")

    assert result == "Короткий ответ"
    assert session.calls == []


async def test_run_agent_calls_allowed_tool_and_passes_result(monkeypatch):
    responses = iter([
        tool_response(("check_chat_access", {"chat_id": 1})),
        text_response("Готово"),
    ])
    captured = []

    async def fake_generate(contents, config):
        captured.append(list(contents))
        return next(responses)

    monkeypatch.setattr(ta, "_generate_with_retry", fake_generate)
    session = FakeSession(
        tools=[make_tool("check_chat_access")],
        result=tool_result(data={"allowed": True}),
    )

    result = await ta._run_agent(session, "проверь чат")

    assert result == "Готово"
    assert session.calls == [("check_chat_access", {"chat_id": 1})]
    response_parts = function_parts(captured[1])
    assert len(response_parts) == 1
    assert response_parts[0].name == "check_chat_access"
    assert json.loads(response_parts[0].response["result"]) == {"allowed": True}


async def test_run_agent_rejects_disallowed_tool(monkeypatch):
    responses = iter([
        tool_response(("delete_everything", {})),
        text_response("Не буду"),
    ])
    captured = []

    async def fake_generate(contents, config):
        captured.append(list(contents))
        return next(responses)

    monkeypatch.setattr(ta, "_generate_with_retry", fake_generate)
    session = FakeSession(tools=[make_tool("check_chat_access")])

    result = await ta._run_agent(session, "удали всё")

    assert result == "Не буду"
    assert session.calls == []
    response_parts = function_parts(captured[1])
    assert response_parts[0].response["result"] == (
        '{"error": "Этот инструмент недоступен агенту."}'
    )


async def test_run_agent_reports_tool_exception_to_model(monkeypatch):
    responses = iter([
        tool_response(("list_allowed_chats", {})),
        text_response("Ответ после ошибки"),
    ])
    captured = []

    async def fake_generate(contents, config):
        captured.append(list(contents))
        return next(responses)

    monkeypatch.setattr(ta, "_generate_with_retry", fake_generate)
    session = FakeSession(
        tools=[make_tool("list_allowed_chats")],
        error=RuntimeError("boom"),
    )

    result = await ta._run_agent(session, "вопрос")

    assert result == "Ответ после ошибки"
    response_parts = function_parts(captured[1])
    payload = json.loads(response_parts[0].response["result"])
    assert payload["error"] == "RuntimeError"
    assert "boom" in payload["message"]


async def test_run_agent_treats_tool_timeout_as_tool_error(monkeypatch):
    monkeypatch.setattr(ta, "TOOL_TIMEOUT", 0.01)
    responses = iter([
        tool_response(("list_allowed_chats", {})),
        text_response("Ответ после таймаута"),
    ])
    captured = []

    async def fake_generate(contents, config):
        captured.append(list(contents))
        return next(responses)

    monkeypatch.setattr(ta, "_generate_with_retry", fake_generate)
    session = FakeSession(
        tools=[make_tool("list_allowed_chats")],
        delay=1,
    )

    result = await ta._run_agent(session, "вопрос")

    assert result == "Ответ после таймаута"
    payload = json.loads(function_parts(captured[1])[0].response["result"])
    assert payload["error"] == "TimeoutError"


async def test_run_agent_uses_fallback_after_tool_limit(monkeypatch):
    monkeypatch.setattr(ta, "MAX_TOOL_CALLS", 2)
    responses = iter([
        tool_response(("list_allowed_chats", {})),
        tool_response(("list_allowed_chats", {})),
    ])

    async def fake_generate(contents, config):
        return next(responses)

    final_calls = []

    def fake_generate_sync(contents, config):
        final_calls.append(contents)
        return text_response("Итог по данным")

    monkeypatch.setattr(ta, "_generate_with_retry", fake_generate)
    monkeypatch.setattr(ta, "_generate", fake_generate_sync)
    session = FakeSession(
        tools=[make_tool("list_allowed_chats")],
        result=tool_result(data=[]),
    )

    result = await ta._run_agent(session, "вопрос")

    assert result == "Итог по данным"
    assert len(session.calls) == 2
    assert len(final_calls) == 1
    assert "Лимит вызовов инструментов исчерпан" in final_calls[0][-1].parts[0].text


# ============================================================
# ask_telegram_agent: валидация до запуска MCP
# ============================================================


@pytest.mark.parametrize("question", ["", "a", "   ", "x" * 3001])
async def test_ask_telegram_agent_validates_question(question):
    with pytest.raises(ValueError, match="вопрос|Вопрос"):
        await ta.ask_telegram_agent(question)


@pytest.mark.parametrize("value, expected", [
    (None, 30),
    ("40", 40),
    (0, 1),
    (500, 100),
    ("abc", 30),
])
def test_normalize_message_limit(value, expected):
    assert ta._normalize_message_limit(value) == expected


class AsyncContextManager:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *args):
        return False


class FakeAgentSession:
    async def initialize(self):
        pass


async def test_ask_telegram_agent_passes_message_limit_to_mcp_env(monkeypatch):
    captured = []

    def fake_stdio_client(params):
        captured.append(params)
        return AsyncContextManager(("read", "write"))

    monkeypatch.setattr(ta, "stdio_client", fake_stdio_client)
    monkeypatch.setattr(
        ta,
        "ClientSession",
        lambda read, write: AsyncContextManager(FakeAgentSession()),
    )

    async def fake_run_agent(session, question):
        return "ответ"

    monkeypatch.setattr(ta, "_run_agent", fake_run_agent)

    result = await ta.ask_telegram_agent("вопрос", message_limit=45)

    assert result == "ответ"
    assert len(captured) == 1
    assert captured[0].env["TELEGRAM_MESSAGE_LIMIT"] == "45"
