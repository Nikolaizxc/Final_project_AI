import asyncio

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes, filters

from db import get_user
from notes import active_notes_with_text


async def notes_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    if await asyncio.to_thread(get_user, uid) is None:
        await update.message.reply_text("Сначала подключи календарь: /start")
        return

    items = await asyncio.to_thread(active_notes_with_text, uid)
    if not items:
        await update.message.reply_text("Заметок пока нет.")
        return

    text = "\n\n".join(
        f"📝 {n.get('subject') or 'без предмета'}"
        + (f" (до {n['valid_until']})" if n.get("valid_until") else "")
        + f"\n{n['text']}"
        for n in items
    )
    for i in range(0, len(text), 4000):              # кусками по 4000 символов
        await update.message.reply_text(text[i:i + 4000])


def build_notes_handler() -> CommandHandler:
    return CommandHandler("notes", notes_cmd, filters=filters.ChatType.PRIVATE)