#код сгенерирован ии

import os #для получения ключей
import asyncio #асинх прог

from telegram import Update 
from telegram.ext import (CommandHandler, ContextTypes, ConversationHandler,
                          MessageHandler, filters)
#тг библиотеки
from db import get_user, save_user #для заполнения бд пользователями            
from crypto import encrypt_secret             
from calendar_yandex import check_yandex #проверка

LOGIN, PASSWORD, CALENDAR = range(3)
DEFAULT_CALENDAR = "Учёба"

# (путь к картинке, подпись). Картинки положишь в папку instruction/
STEPS = [
    ("instruction/step1.png", f"Шаг 1. Открой id.yandex.ru и перейди во вкладку \"еще\""),
    ("instruction/step2.png", "Шаг 2. Найди вкладку пароли программ"),
    ("instruction/step3.png", "Шаг 3. Создай и скопируй пароль: он показывается один раз. Он начнёт работать не сразу, иногда через 2-3 часа."),

]
RULES = r"""
    Основные команды: 
    /reconnect - переподключить календарь 
    /note - создать заметку
    /setconfig - поменять настройки часогого пояса/длительности события event
    /profile - посмотреть информаию о профиле
    /cancel - сбросить текущую команду

    Правила: если Вы напишете сообщение, которое Моедль пометит как junk, то вам будет назначен штраф в размере 1000 очков репутации аккаунта.
    Если у Вас меньше 5000 очков, то Вам будет открыт доступ только к самой слабой модели и Вы не сможете обрабатывать фото
    Если у Вас меньше 2000 очков, то вам будет закрыт доступ к боту.
    Внимание! очки не начисляются сами, для возвращения возможностей на аккаунт Вам необходимо обратиться по контактам, находящимся в описании бота.
    Любая попытка промт инъекции приведет к блокировке аккаунта.
"""
ALLOWED_IDS = {int(x) for x in os.getenv("ALLOWED_IDS", "").split(",") if x.strip()}


async def send_instruction(update: Update) -> None:
    for path, caption in STEPS:
        if os.path.exists(path):
            with open(path, "rb") as f:
                await update.message.reply_photo(f, caption=caption)
        else:
            await update.message.reply_text(caption)   # пока картинок нет, идёт текст


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    if ALLOWED_IDS and user_id not in ALLOWED_IDS:
        await update.message.reply_text("У тебя нет доступа к этому боту.")
        return ConversationHandler.END

    reconnect = update.message.text.startswith("/reconnect")
    if not reconnect and await asyncio.to_thread(get_user, user_id):
        await update.message.reply_text(
            "Календарь уже подключён. Чтобы подключить заново, отправь /reconnect.")
        return ConversationHandler.END

    await update.message.reply_text("Привет! Сначала подключим твой Яндекс Календарь.")
    await send_instruction(update)
    await update.message.reply_text(
        "Теперь отправь свой логин Яндекса (отмена: /cancel).")
    return LOGIN


async def got_login(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["login"] = update.message.text.strip()
    await update.message.reply_text(
        "Теперь отправь пароль приложения (не основной пароль от Яндекса!). "
        "Сообщение с ним я сразу удалю.")
    return PASSWORD


async def got_password(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["password"] = update.message.text.strip()
    try:
        await update.message.delete()          # не оставляем пароль в истории чата
    except Exception:
        pass                                   # не удалилось
    await update.effective_chat.send_message(
        f"Как называется календарь? Отправь название или точку (по умолчанию «{DEFAULT_CALENDAR}»).")
    return CALENDAR


async def got_calendar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    calendar = DEFAULT_CALENDAR if text in ("", ".") else text
    login = context.user_data["login"]
    password = context.user_data["password"]

    await update.message.reply_text("Проверяю подключение…")
    ok, reason = await asyncio.to_thread(check_yandex, login, password, calendar)

    if not ok:
        context.user_data.pop("password", None)
        await update.message.reply_text(
            f"Не получилось: {reason}\nПопробуем ещё раз. Отправь логин.")
        return LOGIN

    encrypted = encrypt_secret(password)
    await asyncio.to_thread(save_user, update.effective_user.id, login, encrypted, calendar)
    context.user_data.clear()                  # пароль не должен жить в памяти
    await update.message.reply_text("Готово! Теперь присылай сообщения с делами.\n" +RULES)
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    await update.message.reply_text("Отменено. Начать заново: /start или /reconnect")
    return ConversationHandler.END


def build_onboarding_handler() -> ConversationHandler:
    private = filters.ChatType.PRIVATE         # пароль нельзя вводить в группе
    text = filters.TEXT & ~filters.COMMAND & private
    return ConversationHandler(
        entry_points=[CommandHandler(["start", "reconnect"], start, filters=private)],
        states={
            LOGIN: [MessageHandler(text, got_login)],
            PASSWORD: [MessageHandler(text, got_password)],
            CALENDAR: [MessageHandler(text, got_calendar)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )