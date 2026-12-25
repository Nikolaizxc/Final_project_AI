
import asyncio
import os
from pathlib import Path

from getpass import getpass
from telethon.errors import SessionPasswordNeededError
from dotenv import load_dotenv
from telethon import TelegramClient

from telegram_client.access import (
    get_allowed_chats,
    is_chat_allowed
)


BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")

SESSION_PATH = BASE_DIR / "data" / "telegram_user"

MAX_HISTORY = 100
MAX_SEARCH_RESULTS = 50
SEARCH_LIMIT_PER_CHAT = 20

TELEGRAM_SESSION_LOCK = asyncio.Lock()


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

    async def get_chat_history(
        self,
        chat_id: int,
        limit: int = 30
    ):
        """Получает историю разрешённого чата."""

        if not is_chat_allowed(chat_id):
            raise PermissionError("Чат не разрешён")

        limit = max(1, min(int(limit), MAX_HISTORY))

        async with TELEGRAM_SESSION_LOCK:
            await self.connect()

            try:
                if not is_chat_allowed(chat_id):
                    raise PermissionError("Чат больше не разрешён")

                messages = []

                async for message in self.client.iter_messages(
                    int(chat_id),
                    limit=limit
                ):
                    if message.message:
                        messages.append({
                            "message_id": message.id,
                            "text": message.message,
                            "sender_id": message.sender_id,
                            "date": (
                                message.date.isoformat()
                                if message.date else None
                            )
                        })

                messages.reverse()
                return messages

            finally:
                await self.disconnect()

    async def search_allowed_messages(
        self,
        query: str,
        limit: int = 20
    ):
        """Ищет сообщения только в разрешённых чатах."""

        if not query or not query.strip():
            raise ValueError("Поисковый запрос пустой")

        limit = max(1, min(int(limit), MAX_SEARCH_RESULTS))

        chats = get_allowed_chats()

        if not chats:
            return []

        async with TELEGRAM_SESSION_LOCK:
            await self.connect()

            results = []
            per_chat_limit = (
                limit
                if len(chats) == 1
                else min(limit, SEARCH_LIMIT_PER_CHAT)
            )

            try:
                for chat in chats:
                    chat_id = chat["chat_id"]

                    # Повторная проверка перед чтением
                    if not is_chat_allowed(chat_id):
                        continue

                    async for message in self.client.iter_messages(
                        chat_id,
                        search=query.strip(),
                        limit=per_chat_limit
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

                results.sort(
                    key=lambda item: item["date"] or "",
                    reverse=True
                )

                return results[:limit]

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
                        "is_channel": dialog.is_channel
                    })

                return dialogs

            finally:
                await self.disconnect()
