import asyncio
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from telegram import Update
from telegram.ext import (CommandHandler, ContextTypes, ConversationHandler,
                          MessageHandler, filters)

from db import get_user, update_user_settings

TZ_BY_SPB_OFFSET = {
    -1: "Europe/Kaliningrad",   # UTC+2
     0: "Europe/Moscow",        # UTC+3
     1: "Europe/Samara",        # UTC+4
     2: "Asia/Yekaterinburg",   # UTC+5
     3: "Asia/Omsk",            # UTC+6
     4: "Asia/Krasnoyarsk",     # UTC+7
     5: "Asia/Irkutsk",         # UTC+8
     6: "Asia/Yakutsk",         # UTC+9
     7: "Asia/Vladivostok",     # UTC+10
     8: "Asia/Magadan",         # UTC+11
     9: "Asia/Kamchatka",       # UTC+12
}
TZ_STATE, MINUTES_STATE, MESSAGES_STATE = range(3)
MIN_LEN, MAX_LEN = 15, 480
MIN_MESSAGES, MAX_MESSAGES = 1, 100
DEFAULT_MESSAGES = 30



async def setconfig(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = await asyncio.to_thread(get_user, update.effective_user.id)
    if user is None:
        await update.message.reply_text("Сначала подключи календарь: /start")
        return ConversationHandler.END
    context.user_data["cfg_old"] = {
        "tz": user["timezone"],
        "minutes": user["event_minutes"],
        "messages": user.get("telegram_history_limit", DEFAULT_MESSAGES),
    }
    await update.message.reply_text(
        f"Часовой пояс сейчас: спб {next((f"+{x}" if x >= 0 else x for x,y in TZ_BY_SPB_OFFSET.items() if y ==  user["timezone"] ), None)}.\n"
        "Отправь новый  или точку, чтобы оставить. "
        "Отмена: /cancel")
    return TZ_STATE


async def got_timezone(update: Update, context):
    text = update.message.text.strip().replace(" ", "")

    old = context.user_data["cfg_old"]
    if text == ".":
        context.user_data["cfg_tz"] = old["tz"]
    else:
        try:
            text = TZ_BY_SPB_OFFSET[int(text)]
            ZoneInfo(text)                       #проверка: такой пояс существует?
        except (ZoneInfoNotFoundError, ValueError, OSError, KeyError):
            await update.message.reply_text(
                "Не знаю такого пояса. Формат: + или - какое то количество часов от СПБ, если часовой пояс СПБ, то 0")
            return TZ_STATE                   
        context.user_data["cfg_tz"] = text

    await update.message.reply_text(
        f"Длительность события со временем сейчас {old['minutes']} мин.\n"
        f"Отправь число от {MIN_LEN} до {MAX_LEN} или точку, чтобы оставить.")
    return MINUTES_STATE



async def got_minutes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    old = context.user_data["cfg_old"]

    if text == ".":
        minutes = old["minutes"]
    else:
        if not text.isdigit() or not (MIN_LEN <= int(text) <= MAX_LEN):
            await update.message.reply_text(
                f"Нужно целое число от {MIN_LEN} до {MAX_LEN}. Попробуй ещё раз.")
            return MINUTES_STATE
        minutes = int(text)

    context.user_data["cfg_minutes"] = minutes

    await update.message.reply_text(
        f"Сколько последних сообщений читать из Telegram-чатов? "
        f"Сейчас {old['messages']}.\n"
        f"Отправь число от {MIN_MESSAGES} до {MAX_MESSAGES} "
        "или точку, чтобы оставить.")
    return MESSAGES_STATE


async def got_messages(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    old = context.user_data["cfg_old"]

    if text == ".":
        messages = old["messages"]
    else:
        if not text.isdigit() or not (MIN_MESSAGES <= int(text) <= MAX_MESSAGES):
            await update.message.reply_text(
                f"Нужно целое число от {MIN_MESSAGES} до {MAX_MESSAGES}. "
                "Попробуй ещё раз.")
            return MESSAGES_STATE
        messages = int(text)

    tz = context.user_data["cfg_tz"]
    minutes = context.user_data["cfg_minutes"]
    ok = await asyncio.to_thread(
        update_user_settings,
        update.effective_user.id,
        tz,
        minutes,
        messages,
    )

    for key in ("cfg_old", "cfg_tz", "cfg_minutes"):
        context.user_data.pop(key, None)
    await update.message.reply_text(
        f"Сохранено: пояс {tz}, длительность {minutes} мин, "
        f"сообщений {messages}." if ok
        else "Не удалось сохранить, попробуй позже.")
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    for key in ("cfg_old", "cfg_tz", "cfg_minutes"):
        context.user_data.pop(key, None)
    await update.message.reply_text("Настройки не изменены.")
    return ConversationHandler.END


def build_setconfig_handler() -> ConversationHandler:
    private = filters.ChatType.PRIVATE
    text = filters.TEXT & ~filters.COMMAND & private
    return ConversationHandler(
        entry_points=[CommandHandler("setconfig", setconfig, filters=private)],
        states={
            TZ_STATE: [MessageHandler(text, got_timezone)],
            MINUTES_STATE: [MessageHandler(text, got_minutes)],
            MESSAGES_STATE: [MessageHandler(text, got_messages)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )