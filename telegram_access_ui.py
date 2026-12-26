
import os
import asyncio

from dotenv import load_dotenv
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
import re
from telethon.utils import get_display_name
from telegram.ext import (
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
)

from telegram_client.client import (
    TELEGRAM_SESSION_LOCK,
    TelegramUserClient,
)
from telegram_client.access import (
    get_allowed_chats,
    allow_chat,
    revoke_chat,
)


load_dotenv()

OWNER_ID = int(os.getenv("TG_AGENT_OWNER_ID", "0"))
PAGE_SIZE = 8

DIALOGS_KEY = "telegram_access_dialogs"


async def add_chat_by_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        await update.message.reply_text("У вас нет доступа к этой команде.")
        return

    if not context.args:
        await update.message.reply_text(
            "Укажите username чата.\n\n"
            "Примеры:\n"
            "/telegram_add @username\n"
            "/telegram_add username\n"
            "/telegram_add https://t.me/username"
        )
        return

    username = context.args[0].strip()

    # Убираем @ и обрабатываем публичную ссылку
    username = username.removeprefix("@")

    if "t.me/" in username:
        username = username.split("t.me/", 1)[1].strip("/")

    # Не принимаем приватные invite-ссылки и дополнительные параметры
    username = username.split("?", 1)[0]

    if not re.fullmatch(r"[a-zA-Z0-9_]{5,32}", username):
        await update.message.reply_text(
            "Некорректный username.\n"
            "Используйте формат @username или https://t.me/username."
        )
        return

    telegram = TelegramUserClient()

    try:
        async with TELEGRAM_SESSION_LOCK:
            await telegram.connect()

            try:
                # Получаем Telegram-сущность по username
                entity = await telegram.client.get_entity(username)
            finally:
                await telegram.disconnect()

        title = get_display_name(entity) or username
        chat_id = entity.id

        # Сохраняем только ID и название, не историю переписки
        await asyncio.to_thread(allow_chat, chat_id, title)

        await update.message.reply_text(
            "✅ Чат добавлен в разрешённые!\n\n"
            f"Название: {title}\n"
            f"Username: @{username}\n"
            f"ID: {chat_id}\n\n"
            "Теперь агент сможет искать сообщения в этом чате."
        )

    except ValueError as error:
        await update.message.reply_text(f"Ошибка: {error}")

    except Exception as error:
        await update.message.reply_text(
            "Не удалось добавить чат.\n"
            f"Причина: {type(error).__name__}: {error}"
        )

def is_owner(update: Update) -> bool:
    return (
        OWNER_ID != 0
        and update.effective_user is not None
        and update.effective_user.id == OWNER_ID
    )


def build_keyboard(dialogs: list, page: int):
    start = page * PAGE_SIZE
    end = start + PAGE_SIZE

    page_dialogs = dialogs[start:end]

    allowed = {
        chat["chat_id"]
        for chat in get_allowed_chats()
    }

    keyboard = []

    for index, dialog in enumerate(
        page_dialogs,
        start=start
    ):
        chat_id = dialog["chat_id"]
        title = dialog["title"]

        selected = chat_id in allowed
        marker = "☑" if selected else "☐"

        label = f"{marker} {title}"

        if len(label) > 55:
            label = label[:52] + "..."

        keyboard.append([
            InlineKeyboardButton(
                label,
                callback_data=f"tgaccess:toggle:{index}:{page}"
            )
        ])

    navigation = []

    if page > 0:
        navigation.append(
            InlineKeyboardButton(
                "⬅️ Назад",
                callback_data=f"tgaccess:page:{page - 1}"
            )
        )

    if end < len(dialogs):
        navigation.append(
            InlineKeyboardButton(
                "Вперёд ➡️",
                callback_data=f"tgaccess:page:{page + 1}"
            )
        )

    if navigation:
        keyboard.append(navigation)

    selected_count = len(allowed)

    keyboard.append([
        InlineKeyboardButton(
            f"Разрешено: {selected_count}",
            callback_data="tgaccess:allowed:0"
        )
    ])
    keyboard.append([
        InlineKeyboardButton(
            "✅ Готово",
            callback_data="tgaccess:finish"
        )
    ])
    return InlineKeyboardMarkup(keyboard)


def build_allowed_keyboard(
    allowed: list,
    page: int,
    can_go_back: bool = True
):
    start = page * PAGE_SIZE
    end = start + PAGE_SIZE

    page_chats = allowed[start:end]
    keyboard = []

    for chat in page_chats:
        chat_id = chat["chat_id"]
        title = chat["title"]

        label = f"❌ {title}"

        if len(label) > 55:
            label = label[:52] + "..."

        keyboard.append([
            InlineKeyboardButton(
                label,
                callback_data=f"tgaccess:revoke:{chat_id}:{page}"
            )
        ])

    navigation = []

    if page > 0:
        navigation.append(
            InlineKeyboardButton(
                "⬅️ Назад",
                callback_data=f"tgaccess:allowed:{page - 1}"
            )
        )

    if end < len(allowed):
        navigation.append(
            InlineKeyboardButton(
                "Вперёд ➡️",
                callback_data=f"tgaccess:allowed:{page + 1}"
            )
        )

    if navigation:
        keyboard.append(navigation)

    if can_go_back:
        keyboard.append([
            InlineKeyboardButton(
                "⬅️ К списку чатов",
                callback_data="tgaccess:page:0"
            )
        ])

    keyboard.append([
        InlineKeyboardButton(
            "✅ Готово",
            callback_data="tgaccess:finish"
        )
    ])

    return InlineKeyboardMarkup(keyboard)


def build_allowed_text(allowed: list, page: int) -> str:
    total_pages = max(
        1,
        (len(allowed) + PAGE_SIZE - 1) // PAGE_SIZE
    )

    if not allowed:
        return (
            "🔐 Разрешённые Telegram-чаты\n\n"
            "Разрешённых чатов пока нет.\n\n"
            "Вернись к списку чатов и отметь нужные."
        )

    return (
        "🔐 Разрешённые Telegram-чаты\n\n"
        "Нажми на чат, чтобы запретить агенту "
        "читать его историю.\n\n"
        f"Страница: {page + 1}/{total_pages}\n"
        f"Всего разрешено: {len(allowed)}"
    )


async def edit_allowed_page(
    query,
    page: int,
    can_go_back: bool = True
):
    allowed = await asyncio.to_thread(get_allowed_chats)

    total_pages = max(
        1,
        (len(allowed) + PAGE_SIZE - 1) // PAGE_SIZE
    )
    page = max(0, min(page, total_pages - 1))

    await query.edit_message_text(
        build_allowed_text(allowed, page),
        reply_markup=build_allowed_keyboard(
            allowed,
            page,
            can_go_back=can_go_back
        )
    )


def build_text(dialogs: list, page: int) -> str:
    total_pages = max(
        1,
        (len(dialogs) + PAGE_SIZE - 1) // PAGE_SIZE
    )

    return (
        "🔐 Управление доступом Telegram\n\n"
        "Нажимай на чаты, чтобы разрешить или "
        "запретить агенту читать их историю.\n\n"
        f"Страница: {page + 1}/{total_pages}\n"
        "☑ — доступ разрешён\n"
        "☐ — доступ запрещён"
    )


async def show_dialogs(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    if not is_owner(update):
        await update.effective_message.reply_text(
            "У тебя нет доступа к этой функции."
        )
        return

    status = await update.effective_message.reply_text(
        "Получаю список Telegram-диалогов..."
    )

    telegram = TelegramUserClient()

    try:
        dialogs = await telegram.list_dialogs(limit=100)

        allowed_ids = {
            chat["chat_id"]
            for chat in get_allowed_chats()
        }

        # Разрешённые чаты показываем первыми, остальные — в исходном порядке.
        dialogs = sorted(
            dialogs,
            key=lambda dialog: dialog["chat_id"] not in allowed_ids
        )

        context.user_data[DIALOGS_KEY] = dialogs

        if not dialogs:
            await status.edit_text(
                "Telegram-диалоги не найдены."
            )
            return

        page = 0

        await status.edit_text(
            build_text(dialogs, page),
            reply_markup=build_keyboard(dialogs, page)
        )

    except Exception as error:
        await status.edit_text(
            f"Не удалось получить диалоги: "
            f"{type(error).__name__}"
        )

    finally:
        await telegram.disconnect()


async def handle_access_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query

    if not is_owner(update):
        await query.answer(
            "Нет доступа",
            show_alert=True
        )
        return

    dialogs = context.user_data.get(DIALOGS_KEY)

    data = query.data.split(":")
    action = data[1] if len(data) > 1 else ""

    if action == "allowed":
        page = int(data[2]) if len(data) > 2 else 0
        await query.answer()
        await edit_allowed_page(
            query,
            page,
            can_go_back=dialogs is not None
        )
        return

    if action == "revoke":
        chat_id = int(data[2])
        page = int(data[3]) if len(data) > 3 else 0

        allowed = await asyncio.to_thread(get_allowed_chats)
        title = next(
            (
                chat["title"]
                for chat in allowed
                if chat["chat_id"] == chat_id
            ),
            str(chat_id)
        )

        revoked = await asyncio.to_thread(revoke_chat, chat_id)

        if revoked:
            message = f"Доступ отозван: {title}"
        else:
            message = "Чат уже не в списке разрешённых"

        await query.answer(message)
        await edit_allowed_page(
            query,
            page,
            can_go_back=dialogs is not None
        )
        return

    if dialogs is None:
        await query.answer(
            "Список устарел. Выполни /telegram_chats",
            show_alert=True
        )
        return

    if action == "toggle":
        index = int(data[2])
        page = int(data[3])

        if index < 0 or index >= len(dialogs):
            await query.answer("Диалог не найден")
            return

        dialog = dialogs[index]
        chat_id = dialog["chat_id"]
        title = dialog["title"]

        allowed = {
            chat["chat_id"]
            for chat in get_allowed_chats()
        }

        if chat_id in allowed:
            await asyncio.to_thread(revoke_chat, chat_id)
            message = f"Доступ отозван: {title}"
        else:
            await asyncio.to_thread(
                allow_chat,
                chat_id,
                title
            )
            message = f"Доступ разрешён: {title}"

        await query.answer(message)

    elif action == "page":
        page = int(data[2])
        await query.answer()

    elif action == "refresh":
        page = 0
        await query.answer()
    elif action == "finish":
        allowed = get_allowed_chats()

        await query.answer("Настройки сохранены")

        await query.edit_message_text(
            "✅ Настройки доступа сохранены.\n\n"
            f"Разрешённых чатов: {len(allowed)}\n\n"
            "Изменить настройки можно командой "
            "/telegram_chats"
        )
        return
    else:
        return

    total_pages = max(
        1,
        (len(dialogs) + PAGE_SIZE - 1) // PAGE_SIZE
    )

    page = max(0, min(page, total_pages - 1))

    await query.edit_message_text(
        build_text(dialogs, page),
        reply_markup=build_keyboard(dialogs, page)
    )


def build_telegram_access_handlers():
    return [
        CommandHandler(
            "telegram_chats",
            show_dialogs
        ),
        CommandHandler(
            "telegram_add",
            add_chat_by_link
        ),
        CallbackQueryHandler(
            handle_access_callback,
            pattern=r"^tgaccess:"
        )
    ]