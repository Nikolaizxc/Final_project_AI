
import asyncio
import os
from pathlib import Path

from getpass import getpass
from telethon.errors import SessionPasswordNeededError
from telethon.tl import types as tl_types
from telethon.tl.functions.messages import GetForumTopicsRequest, SearchRequest
from telethon.utils import get_peer_id
from dotenv import load_dotenv
from telethon import TelegramClient

from telegram_client.access import (
    get_allowed_chats,
    get_allowed_topics,
    is_chat_allowed,
    is_topic_allowed,
)


BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")

SESSION_PATH = BASE_DIR / "data" / "telegram_user"

MAX_HISTORY = 100
MAX_SEARCH_RESULTS = 50
SEARCH_LIMIT_PER_CHAT = 20
MAX_FORUM_TOPICS = 200
MAX_TOPIC_SCAN = 500

TELEGRAM_SESSION_LOCK = asyncio.Lock()


def _normalize_topic_id(topic_id):
    """Приводит ID темы к положительному целому числу."""

    if topic_id is None:
        return None

    try:
        value = int(topic_id)
    except (TypeError, ValueError):
        raise ValueError("Некорректный ID темы") from None

    if value <= 0:
        raise ValueError("Некорректный ID темы")

    return value


def _message_topic_id(message):
    """Возвращает ID темы форума для сообщения (None — General)."""

    reply = getattr(message, "reply_to", None)
    if reply is None:
        return None

    if not getattr(reply, "forum_topic", False):
        return None

    top_id = getattr(reply, "reply_to_top_id", None)
    if top_id:
        return int(top_id)

    msg_id = getattr(reply, "reply_to_msg_id", None)
    return int(msg_id) if msg_id else None


def _message_to_dict(message, topic_id=None):
    """Преобразует сообщение Telethon в словарь для агента."""

    item = {
        "message_id": message.id,
        "text": message.message,
        "sender_id": getattr(message, "sender_id", None),
        "date": (
            message.date.isoformat()
            if getattr(message, "date", None) else None
        ),
    }

    if topic_id is not None:
        item["topic_id"] = topic_id

    return item


def _raw_sender_id(message):
    """Достаёт ID отправителя из сырого TL-сообщения."""

    from_id = getattr(message, "from_id", None)
    if from_id is None:
        return None

    try:
        return get_peer_id(from_id)
    except Exception:
        return getattr(from_id, "user_id", None)


class TelegramUserClient:
    """Клиент пользовательского Telegram-аккаунта."""

    def __init__(self):
        self.client = None

    async def authorize(self):
        """Выполняет первичную авторизацию Telegram-аккаунта."""

        api_id = os.getenv("TG_API_ID")
        api_hash = os.getenv("TG_API_HASH")

        if not api_id or not api_hash:
            raise RuntimeError(
                "Не заданы TG_API_ID и TG_API_HASH"
            )

        async with TELEGRAM_SESSION_LOCK:
            if self.client is None:
                self.client = TelegramClient(
                    str(SESSION_PATH),
                    int(api_id),
                    api_hash
                )

            try:
                if not self.client.is_connected():
                    await self.client.connect()

                if await self.client.is_user_authorized():
                    print("Аккаунт уже авторизован!")
                    return

                phone = input("Введи номер телефона: ")

                await self.client.send_code_request(phone)

                code = input("Введи код подтверждения: ")

                try:
                    await self.client.sign_in(
                        phone=phone,
                        code=code
                    )

                except SessionPasswordNeededError:
                    password = getpass(
                        "Введи пароль двухэтапной аутентификации: "
                    )

                    await self.client.sign_in(password=password)

                print("Telegram успешно авторизован!")

            finally:
                await self.disconnect()

    async def connect(self):
        """Подключается к авторизованному аккаунту."""

        api_id = os.getenv("TG_API_ID")
        api_hash = os.getenv("TG_API_HASH")

        if not api_id or not api_hash:
            raise RuntimeError(
                "Не заданы TG_API_ID и TG_API_HASH"
            )

        if self.client is None:
            self.client = TelegramClient(
                str(SESSION_PATH),
                int(api_id),
                api_hash
            )

        if not self.client.is_connected():
            await self.client.connect()

        if not await self.client.is_user_authorized():
            await self.disconnect()
            raise RuntimeError(
                "Telegram-аккаунт не авторизован"
            )

    async def disconnect(self):
        """Закрывает подключение."""

        if self.client and self.client.is_connected():
            await self.client.disconnect()

    async def list_allowed_chats(self):
        """Возвращает разрешённые чаты."""

        return get_allowed_chats()

    async def _collect_topic_history(self, chat_id: int, topic_id: int, limit: int):
        """Читает сообщения конкретной темы форума."""

        items = []

        if topic_id == 1:
            # У General-темы нет top_msg_id, поэтому читаем историю чата
            # и отбрасываем сообщения остальных тем.
            scan_limit = min(
                max(limit * 5, 50),
                MAX_TOPIC_SCAN,
            )

            async for message in self.client.iter_messages(
                int(chat_id),
                limit=scan_limit,
            ):
                if _message_topic_id(message) not in (None, 1):
                    continue

                if message.message:
                    items.append(
                        _message_to_dict(message, topic_id=topic_id)
                    )

                if len(items) >= limit:
                    break

        else:
            async for message in self.client.iter_messages(
                int(chat_id),
                limit=limit,
                reply_to=topic_id,
            ):
                if message.message:
                    items.append(
                        _message_to_dict(message, topic_id=topic_id)
                    )

        items.reverse()
        return items

    async def get_chat_history(
        self,
        chat_id: int,
        limit: int = 30,
        topic_id: int | None = None,
    ):
        """Получает историю разрешённого чата или разрешённой темы."""

        topic_id = _normalize_topic_id(topic_id)

        if topic_id is None:
            if not is_chat_allowed(chat_id):
                raise PermissionError("Чат не разрешён")
        elif not is_topic_allowed(chat_id, topic_id):
            raise PermissionError("Тема не разрешена")

        limit = max(1, min(int(limit), MAX_HISTORY))

        async with TELEGRAM_SESSION_LOCK:
            await self.connect()

            try:
                if topic_id is None:
                    if not is_chat_allowed(chat_id):
                        raise PermissionError("Чат больше не разрешён")
                elif not is_topic_allowed(chat_id, topic_id):
                    raise PermissionError("Тема больше не разрешена")

                if topic_id is not None:
                    return await self._collect_topic_history(
                        chat_id,
                        topic_id,
                        limit,
                    )

                messages = []

                async for message in self.client.iter_messages(
                    int(chat_id),
                    limit=limit
                ):
                    if message.message:
                        messages.append(_message_to_dict(message))

                messages.reverse()
                return messages

            finally:
                await self.disconnect()

    async def _search_topic_raw(
        self,
        chat_id: int,
        topic_id: int,
        query: str,
        limit: int,
    ):
        """Ищет сообщения внутри темы через messages.search(top_msg_id)."""

        peer = await self.client.get_input_entity(int(chat_id))
        is_general = topic_id == 1

        # Для General сервер не умеет фильтровать по top_msg_id,
        # поэтому берём с запасом и фильтруем локально.
        request_limit = (
            min(max(limit * 5, 100), MAX_HISTORY)
            if is_general
            else limit
        )

        request = SearchRequest(
            peer=peer,
            q=query,
            filter=tl_types.InputMessagesFilterEmpty(),
            min_date=None,
            max_date=None,
            offset_id=0,
            add_offset=0,
            limit=request_limit,
            max_id=0,
            min_id=0,
            hash=0,
            top_msg_id=None if is_general else topic_id,
        )

        response = await self.client(request)
        messages = list(getattr(response, "messages", []) or [])

        if is_general:
            messages = [
                message
                for message in messages
                if _message_topic_id(message) in (None, 1)
            ]

        return messages[:limit]

    async def search_allowed_messages(
        self,
        query: str,
        limit: int = 20
    ):
        """Ищет сообщения только в разрешённых чатах и темах."""

        if not query or not query.strip():
            raise ValueError("Поисковый запрос пустой")

        limit = max(1, min(int(limit), MAX_SEARCH_RESULTS))

        chats = get_allowed_chats()
        whole_chat_ids = {int(chat["chat_id"]) for chat in chats}

        # Если чат разрешён целиком, отдельные темы этого чата не нужны.
        topics = [
            topic
            for topic in get_allowed_topics()
            if int(topic["chat_id"]) not in whole_chat_ids
        ]

        if not chats and not topics:
            return []

        targets_count = len(chats) + len(topics)

        async with TELEGRAM_SESSION_LOCK:
            await self.connect()

            results = []
            per_target_limit = (
                limit
                if targets_count == 1
                else min(limit, SEARCH_LIMIT_PER_CHAT)
            )

            try:
                for chat in chats:
                    chat_id = int(chat["chat_id"])

                    # Повторная проверка перед чтением
                    if not is_chat_allowed(chat_id):
                        continue

                    async for message in self.client.iter_messages(
                        chat_id,
                        search=query.strip(),
                        limit=per_target_limit
                    ):
                        if not message.message:
                            continue

                        results.append({
                            "chat_id": chat_id,
                            "chat_title": chat["title"],
                            "message_id": message.id,
                            "text": message.message,
                            "sender_id": message.sender_id,
                            "date": (
                                message.date.isoformat()
                                if message.date else None
                            )
                        })

                for topic in topics:
                    chat_id = int(topic["chat_id"])
                    topic_id = int(topic["topic_id"])

                    if not is_topic_allowed(chat_id, topic_id):
                        continue

                    raw_messages = await self._search_topic_raw(
                        chat_id,
                        topic_id,
                        query.strip(),
                        per_target_limit,
                    )

                    for message in raw_messages:
                        text = getattr(message, "message", None)
                        if not text:
                            continue

                        date = getattr(message, "date", None)

                        results.append({
                            "chat_id": chat_id,
                            "chat_title": topic["chat_title"],
                            "topic_id": topic_id,
                            "topic_title": topic["title"],
                            "message_id": message.id,
                            "text": text,
                            "sender_id": _raw_sender_id(message),
                            "date": (
                                date.isoformat()
                                if date else None
                            ),
                        })

                results.sort(
                    key=lambda item: item["date"] or "",
                    reverse=True
                )

                return results[:limit]

            finally:
                await self.disconnect()

    async def list_forum_topics(self, chat_id: int, limit: int = 100):
        """Получает список тем форума Telegram."""

        chat_id = int(chat_id)
        limit = max(1, min(int(limit), MAX_FORUM_TOPICS))

        async with TELEGRAM_SESSION_LOCK:
            await self.connect()

            try:
                peer = await self.client.get_input_entity(chat_id)
                topics = []
                seen = set()

                offset_date = None
                offset_id = 0
                offset_topic = 0

                while len(topics) < limit:
                    remaining = limit - len(topics)
                    response = await self.client(
                        GetForumTopicsRequest(
                            peer=peer,
                            q=None,
                            offset_date=offset_date,
                            offset_id=offset_id,
                            offset_topic=offset_topic,
                            limit=min(100, remaining),
                        )
                    )

                    raw_topics = list(
                        getattr(response, "topics", []) or []
                    )
                    response_messages = list(
                        getattr(response, "messages", []) or []
                    )

                    added = 0
                    last_raw = None

                    for raw_topic in raw_topics:
                        if not hasattr(raw_topic, "title"):
                            continue

                        topic_id = getattr(raw_topic, "id", None)
                        if topic_id is None:
                            continue

                        topic_id = int(topic_id)
                        if topic_id in seen:
                            continue

                        seen.add(topic_id)
                        title = (raw_topic.title or "").strip()

                        topics.append({
                            "topic_id": topic_id,
                            "title": title or (
                                "General" if topic_id == 1
                                else "Без названия"
                            ),
                            "closed": bool(
                                getattr(raw_topic, "closed", False)
                            ),
                            "pinned": bool(
                                getattr(raw_topic, "pinned", False)
                            ),
                            "is_general": topic_id == 1,
                        })
                        added += 1
                        last_raw = raw_topic

                        if len(topics) >= limit:
                            break

                    if not raw_topics or added == 0 or len(topics) >= limit:
                        break

                    total = getattr(response, "count", 0) or 0
                    if total and len(topics) >= total:
                        break

                    top_message_id = getattr(last_raw, "top_message", None)
                    top_message = next(
                        (
                            message
                            for message in response_messages
                            if getattr(message, "id", None) == top_message_id
                        ),
                        None,
                    )

                    offset_topic = int(last_raw.id)
                    offset_id = (
                        int(getattr(top_message, "id", 0) or 0)
                        or int(top_message_id or 0)
                    )
                    offset_date = (
                        getattr(top_message, "date", None)
                        or getattr(last_raw, "date", None)
                    )

                    if not offset_id and not offset_date:
                        break

                return topics

            finally:
                await self.disconnect()

    async def list_dialogs(self, limit: int = 100):
        """Получает список диалогов Telegram без сохранения истории."""

        limit = max(1, min(int(limit), 100))

        async with TELEGRAM_SESSION_LOCK:
            await self.connect()

            try:
                dialogs = []

                async for dialog in self.client.iter_dialogs(limit=limit):
                    entity = dialog.entity

                    if not (dialog.is_user or dialog.is_group or dialog.is_channel):
                        continue

                    dialogs.append({
                        "chat_id": dialog.id,
                        "title": dialog.name or "Без названия",
                        "type": (
                            "user" if dialog.is_user
                            else "group" if dialog.is_group
                            else "channel"
                        ),
                        "is_group": dialog.is_group,
                        "is_channel": dialog.is_channel,
                        "is_forum": bool(
                            getattr(entity, "forum", False)
                        ),
                    })

                return dialogs

            finally:
                await self.disconnect()
