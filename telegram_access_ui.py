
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
    get_allowed_topics,
    allow_chat,
    allow_topic,
    revoke_chat,
    revoke_topic,
    is_chat_allowed,
    is_topic_allowed,
)


load_dotenv()

OWNER_ID = int(os.getenv("TG_AGENT_OWNER_ID", "0"))
PAGE_SIZE = 8

DIALOGS_KEY = "telegram_access_dialogs"
TOPIC_VIEW_KEY = "telegram_access_topic_view"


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


def _combined_allowed_items(chats=None, topics=None):
    """Объединяет разрешённые чаты и темы в один список для экрана."""

    if chats is None:
        chats = get_allowed_chats()
    if topics is None:
        topics = get_allowed_topics()

    items = []

    for chat in chats:
        items.append({
            **chat,
            "kind": "chat",
            "display_title": chat["title"],
        })

    for topic in topics:
        items.append({
            **topic,
            "kind": "topic",
            "display_title": (
                f"{topic['chat_title']} › {topic['title']}"
            ),
        })

    return items


def _accessible_chat_count(chats, topics=None):
    """Считает уникальные чаты, к которым есть доступ (целиком или по темам)."""

    chat_ids = {int(chat["chat_id"]) for chat in chats}

    if topics:
        chat_ids.update(int(topic["chat_id"]) for topic in topics)

    return len(chat_ids)


def build_keyboard(dialogs: list, page: int):
    start = page * PAGE_SIZE
    end = start + PAGE_SIZE

    page_dialogs = dialogs[start:end]

    allowed = {
        chat["chat_id"]
        for chat in get_allowed_chats()
    }
    allowed_topics = get_allowed_topics()
    topic_chats = {
        int(topic["chat_id"])
        for topic in allowed_topics
    }

    keyboard = []

    for index, dialog in enumerate(
        page_dialogs,
        start=start
    ):
        chat_id = dialog["chat_id"]
        title = dialog["title"]

        if chat_id in allowed:
            marker = "☑"
        elif chat_id in topic_chats:
            marker = "◐"
        else:
            marker = "☐"

        label = f"{marker} {title}"

        if len(label) > 55:
            label = label[:52] + "..."

        if dialog.get("is_forum", False):
            callback_data = f"tgaccess:topics:{index}:{page}"
        else:
            callback_data = f"tgaccess:toggle:{index}:{page}"

        keyboard.append([
            InlineKeyboardButton(
                label,
                callback_data=callback_data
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

    selected_count = len(allowed | topic_chats)

    keyboard.append([
        InlineKeyboardButton(
            f"Чатов с доступом: {selected_count}",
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

    page_items = allowed[start:end]
    keyboard = []

    for item in page_items:
        chat_id = item["chat_id"]
        title = item.get("display_title") or item["title"]

        label = f"❌ {title}"

        if len(label) > 55:
            label = label[:52] + "..."

        if item.get("kind", "chat") == "topic":
            callback_data = (
                f"tgaccess:revoke_topic:"
                f"{chat_id}:{item['topic_id']}:{page}"
            )
        else:
            callback_data = f"tgaccess:revoke:{chat_id}:{page}"

        keyboard.append([
            InlineKeyboardButton(
                label,
                callback_data=callback_data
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

    accessible_chats = len({int(item["chat_id"]) for item in allowed})
    topics_count = sum(
        1
        for item in allowed
        if item.get("kind") == "topic"
    )

    text = (
        "🔐 Разрешённые Telegram-чаты\n\n"
        "Нажми на чат или тему, чтобы запретить агенту "
        "читать их историю.\n\n"
        f"Страница: {page + 1}/{total_pages}\n"
        f"Разрешённых чатов: {accessible_chats}"
    )

    if topics_count:
        text += f"\nРазрешённых тем: {topics_count}"

    return text


async def edit_allowed_page(
    query,
    page: int,
    can_go_back: bool = True
):
    chats = await asyncio.to_thread(get_allowed_chats)
    topics = await asyncio.to_thread(get_allowed_topics)
    allowed = _combined_allowed_items(chats, topics)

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


def build_topics_text(view: dict, page: int) -> str:
    topics = view.get("topics", [])
    title = view["title"]
    chat_id = view["chat_id"]

    total_pages = max(
        1,
        (len(topics) + PAGE_SIZE - 1) // PAGE_SIZE
    )

    chat_allowed = is_chat_allowed(chat_id)

    if not topics:
        return (
            f"🧵 Темы форума «{title}»\n\n"
            "Темы не найдены.\n\n"
            "Можно разрешить весь чат целиком кнопкой ниже."
        )

    if chat_allowed:
        status = (
            "Сейчас разрешён весь чат целиком — доступны все темы.\n"
            "Чтобы выбрать только отдельные темы, нажми "
            "«❌ Запретить весь чат»."
        )
    else:
        allowed_count = sum(
            1
            for topic in topics
            if is_topic_allowed(chat_id, topic["topic_id"])
        )
        status = (
            "Нажимай на темы, чтобы разрешить или запретить "
            "агенту читать их сообщения.\n"
            f"Разрешено тем: {allowed_count} из {len(topics)}"
        )

    return (
        f"🧵 Темы форума «{title}»\n\n"
        f"{status}\n\n"
        f"Страница: {page + 1}/{total_pages}\n"
        "☑ — доступ разрешён\n"
        "☐ — доступ запрещён"
    )


def build_topics_keyboard(view: dict, page: int):
    topics = view.get("topics", [])
    chat_id = view["chat_id"]
    dialog_page = view.get("dialog_page", 0)

    start = page * PAGE_SIZE
    end = start + PAGE_SIZE
    page_topics = topics[start:end]

    chat_allowed = is_chat_allowed(chat_id)

    keyboard = []

    for topic in page_topics:
        topic_id = topic["topic_id"]
        title = topic["title"]

        selected = (
            chat_allowed
            or is_topic_allowed(chat_id, topic_id)
        )
        marker = "☑" if selected else "☐"
        label = f"{marker} {title}"

        if len(label) > 55:
            label = label[:52] + "..."

        keyboard.append([
            InlineKeyboardButton(
                label,
                callback_data=f"tgaccess:topic_toggle:{topic_id}:{page}"
            )
        ])

    navigation = []

    if page > 0:
        navigation.append(
            InlineKeyboardButton(
                "⬅️ Назад",
                callback_data=f"tgaccess:topic_page:{page - 1}"
            )
        )

    if end < len(topics):
        navigation.append(
            InlineKeyboardButton(
                "Вперёд ➡️",
                callback_data=f"tgaccess:topic_page:{page + 1}"
            )
        )

    if navigation:
        keyboard.append(navigation)

    if chat_allowed:
        chat_label = "❌ Запретить весь чат"
    else:
        chat_label = "✅ Разрешить весь чат"

    keyboard.append([
        InlineKeyboardButton(
            chat_label,
            callback_data=f"tgaccess:topic_chat:{page}"
        )
    ])
    keyboard.append([
        InlineKeyboardButton(
            "⬅️ К списку чатов",
            callback_data=f"tgaccess:page:{dialog_page}"
        )
    ])
    keyboard.append([
        InlineKeyboardButton(
            "✅ Готово",
            callback_data="tgaccess:finish"
        )
    ])

    return InlineKeyboardMarkup(keyboard)


async def edit_topics_page(query, context, page: int):
    view = context.user_data.get(TOPIC_VIEW_KEY)

    if view is None:
        await query.answer(
            "Список тем устарел. Выполни /telegram_chats",
            show_alert=True
        )
        return

    total_pages = max(
        1,
        (len(view.get("topics", [])) + PAGE_SIZE - 1) // PAGE_SIZE
    )
    page = max(0, min(page, total_pages - 1))

    await query.edit_message_text(
        build_topics_text(view, page),
        reply_markup=build_topics_keyboard(view, page)
    )


def build_text(dialogs: list, page: int) -> str:
    total_pages = max(
        1,
        (len(dialogs) + PAGE_SIZE - 1) // PAGE_SIZE
    )

    return (
        "🔐 Управление доступом Telegram\n\n"
        "Нажимай на чаты, чтобы разрешить или "
        "запретить агенту читать их историю.\n"
        "У форумов сначала откроется выбор тем.\n\n"
        f"Страница: {page + 1}/{total_pages}\n"
        "☑ — доступ разрешён\n"
        "◐ — доступ к отдельным темам\n"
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

        allowed_chats = await asyncio.to_thread(get_allowed_chats)
        allowed_topics = await asyncio.to_thread(get_allowed_topics)

        allowed_ids = {
            chat["chat_id"]
            for chat in allowed_chats
        } | {
            int(topic["chat_id"])
            for topic in allowed_topics
        }

        context.user_data.pop(TOPIC_VIEW_KEY, None)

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

    if action == "revoke_topic":
        chat_id = int(data[2])
        topic_id = int(data[3])
        page = int(data[4]) if len(data) > 4 else 0

        allowed_topics = await asyncio.to_thread(get_allowed_topics)
        topic = next(
            (
                item
                for item in allowed_topics
                if (
                    int(item["chat_id"]) == chat_id
                    and int(item["topic_id"]) == topic_id
                )
            ),
            None
        )
        title = (
            f"{topic['chat_title']} › {topic['title']}"
            if topic else str(topic_id)
        )

        revoked = await asyncio.to_thread(
            revoke_topic,
            chat_id,
            topic_id,
        )

        if revoked:
            message = f"Доступ к теме отозван: {title}"
        else:
            message = "Тема уже не в списке разрешённых"

        await query.answer(message)
        await edit_allowed_page(
            query,
            page,
            can_go_back=dialogs is not None
        )
        return

    if action == "finish":
        allowed_chats = await asyncio.to_thread(get_allowed_chats)
        allowed_topics = await asyncio.to_thread(get_allowed_topics)
        accessible_chats = _accessible_chat_count(
            allowed_chats,
            allowed_topics,
        )

        await query.answer("Настройки сохранены")

        text = (
            "✅ Настройки доступа сохранены.\n\n"
            f"Разрешённых чатов: {accessible_chats}\n"
        )
        if allowed_topics:
            text += f"Разрешённых тем: {len(allowed_topics)}\n"

        text += (
            "\nИзменить настройки можно командой "
            "/telegram_chats"
        )

        await query.edit_message_text(text)
        return

    if action == "topics":
        if dialogs is None:
            await query.answer(
                "Список устарел. Выполни /telegram_chats",
                show_alert=True
            )
            return

        index = int(data[2])
        page = int(data[3]) if len(data) > 3 else 0

        if index < 0 or index >= len(dialogs):
            await query.answer("Диалог не найден")
            return

        dialog = dialogs[index]
        chat_id = dialog["chat_id"]
        title = dialog["title"]

        telegram = TelegramUserClient()

        try:
            topics = await telegram.list_forum_topics(chat_id)
        except Exception as error:
            await query.answer(
                "Не удалось получить темы форума: "
                f"{type(error).__name__}",
                show_alert=True
            )
            return
        finally:
            await telegram.disconnect()

        context.user_data[TOPIC_VIEW_KEY] = {
            "chat_id": chat_id,
            "title": title,
            "dialog_page": page,
            "topics": topics,
        }

        await query.answer()
        await edit_topics_page(query, context, 0)
        return

    if action in {"topic_page", "topic_toggle", "topic_chat"}:
        view = context.user_data.get(TOPIC_VIEW_KEY)

        if view is None:
            await query.answer(
                "Список тем устарел. Выполни /telegram_chats",
                show_alert=True
            )
            return

        chat_id = int(view["chat_id"])
        title = view["title"]
        topics = view.get("topics", [])

        if action == "topic_page":
            page = int(data[2]) if len(data) > 2 else 0
            await query.answer()
            await edit_topics_page(query, context, page)
            return

        if action == "topic_chat":
            page = int(data[2]) if len(data) > 2 else 0

            if await asyncio.to_thread(is_chat_allowed, chat_id):
                await asyncio.to_thread(revoke_chat, chat_id)
                message = f"Доступ ко всему чату отозван: {title}"
            else:
                await asyncio.to_thread(allow_chat, chat_id, title)
                message = f"Доступ ко всему чату разрешён: {title}"

            await query.answer(message)
            await edit_topics_page(query, context, page)
            return

        # topic_toggle
        topic_id = int(data[2])
        page = int(data[3]) if len(data) > 3 else 0

        topic = next(
            (
                item
                for item in topics
                if int(item["topic_id"]) == topic_id
            ),
            None
        )

        if topic is None:
            await query.answer("Тема не найдена")
            return

        if await asyncio.to_thread(is_chat_allowed, chat_id):
            await query.answer(
                "Весь чат уже разрешён целиком. "
                "Сначала запрети весь чат, чтобы выбрать темы."
            )
            return

        if await asyncio.to_thread(is_topic_allowed, chat_id, topic_id):
            await asyncio.to_thread(revoke_topic, chat_id, topic_id)
            message = f"Доступ к теме отозван: {topic['title']}"
        else:
            await asyncio.to_thread(
                allow_topic,
                chat_id,
                topic_id,
                topic["title"],
                title,
            )
            message = f"Доступ к теме разрешён: {topic['title']}"

        await query.answer(message)
        await edit_topics_page(query, context, page)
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
