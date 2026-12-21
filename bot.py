#над каждой функцией написана роль ии
import os #токен бота
import sys #вывод в консоль
import uuid #айди записи в календаре
import asyncio 
import traceback #как и 1
import numpy as np
from difflib import SequenceMatcher #скалярное произведение 
from zoneinfo import ZoneInfo 

from dotenv import load_dotenv #токен
from telegram import Update 
from telegram.ext import (ApplicationBuilder, CommandHandler, ContextTypes,
                          MessageHandler, filters)
#тг 
from db import (init_db, get_user, save_message, set_message_status, save_result,
                reserve_event, finish_event, drop_event, cleanup_stale_reservations,
                log_error, find_event_candidates, apply_reschedule, mark_event_lost, delete_event_row,
                add_note_index, note_exists, archive_expired_notes, find_events_on_period, get_active_notes,
                set_reputation, check_junk)
#бд
from extract import extract, MODELS
from embeddings import from_blob, embedd_query, _to_unit, embedd_document, blob_error
#файл для запроса к ии
from quality_reply import check
#проверка по нграмме, в файле подробнее
from crypto import CryptoError
#ошибка при несовпадении кода шифрования
from guard import check_message
from calendar_yandex import create_event, reschedule_event,del_event ,EventNotFound  # последнее это класс ошибки

from onboarding import build_onboarding_handler #вынесено в отдельный файл тк писал его ии
from settings import build_setconfig_handler
from vision import extract_from_image
from get_nodes import build_notes_handler
from notes import append_note, note_hash, read_notes
from note_mode import build_note_handler

load_dotenv()
TOKEN = os.getenv("TG_BOT_TOKEN")

MIN_CONFIDENCE = 0.7     
MIN_EMB_CONFIDENCE = 0.5
MIN_QUALITY = 0.5       
MAX_TRIES = 2           
AI_TIMEOUT = 60          
SUBJECT_MIN = 0.6       
AMBIGUITY = 0.1          

AI_SEM = asyncio.Semaphore(2)    #не больше двух разборов одновременно огр тк слабый пк у меня, мб на другом поставлю больше 


# ---------- обычная логика ----------
#перепроверка ии чтобы не было ошибок в календаре
def route(item: dict) -> str:
    t = item["type"]
    if t == "error":
        return "error"
    if item.get("suspicious"):
        return "suspicious"
    if t == "junk":
        return "junk"
    if t == "question":
        return "answer"       
    if t == "info":
        return "note"            
    if t == "question-date":
        if not item.get("first_date") or not item.get("second_date"):
            return "clarify"
        return "question-date"
    low = item.get("confidence", 0) < MIN_CONFIDENCE
    
    #print(item)
    if t == "reschedule":
        if (low or not item.get("date") or not item.get("old_date")
                or not item.get("subject")):
            return "clarify"
        return "reschedule"
    if t == "cancel":
        if not item.get("date"):
            return "clarify"
        return "cancel"
 
    if low or not item.get("date"):
        return "clarify"
    return "save"

#ии придумал, я не просил, зациклился на этом
def _norm(s: str | None) -> str:
    return (s or "").lower().replace("ё", "е").strip()


def subject_sim(a: str | None, b: str | None) -> float:
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio()   


#написано ии
def final_status(statuses: list[str]) -> str:
    if "error" in statuses:
        return "error"
    if "clarify" in statuses:
        return "clarify"
    if statuses and all(s == "junk" for s in statuses):
        return "junk"
    return "done"


GUARD_METHODS = ("svd_lr", "svd_knn")
GUARD_BLOCK_TEXT = (
    "Вы были заблокированы за попытку промт-инъекции. Для изменения статуса "
    "свяжитесь с кем-то из администраторов бота по контактам, указанным в презентации"
)
GUARD_PHOTO_SUSPICIOUS_TEXT = (
    "На изображении найдено подозрительное сообщение, похожее на попытку "
    "промт-инъекции. Обработка остановлена. Пожалуйста, загрузите другое изображение."
)


def _get_guard_key(text: str) -> int:
    """Самый строгий ключ защиты: 1 — опасно, 2 — подозрительно, 3 — безопасно."""
    return min(check_message(text, method)["flag"] for method in GUARD_METHODS)


# ---------- ИИ с проверкой ----------
async def extract_w_photo(caption: str, image: bytes, tz: ZoneInfo,
                          user: dict, message_id: int, status_msg) -> dict:
    result = await asyncio.to_thread(extract_from_image, image, "image/jpeg", caption, tz)

    if result["kind"] == "error":
        result["items"] = [{"type": "error", "reason": result["reason"]}]
        return result

    uid = user["telegram_id"]
    guard_key = result.get("guard_key")
    if guard_key is None:
        guard_key = {"danger": 1, "clarify": 2}.get(result.get("kind"), 3)
    match guard_key:
        case 1:
            await asyncio.to_thread(set_reputation, uid, -10000)
            await asyncio.to_thread(log_error, uid, message_id, "ai",
                                     "guard: prompt injection in image")
            await asyncio.to_thread(set_message_status, message_id, "rejected")
            await status_msg.edit_text(GUARD_BLOCK_TEXT)
            result.update(handled=True, items=[], events=[], notes=[])
            return result
        case 2:
            await asyncio.to_thread(log_error, uid, message_id, "ai",
                                     "guard: suspicious text in image")
            await asyncio.to_thread(set_message_status, message_id, "clarify")
            await status_msg.edit_text(GUARD_PHOTO_SUSPICIOUS_TEXT)
            result.update(handled=True, items=[], events=[], notes=[])
            return result
        case 3:
            pass

    original = f"{caption} {result['transcription']}".strip()[:500]
    items = []
    for ev in result["events"]:
        item = dict(ev)
        item["original"] = original
        item["model"] = result["model"]
        item["attempt"] = 1
        items.append(item)             # quality_score уже посчитан внутри extract_from_image
    result["items"] = items
    return result


#переписано ии
async def extract_checked(text: str, tz: ZoneInfo, model) -> list[dict]:
    fallback = None
    
    
    order = MODELS[model]
    items = await asyncio.to_thread(extract, text, tz, order)

    if any(i["type"] == "error" for i in items):
        return items                         # сервис недоступен, extract уже перебрал модели

    bad_quality = bad_logic = False # ахаха это че
    for i in items:
        i["attempt"] = 1
        i["original"] = text
        if i["type"] != "junk":
            i["quality_score"] = check(text, [i.get("summary") or ""])
            if i["quality_score"] < MIN_QUALITY:
                bad_quality = True
        if i["type"] in ("info", "junk") and i.get("date"):
            bad_logic = True                 # дата есть, значит не знание

    print(f"попытка {1}: мусор={bad_quality}, логика={bad_logic}")
    if not bad_quality and not bad_logic:
        return items
    if not bad_quality:
        fallback = items                     # текст нормальный, спорен только тип

    if fallback:
        for i in fallback:
            i["suspicious"] = True
        return fallback
    return [{"type": "error", "reason": "мусор в ответе модели, все попытки не прошли проверку"}]


# ---------- действия ----------
#ии добавлены исключения
async def save_to_calendar(user: dict, item: dict, message_id: int,
                           result_id: int) -> tuple[str, str]:
    uid = user["telegram_id"]
    event_id = await asyncio.to_thread(reserve_event, uid, item, result_id)
    if event_id is None:
        return "Такое событие уже есть, дубликат не создаю.", "done"
    #calendar_uid в events в бд  
    event_uid = str(uuid.uuid4())                # один раз, используется везде
    try:
        url = await asyncio.to_thread(create_event, user, item, event_uid)
    except CryptoError:
        await asyncio.to_thread(drop_event, event_id)
        await asyncio.to_thread(log_error, uid, message_id, "calendar", "CryptoError")
        return "Данные доступа повреждены. Выполни /reconnect.", "error"
    except Exception as e:
        await asyncio.to_thread(drop_event, event_id)
        await asyncio.to_thread(log_error, uid, message_id, "calendar", type(e).__name__)
        return "Не смог добавить в календарь, попробуй позже.", "error"

    await asyncio.to_thread(finish_event, event_id, url, event_uid)
    when = item["date"] + (f" {item['time']}" if item.get("time") else "")
    return (f"Записал: {item.get('summary') or item['original']} "
            f"({item.get('subject') or 'предмет не указан'}), {when}."), "done"

#ии добавлены исключения
async def do_reschedule(user: dict, item: dict, message_id: int) -> tuple[str, str]:
    uid = user["telegram_id"]
    cands = await asyncio.to_thread(find_event_candidates, uid, item["old_date"])
    scored = sorted(((subject_sim(item["subject"], c["subject"]), c) for c in cands),
                    key=lambda x: x[0], reverse=True)
    scored = [(s, c) for s, c in scored if s >= SUBJECT_MIN]

    if not scored:
        return f"Не нашёл событие «{item['subject']}» около {item['date']}.", "clarify"
    if len(scored) > 1 and scored[0][0] - scored[1][0] < AMBIGUITY: 
        names = ", ".join(f"{c['subject'] or 'без предмета'} {c['date']}" for _, c in scored[:3])
        return f"Нашёл несколько похожих: {names}. Уточни дату или предмет. ", "clarify" #хз как тут сделать так, чтобы был выбор. Саммари скорее всего будет одинаковым, я даже не представляю как выбрать, надеюсь на тестах такого не будет 
    #имя кандидата 
    event = scored[0][1]
    if not event["calendar_uid"]:
        return "У этого события нет сохранённого идентификатора, перенести не могу.", "error"
    #print(item)
    new_item = {                                  # данные события для календаря
        "type": "event",
        "subject": event["subject"] or None,      # единственное !!!! место, где ставится None 
        "date": item["date"],
        "time": item.get("time") or event["time"] or None,
        "summary": event["summary"],
        "original": item["original"],
    }
    try:                                          # сначала календарь, потом БД
        await asyncio.to_thread(reschedule_event, user, new_item, event["calendar_uid"])
    except EventNotFound:
        await asyncio.to_thread(mark_event_lost, event["id"])
        return "Этого события уже нет в календаре.", "error"
    except CryptoError:
        await asyncio.to_thread(log_error, uid, message_id, "calendar", "CryptoError")
        return "Данные доступа повреждены. Выполни /reconnect.", "error"
    except Exception as e:
        await asyncio.to_thread(log_error, uid, message_id, "calendar", type(e).__name__)
        return "Не смог перенести событие, попробуй позже.", "error"

    ok = await asyncio.to_thread(apply_reschedule, event["id"], item["date"], item.get("time"))
    if not ok:
        await asyncio.to_thread(log_error, uid, message_id, "db", "apply_reschedule вернул False")
    return (f"Перенёс «{event['subject'] or 'событие'}» "
            f"с {event['date']} на {item['date']}."), "done"


async def get_per_events(user, first_date: str, second_date: str) -> tuple[str, str]:
    uid = user["telegram_id"]
    events = await asyncio.to_thread(find_events_on_period, uid, first_date, second_date)
    if not events:
        return "Событый не обнаружено", "done"
    else:
        res = ""
        for event in events:
            res += f"занятие по {event.get('subject')} на {event.get('date')}"
            if event.get('time'):
                res += f" в {event.get('time')} \n"
            else:
                res+=f"\n"
        return (res.strip(), "done")



#ии добавлены исключения
async def cancel_event(user: dict, item: dict, message_id: int):
    uid = user["telegram_id"]
    cands = await asyncio.to_thread(find_event_candidates, uid, item["date"])
    scored = sorted(((subject_sim(item["subject"], c["subject"]), c) for c in cands),
                    key=lambda x: x[0], reverse=True)
    scored = [(s, c) for s, c in scored if s >= SUBJECT_MIN]

    if not scored:
        return f"Не нашёл событие «{item['subject']}» около {item['date']}.", "clarify"
    if len(scored) > 1 and scored[0][0] - scored[1][0] < AMBIGUITY: 
        names = ", ".join(f"{c['subject'] or 'без предмета'} {c['date']}" for _, c in scored[:3])
        return f"Нашёл несколько похожих: {names}. Уточни дату или предмет. ", "clarify" #хз как тут сделать так, чтобы был выбор. Саммари скорее всего будет одинаковым, я даже не представляю как выбрать, надеюсь на тестах такого не будет 
    #имя кандидата 
    event = scored[0][1]
    #print(event["calendar_uid"], user)
    if not event["calendar_uid"]:
        return "У этого события нет сохранённого идентификатора, перенести не могу.", "error"
    try:                                          # сначала календарь, потом БД
        await asyncio.to_thread(del_event, user, event["calendar_uid"])
    except EventNotFound:
        await asyncio.to_thread(mark_event_lost, event["id"])
        return "Этого события уже нет в календаре.", "error"
    except CryptoError:
        await asyncio.to_thread(log_error, uid, message_id, "calendar", "CryptoError")
        return "Данные доступа повреждены. Выполни /reconnect.", "error"
    except Exception as e:
        await asyncio.to_thread(log_error, uid, message_id, "calendar", type(e).__name__)
        print(e)
        return "Не смог перенести событие, попробуй позже.", "error"

    ok = await asyncio.to_thread(delete_event_row, event["id"],uid)
    if not ok:
        await asyncio.to_thread(log_error, uid, message_id, "db", "apply_reschedule вернул False")
    return (f"Удалил «{event['subject'] or 'событие'}» "
            f"от {event['date']}"), "done"


async def save_note(uid: int, message_id: int | None, subject: str | None,
                    text: str, valid_until: str | None = None) -> str:
    """Возвращает 'saved', 'duplicate' или 'error'."""
    h = note_hash(text)
    if await asyncio.to_thread(note_exists, uid, h):
        return "duplicate"                       # та же заметка уже есть
    note_id = str(uuid.uuid4())
    try:
        await asyncio.to_thread(append_note, uid, note_id, subject, text)   # сначала файл
        try:
            emb = await asyncio.to_thread(embedd_document, text)
            await asyncio.to_thread(add_note_index, uid, note_id, subject, valid_until, text,emb) # DataBese
        except Exception as e:
            await asyncio.to_thread(log_error, uid, message_id, "create_embedding", type(e).__name__)
            return "error"
    except Exception as e:
        await asyncio.to_thread(log_error, uid, message_id, "notes", type(e).__name__)
        return "error"
    return "saved"


async def save_notes(uid: int, message_id: int, notes: list[dict]) -> list[str]:
    """Заметки с фото: несколько штук за раз."""
    lines = []
    for n in notes:
        result = await save_note(uid, message_id, n.get("subject"), n["text"], n.get("valid_until"))
        title = n.get("subject") or "Заметка"
        until = f" (до {n['valid_until']})" if n.get("valid_until") else ""
        if result == "saved":
            lines.append(f"📝 {title}{until}:\n{n['text'][:500]}")
        elif result == "duplicate":
            lines.append(f"ℹ️ Заметка «{title}» уже есть.")
        else:
            lines.append("⚠️ Не смог сохранить заметку.")
    return lines

async def search_for_emb(telegram_id: int, text: str, message_id):
    act_notes = await asyncio.to_thread(get_active_notes, telegram_id)
    all_notes = await asyncio.to_thread(read_notes, telegram_id)
    if not act_notes:
        return [None, "no"]
    try:
        emb = await asyncio.to_thread(embedd_query, text)
    except Exception as e:
        await asyncio.to_thread(log_error, telegram_id, message_id, "notes", type(e).__name__)
        return [None, "error"]
    emb = _to_unit(emb)
    emb_holder = [None, 0]
    for note in act_notes:
        emb_try = note.get('embedding')
        if not emb_try:
            continue
        try:
            emb_vec = from_blob(emb_try)
        except blob_error as e:
            await asyncio.to_thread(log_error, telegram_id, message_id, "blob_error", e.type)
            return [None, "error"]
        except Exception as e:
            await asyncio.to_thread(log_error, telegram_id, message_id, "emb_error", type(e).__name__)
            return [None, "error"]
        if len(emb_vec) != len(emb):
            await asyncio.to_thread(log_error, telegram_id, message_id, "vector_error", "ValueError")
            return [None, "error"]
        try:
            similarity = np.dot(emb_vec, emb)
        except Exception as e:
            await asyncio.to_thread(log_error, telegram_id, message_id, "vector_error", type(e).__name__)
            return [None, "error"]
        if similarity > MIN_EMB_CONFIDENCE:
            print(similarity)
            emb_holder = max(emb_holder, next(([x['text'], similarity] for x in all_notes if x['note_id'] == note["note_id"]), [None, 0]), key=lambda x:x[1])
        
    return emb_holder


#при нескольких сообщениях
async def process_item(user: dict, item: dict, message_id: int) -> tuple[str, str]:
    print(item)
    """Один элемент разбора: ветка, действие, строка ответа и статус."""
    uid = user["telegram_id"]
    branch = route(item)

    if branch == "error":
        reason = item.get("reason", "")
        stage = "quality" if "мусор" in reason else "ai"
        await asyncio.to_thread(log_error, uid, message_id, stage, reason)
        text = ("Не смог надёжно разобрать сообщение, попробуй перефразировать."
                if stage == "quality" else "ИИ сейчас недоступен, попробуй позже.")
        return text, "error"

    result_id = await asyncio.to_thread(save_result, message_id, item)
    #print(item)
    if branch == "junk":
        return "Не похоже на учебное сообщение.", "junk"
    if branch == "suspicious":
        return (f"Не уверен, что это просто информация («{item.get('summary')}»). "
                "Если это занятие или срок, напиши с датой и словами «пара» или «сдать»."), "clarify"
    if branch == "clarify":
        return f"Не хватает данных («{item.get('summary')}»). Напиши с точной датой.", "clarify"
    if branch == "answer":
        res =  await search_for_emb(uid, item.get('summary'), message_id)
        if res[0]:
            return (f"вот ответ на твой вопрос: \n {res[0]}", "done")
        else:
            if res[1] == "error":
                return (f"внутренняя ошибка, попробуй снова", "error")
            if res[1] == "no":
                return (f"у тебя нет активных заметок", "done") 
            new_res = await search_for_emb(uid, item.get('original'), message_id)
            if new_res[0]:
                return (f"вот ответ на твой вопрос: \n {new_res[0]}","done")
            else:
                if isinstance(new_res[1], int):

                    return (f"не нашел ничего подходящего", "clarify")
                elif new_res[1] == "error":
                    return (f"внутренняя ошибка, попробуй снова", "error")
                elif new_res[1] == "no":
                    return (f"у тебя нет активных заметок", "done")
                else:
                    return (f"попробуй позже, неизвестная ошибка", "error")
    if branch == "question-date":
        return await get_per_events(user, item["first_date"], item["second_date"])
    if branch == "note":
        result = await save_note(uid, message_id, item.get("subject"), item["original"])
        title = item.get("subject") or "без предмета"
        if result == "saved":
            return f"📝 Сохранил заметку ({title}): {item.get('summary')}", "done"
        if result == "duplicate":
            return f"ℹ️ Такая заметка уже есть ({title}).", "done"
        return "⚠️ Не смог сохранить заметку.", "error"
    if branch == "reschedule":
        return await do_reschedule(user, item, message_id)
    if branch == "cancel":
        return await cancel_event(user, item, message_id)
    if branch == "save":
        
        return await save_to_calendar(user, item, message_id, result_id)     # branch == "save"
        


# ---------- хендлеры Telegram ---------- (ии)

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    uid = update.effective_user.id
    user = await asyncio.to_thread(get_user, uid)
    if user is None:
        await msg.reply_text("Сначала подключи календарь: /start")
        return                                           # ИИ не вызываем
    if user["account_rep"] <= 3000:
        await msg.reply_text("Вы были заблокированы за нарушение правил бота")
        return 
    photo = msg.photo
    text = (msg.text if not photo else msg.caption or "").strip()

    guard_key = await asyncio.to_thread(_get_guard_key, text)
    match guard_key:
        case 1:
            await asyncio.to_thread(set_reputation, uid, -10000) 
            await msg.reply_text(GUARD_BLOCK_TEXT)
            return
        case 2:
            await msg.reply_text("Ваше сообщение было помечено как подозрительное. Пожалуйста, попробуйте ввести снова. Если вы пытаетесь найти что-то в заметках, то допишите в конец \"найди в заметках \" ")
            return
        case 3:
            pass

        # скачиваем фото, если оно есть (это байты, а не msg.photo)
    photo_bytes = None


    if len(text) < 3 and not photo:
        await msg.reply_text("Слишком короткое сообщение, не стал разбирать.")
        return
    tz = ZoneInfo(user["timezone"])
    status_msg = await msg.reply_text("Разбираю…")
    
    received = msg.date.astimezone(tz).isoformat()
    message_id = await asyncio.to_thread(save_message, uid, msg.message_id, text, received)
    if message_id is None:
        return                                           # это сообщение уже обрабатывали

    if photo and user["account_rep"] > 5000:
        try:
            tg_file = await photo[-1].get_file()
            photo_bytes = bytes(await tg_file.download_as_bytearray())
        except Exception as e:
            await asyncio.to_thread(log_error, uid, message_id, "input", type(e).__name__)
            await status_msg.edit_text("⚠️ Не смог скачать фото, попробуй ещё раз.")
            await asyncio.to_thread(set_message_status, message_id, "error")
            return 

    notes = []
    try:
        async with AI_SEM:
            if photo_bytes is None or user["account_rep"] <= 5000:
                user_model = "default" if user["account_rep"] > 5000 else "low_rep"
                items = await asyncio.wait_for(extract_checked(text, tz,user_model), timeout=AI_TIMEOUT)
            else:
                res = await asyncio.wait_for(
                    extract_w_photo(text, photo_bytes, tz, user, message_id, status_msg),
                    timeout=AI_TIMEOUT
                )
                if res.get("handled"):
                    return
                items, notes = res["items"], res["notes"]
    except asyncio.TimeoutError:
        items = [{"type": "error", "reason": "таймаут разбора"}]

    lines, statuses = [], []

    lines, statuses = [], []
    for item in items:
        line, status = await process_item(user, item, message_id)
        lines.append(line)
        statuses.append(status)

    if photo_bytes is not None and not items and not notes:
        lines.append("Не нашёл на картинке ничего учебного или текст не читается.")
        statuses.append("junk")

    if notes:
        lines += await save_notes(uid,message_id ,notes)
        statuses.append("done")
    final = final_status(statuses)
    await asyncio.to_thread(set_message_status, message_id,final)
            
    await status_msg.edit_text("\n".join(lines)) 
    if final in ("done", "clarify", "junk"):          # error и new не считаем
        if await asyncio.to_thread(check_junk, uid, final == "junk"):
            await asyncio.to_thread(set_reputation, uid, -1000) 
            await msg.reply_text("⚠️ Слишком много нерелевантных сообщений подряд, доверие снижено.")
            if 2000 < user["account_rep"] - 1000 < 5000 and user["account_rep"] >=5000:
                await msg.reply_text("⚠️ Вы были помещены в группу с пониженным приоритетом. Вам больше недоступна функция обработки фото")
            if user["account_rep"] - 1000 < 2000:
                await msg.reply_text("Вы были заблокированы за нарушение правил бота")




async def handle_not_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("Я принимаю только текст или фото.")


async def whoami(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(f"Твой id: {update.effective_user.id}")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Любая необработанная ошибка: в консоль, а пользователю короткий ответ."""
    traceback.print_exception(context.error, file=sys.stderr)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("⚠️ Внутренняя ошибка, попробуй ещё раз.")
        except Exception:
            pass


def main() -> None:
    if not TOKEN:
        raise RuntimeError("Нет TG_BOT_TOKEN в .env")
    init_db()
    archive_expired_notes()
    removed = cleanup_stale_reservations()
    if removed:
        print(f"Удалено зависших резервов: {removed}")

    app = ApplicationBuilder().token(TOKEN).concurrent_updates(True).build()
    print("start")
    app.bot_data["ai_sem"] = AI_SEM              # общий семафор для всех режимов
    app.add_handler(build_onboarding_handler())    
    app.add_handler(build_setconfig_handler())   

    app.add_handler(build_note_handler()) 
    app.add_handler(build_notes_handler())         
    app.add_handler(CommandHandler("whoami", whoami))
    private = filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE
    app.add_handler(MessageHandler((filters.TEXT| filters.PHOTO) & ~filters.COMMAND & private  , handle_message))
    app.add_handler(MessageHandler(~filters.TEXT & ~filters.COMMAND & private, handle_not_text))
    app.add_error_handler(on_error)
    app.run_polling()


if __name__ == "__main__":
    main()