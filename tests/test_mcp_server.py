import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import mcp_server.server as server


BASE_DIR = Path(__file__).resolve().parents[1]


def _tool_json(result):
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        return structured
    return json.loads(result.content[0].text)


def _tool_json_list(result):
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        return structured if isinstance(structured, list) else [structured]
    items = []
    for item in result.content:
        value = json.loads(item.text)
        if isinstance(value, list):
            items.extend(value)
        else:
            items.append(value)
    return items


def test_get_status_reports_online():
    result = server.get_status()

    assert result["server"] == "online"
    assert isinstance(result["telegram_authorization_required"], bool)


def test_allowed_chats_and_access_tools_use_access_db(access_db):
    access_db.allow_chat(10, "Учёба")
    access_db.allow_chat(20, "Друзья")
    access_db.allow_topic(30, 42, "вопросы", "Форум")

    chats = server.list_allowed_chats()
    ids = {chat["chat_id"] for chat in chats}

    assert ids == {10, 20}
    assert server.check_chat_access(10) == {"chat_id": 10, "allowed": True}
    assert server.check_chat_access(999) == {"chat_id": 999, "allowed": False}

    topics = server.list_allowed_topics()
    assert len(topics) == 1
    assert topics[0]["chat_id"] == 30
    assert topics[0]["topic_id"] == 42
    assert topics[0]["title"] == "вопросы"
    assert server.check_chat_access(30) == {
        "chat_id": 30,
        "allowed": False,
    }
    assert server.check_chat_access(30, topic_id=42) == {
        "chat_id": 30,
        "topic_id": 42,
        "allowed": True,
    }
    assert server.check_chat_access(30, topic_id=43) == {
        "chat_id": 30,
        "topic_id": 43,
        "allowed": False,
    }


async def test_get_chat_history_delegates_to_telegram_client(monkeypatch):
    fake_telegram = SimpleNamespace(
        get_chat_history=AsyncMock(return_value=[{"message_id": 1, "text": "hi"}])
    )
    monkeypatch.setattr(server, "telegram", fake_telegram)

    result = await server.get_chat_history(chat_id=10, limit=5)

    fake_telegram.get_chat_history.assert_awaited_once_with(10, 5)
    assert result == [{"message_id": 1, "text": "hi"}]


async def test_get_chat_history_respects_configured_limit(monkeypatch):
    monkeypatch.setenv("TELEGRAM_MESSAGE_LIMIT", "4")
    fake_telegram = SimpleNamespace(
        get_chat_history=AsyncMock(return_value=[])
    )
    monkeypatch.setattr(server, "telegram", fake_telegram)

    await server.get_chat_history(chat_id=10, limit=100)

    fake_telegram.get_chat_history.assert_awaited_once_with(10, 4)


async def test_get_chat_history_falls_back_for_invalid_limit(monkeypatch):
    monkeypatch.setenv("TELEGRAM_MESSAGE_LIMIT", "not-a-number")
    fake_telegram = SimpleNamespace(
        get_chat_history=AsyncMock(return_value=[])
    )
    monkeypatch.setattr(server, "telegram", fake_telegram)

    await server.get_chat_history(chat_id=10, limit=500)

    fake_telegram.get_chat_history.assert_awaited_once_with(
        10,
        server.DEFAULT_MESSAGE_LIMIT,
    )


async def test_get_chat_history_with_topic_delegates_topic_id(monkeypatch):
    monkeypatch.setenv("TELEGRAM_MESSAGE_LIMIT", "50")
    fake_telegram = SimpleNamespace(
        get_chat_history=AsyncMock(return_value=[])
    )
    monkeypatch.setattr(server, "telegram", fake_telegram)

    await server.get_chat_history(chat_id=10, limit=500, topic_id=42)

    fake_telegram.get_chat_history.assert_awaited_once_with(
        10,
        50,
        topic_id=42,
    )


async def test_search_allowed_messages_delegates_to_telegram_client(monkeypatch):
    fake_telegram = SimpleNamespace(
        search_allowed_messages=AsyncMock(return_value=[{"message_id": 2, "text": "test"}])
    )
    monkeypatch.setattr(server, "telegram", fake_telegram)

    result = await server.search_allowed_messages(query="test", limit=7)

    fake_telegram.search_allowed_messages.assert_awaited_once_with("test", 7)
    assert result == [{"message_id": 2, "text": "test"}]


async def test_search_allowed_messages_respects_configured_limit(monkeypatch):
    monkeypatch.setenv("TELEGRAM_MESSAGE_LIMIT", "3")
    fake_telegram = SimpleNamespace(
        search_allowed_messages=AsyncMock(return_value=[])
    )
    monkeypatch.setattr(server, "telegram", fake_telegram)

    await server.search_allowed_messages(query="test", limit=50)

    fake_telegram.search_allowed_messages.assert_awaited_once_with("test", 3)


def test_configured_message_limit_clamps_value(monkeypatch):
    monkeypatch.setenv("TELEGRAM_MESSAGE_LIMIT", "0")
    assert server._configured_message_limit() == 1

    monkeypatch.setenv("TELEGRAM_MESSAGE_LIMIT", "999")
    assert server._configured_message_limit() == 100

    monkeypatch.delenv("TELEGRAM_MESSAGE_LIMIT", raising=False)
    assert server._configured_message_limit() == 30


async def test_mcp_tools_registered():
    tools = await server.mcp.list_tools()
    names = {tool.name for tool in tools}

    assert names == {
        "get_status",
        "list_allowed_chats",
        "list_allowed_topics",
        "check_chat_access",
        "get_chat_history",
        "search_allowed_messages",
    }


async def test_stdio_server_lists_tools_and_answers_basic_calls():
    params = StdioServerParameters(
        command=sys.executable,
        args=["-B", str(BASE_DIR / "mcp_server" / "server.py")],
        env=os.environ.copy(),
    )

    async def scenario():
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init = await session.initialize()
                tools = await session.list_tools()
                status = await session.call_tool("get_status", arguments={})
                chats = await session.call_tool("list_allowed_chats", arguments={})
                topics = await session.call_tool("list_allowed_topics", arguments={})
                access = await session.call_tool(
                    "check_chat_access",
                    arguments={"chat_id": 1},
                )

                return init, tools, status, chats, topics, access

    init, tools, status, chats, topics, access = await asyncio.wait_for(
        scenario(),
        timeout=40,
    )

    assert init.server_info.name
    assert {tool.name for tool in tools.tools} == {
        "get_status",
        "list_allowed_chats",
        "list_allowed_topics",
        "check_chat_access",
        "get_chat_history",
        "search_allowed_messages",
    }
    assert status.is_error is False
    assert _tool_json(status)["server"] == "online"
    assert chats.is_error is False
    assert isinstance(_tool_json_list(chats), list)
    assert topics.is_error is False
    assert isinstance(_tool_json_list(topics), list)
    assert access.is_error is False
    assert _tool_json(access)["chat_id"] == 1
    assert isinstance(_tool_json(access)["allowed"], bool)
