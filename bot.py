#над каждой функцией написана роль ии
import os #токен бота
import re
import sys #вывод в консоль
import uuid #айди записи в календаре
import asyncio 
import traceback #как и 1
import numpy as np
from difflib import SequenceMatcher #скалярное произведение 
from zoneinfo import ZoneInfo
from datetime import datetime, time, timedelta

from dotenv import load_dotenv #токен
from telegram import Update 
from telegram.ext import (ApplicationBuilder, CommandHandler, ContextTypes,
                          MessageHandler, filters)
#тг 
from db import (init_db, get_user, save_message, set_message_status, save_result,
                reserve_event, finish_event, drop_event, cleanup_stale_reservations,
                log_error, find_event_candidates, apply_reschedule, mark_event_lost, delete_event_row,
                get_active_events, delete_events_by_ids,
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
from calendar_yandex import create_event, reschedule_event,del_event ,EventNotFound, get_event_uids  # последнее это класс ошибки

from onboarding import build_onboarding_handler #вынесено в отдельный файл тк писал его ии
from settings import build_setconfig_handler
from vision import extract_from_image
from get_nodes import build_notes_handler
from notes import append_note, note_hash, read_notes, has_similar_note
from note_mode import build_note_handler
from telegram_access_ui import build_telegram_access_handlers
from telegram.ext import ApplicationHandlerStop
from agent.telegram_agent import ask_telegram_agent



load_dotenv()
TOKEN = os.getenv("TG_BOT_TOKEN")
TG_AGENT_OWNER_ID = int(os.getenv("TG_AGENT_OWNER_ID", "0"))
MIN_CONFIDENCE = 0.7     
MIN_EMB_CONFIDENCE = 0.65
MIN_EMB_LEXICAL_SIM = 0.5
MIN_EVENT_MATCH = 0.6
MIN_QUALITY = 0.5       
MAX_TRIES = 2           
AI_TIMEOUT = 60          
DEFAULT_TELEGRAM_MESSAGE_LIMIT = 30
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
        if (not item.get("date")
                or not ((item.get("subject") or "").strip()
                        or (item.get("summary") or "").strip())):
            return "clarify"
        return "cancel"
 
    if low or not item.get("date") or not (item.get("summary") or "").strip():
        return "clarify"
    return "save"

#ии придумал, я не просил, зациклился на этом
def _norm(s: str | None) -> str:
    return (s or "").lower().replace("ё", "е").strip()


def subject_sim(a: str | None, b: str | None) -> float:
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def event_match_score(item: dict, event: dict) -> float:
    """Сравнивает предмет и описание запроса с предметом и описанием события.

    ИИ иногда кладёт название события в summary, а в subject пишет общее
    «Занятие» — поэтому учитываем оба поля с обеих сторон.
    """
    query = [item.get("subject"), item.get("summary")]
    target = [event.get("subject"), event.get("summary")]
    scores = [
        subject_sim(q, t)
        for q in query if (q or "").strip()
        for t in target if (t or "").strip()
    ]
    return max(scores, default=0.0)


_STOPWORDS = {
    "а", "без", "бы", "в", "во", "вот", "все", "вы", "где", "да", "для",
    "до", "его", "ее", "если", "есть", "же", "за", "и", "из", "или", "им",
    "их", "к", "как", "какая", "какие", "какой", "какое", "когда", "ко",
    "кто", "ли", "мне", "мной", "мой", "моя", "мое", "мои", "мы", "на",
    "над", "надо", "напомни", "не", "нет", "но", "ну", "о", "об", "он",
    "она", "они", "от", "по", "под", "пожалуйста", "при", "про", "с",
    "скажи", "со", "так", "те", "то", "у", "уже", "чего", "чей", "чья",
    "что", "это", "я",
}


def _word_tokens(text: str | None) -> list[str]:
    return re.findall(r"[a-zа-я0-9]+", _norm(text))


def _meaningful_tokens(text: str | None) -> list[str]:
    return [
        t for t in _word_tokens(text)
        if len(t) >= 2 and t not in _STOPWORDS
    ]


def _token_match(a: str, b: str) -> bool:
    """Сравнение с учётом простых окончаний: история ~ истории."""
    if a == b:
        return True
    if len(a) < 4 or len(b) < 4:
        return False
    prefix = 0
    for x, y in zip(a, b):
        if x != y:
            break
        prefix += 1
    return prefix >= max(4, int(min(len(a), len(b)) * 0.6))


def _lexical_score(query_tokens: list[str], text: str | None) -> float:
    if not query_tokens:
        return 0.0
    text_tokens = _word_tokens(text)
    matched = sum(
        1 for qt in set(query_tokens)
        if any(_token_match(qt, tt) for tt in text_tokens)
    )
    return matched / len(set(query_tokens))


def find_relevant_events(telegram_id: int, query: str) -> list[dict]:
    """Ищет активные события/дедлайны пользователя по словам вопроса."""
    q_tokens = _meaningful_tokens(query)
    if not q_tokens:
        return []
    scored = []
    for event in get_active_events(telegram_id):
        haystack = f"{event.get('subject') or ''} {event.get('summary') or ''}"
        score = _lexical_score(q_tokens, haystack)
        if score >= MIN_EVENT_MATCH:
            scored.append((score, event))
    if not scored:
        return []
    scored.sort(key=lambda x: (-x[0], x[1].get("date") or ""))
    best = scored[0][0]
    return [
        event for score, event in scored
        if score >= max(MIN_EVENT_MATCH, best - 0.05)
    ]


def format_events_answer(events: list[dict]) -> str:
    lines = []
    for event in events:
        subject = event.get("subject") or "без предмета"
        date = event.get("date") or ""
        when = f"{date} в {event['time']}" if event.get("time") else date
        summary = (event.get("summary") or "").strip()
        line = f"📅 {subject} — {when}"
        if summary and summary.casefold() not in subject.casefold():
            line += f": {summary}"
        lines.append(line)
    return "\n".join(lines)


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
        # Для reschedule/cancel/question-date summary не обязателен и не
        # попадает в календарь как новое описание. Иначе пустой summary
        # от ИИ даёт quality_score = 0 и перенос/удаление ломается.
        if i["type"] not in ("junk", "reschedule", "cancel", "question-date"):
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
    if not (item.get("summary") or "").strip():
        return "Не могу записать событие в календарь без описания. Напиши, что это за событие или дедлайн.", "clarify"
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
    scored = sorted(((event_match_score(item, c), c) for c in cands),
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
    scored = sorted(((event_match_score(item, c), c) for c in cands),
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
        return "У этого события нет сохранённого идентификатора, удалить не могу.", "error"
    try:                                          # сначала календарь, потом БД
        await asyncio.to_thread(del_event, user, event["calendar_uid"])
    except EventNotFound:
        await asyncio.to_thread(mark_event_lost, event["id"])
        return "Этого события уже нет в календаре. Убрал его из активных.", "done"
    except CryptoError:
        await asyncio.to_thread(log_error, uid, message_id, "calendar", "CryptoError")
        return "Данные доступа повреждены. Выполни /reconnect.", "error"
    except Exception as e:
        await asyncio.to_thread(log_error, uid, message_id, "calendar", type(e).__name__)
        print(e)
        return "Не смог удалить событие, попробуй позже.", "error"

    ok = await asyncio.to_thread(delete_event_row, event["id"],uid)
    if not ok:
        await asyncio.to_thread(log_error, uid, message_id, "db", "delete_event_row вернул False")
    return (f"Удалил «{event['subject'] or 'событие'}» "
            f"от {event['date']}"), "done"


def _bare_uid(value: str | None) -> str:
    value = (value or "").strip()
    if value.endswith("@yandex.ru"):
        return value[:-len("@yandex.ru")]
    return value


def _delete_missing_for_user(user: dict, user_events: list[dict]) -> int:
    uid = user["telegram_id"]
    calendar_uids = {_bare_uid(uid_) for uid_ in get_event_uids(user)}
    missing_ids = [
        event["id"] for event in user_events
        if _bare_uid(event["calendar_uid"]) not in calendar_uids
    ]
    if not missing_ids:
        return 0
    return delete_events_by_ids(uid, missing_ids)


def cleanup_missing_events() -> int:
    """Удаляет активные события из БД, которых уже нет в календаре пользователя."""
    by_user = {}
    for event in get_active_events():
        if not event.get("calendar_uid"):
            continue
        by_user.setdefault(event["telegram_id"], []).append(event)

    total_deleted = 0
    for uid, user_events in by_user.items():
        user = get_user(uid)
        if user is None:
            continue
        try:
            total_deleted += _delete_missing_for_user(user, user_events)
        except Exception as e:
            log_error(uid, None, "calendar", f"cleanup: {type(e).__name__}")
            print(f"Сверка с календарём не удалась для {uid}: {type(e).__name__}")
    return total_deleted


def seconds_until_next_midnight(now: datetime | None = None) -> float:
    now = now or datetime.now().astimezone()
    next_midnight = datetime.combine(
        now.date() + timedelta(days=1), time.min, tzinfo=now.tzinfo
    )
    return max(0.0, (next_midnight - now).total_seconds())


async def daily_cleanup_loop() -> None:
    while True:
        await asyncio.sleep(seconds_until_next_midnight())
        try:
            deleted = await asyncio.to_thread(cleanup_missing_events)
            if deleted:
                print(f"Удалено событий, которых нет в календаре: {deleted}")
        except Exception:
            traceback.print_exc()


async def save_note(uid: int, message_id: int | None, subject: str | None,
                    text: str, valid_until: str | None = None) -> str:
    """Возвращает 'saved', 'duplicate' или 'error'."""
    h = note_hash(text)
    if await asyncio.to_thread(note_exists, uid, h):
        return "duplicate"                       # та же заметка уже есть
    try:
        emb = await asyncio.to_thread(embedd_document, text)
    except Exception as e:
        await asyncio.to_thread(log_error, uid, message_id, "create_embedding", type(e).__name__)
        return "error"
    # ИИ может сформулировать тот же факт с другой пунктуацией/регистром.
    # Сравниваем не только точный хеш, но и похожие заметки.
    if await asyncio.to_thread(has_similar_note, uid, text, emb):
        return "duplicate"
    note_id = str(uuid.uuid4())
    try:
        await asyncio.to_thread(append_note, uid, note_id, subject, text)   # сначала файл
        await asyncio.to_thread(add_note_index, uid, note_id, subject, valid_until, text, emb)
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
    text_by_id = {n["note_id"]: n for n in all_notes}
    q_tokens = _meaningful_tokens(text)
    best = None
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
            similarity = float(np.dot(emb_vec, emb))
        except Exception as e:
            await asyncio.to_thread(log_error, telegram_id, message_id, "vector_error", type(e).__name__)
            return [None, "error"]
        note_data = text_by_id.get(note["note_id"])
        note_text = note_data["text"] if note_data else ""
        header = note_data.get("header", "") if note_data else ""
        lexical = _lexical_score(
            q_tokens,
            f"{note_text} {note.get('subject') or ''} {header}",
        )
        accepted = (
            similarity >= MIN_EMB_CONFIDENCE
            or (lexical > 0 and similarity >= MIN_EMB_LEXICAL_SIM)
        )
        if not accepted:
            continue
        score = similarity + 0.1 * lexical
        if best is None or score > best[0]:
            best = (score, similarity, note_text or None)
    if best is None or not best[2]:
        return [None, 0]
    print(best[1])
    return [best[2], best[1]]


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
        if (item.get("type") in ("event", "deadline")
                and not (item.get("summary") or "").strip()):
            return "Не хватает описания события (summary). Напиши, что это за событие или дедлайн.", "clarify"
        return f"Не хватает данных («{item.get('summary')}»). Напиши с точной датой.", "clarify"
    if branch == "answer":
        question = item.get('summary') or item.get('original') or ''
        events = await asyncio.to_thread(
            find_relevant_events, uid, question
        )
        if events:
            return (f"вот ответ на твой вопрос:\n{format_events_answer(events)}", "done")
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
                if isinstance(new_res[1], (int, float)):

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
        # Для info-элементов ИИ уже разбивает сообщение на отдельные факты
        # и указывает в summary, кому относится контакт/деталь. Сохраняем
        # именно summary, иначе каждый info из одного сообщения дублирует
        # весь исходный текст и RAG не различает факты между собой.
        note_text = (item.get("summary") or "").strip() or item["original"]
        result = await save_note(uid, message_id, item.get("subject"), note_text)
        title = item.get("subject") or "без предмета"
        if result == "saved":
            return f"📝 Сохранил заметку ({title}): {note_text}", "done"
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


async def clear_calendar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/clear_calendar — удалить из БД события пользователя, которых нет в календаре."""
    uid = update.effective_user.id
    user = await asyncio.to_thread(get_user, uid)
    if user is None:
        await update.message.reply_text("Сначала подключи календарь: /start")
        return

    events = await asyncio.to_thread(get_active_events, uid)
    events = [event for event in events if event.get("calendar_uid")]
    if not events:
        await update.message.reply_text(
            "В БД нет активных событий с привязкой к календарю — удалять нечего."
        )
        return

    try:
        deleted = await asyncio.to_thread(_delete_missing_for_user, user, events)
    except Exception as e:
        await asyncio.to_thread(
            log_error, uid, None, "calendar", f"clear_calendar: {type(e).__name__}"
        )
        await update.message.reply_text("Не смог сверить события с календарём, попробуй позже.")
        return

    if deleted:
        await update.message.reply_text(
            f"Удалил из БД событий, которых нет в календаре: {deleted}."
        )
    else:
        await update.message.reply_text(
            "Всё совпадает: событий, которых нет в календаре, не найдено."
        )

async def telegram_agent_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Включает режим Telegram-агента или сразу отправляет вопрос."""

    if update.effective_user.id != TG_AGENT_OWNER_ID:
        await update.message.reply_text("У вас нет доступа к агенту.")
        return

    # Если вопрос передан прямо в команде
    if context.args:
        question = " ".join(context.args)
        context.user_data["telegram_agent_mode"] = False
        await run_telegram_agent(update, question)
        return

    context.user_data["telegram_agent_mode"] = True

    await update.message.reply_text(
        "🤖 Режим Telegram-агента включён.\n\n"
        "Отправь вопрос обычным сообщением.\n"
        "Например: «Найди, что преподаватель писал про дедлайн».\n\n"
        "Агент использует только разрешённые чаты.\n"
        "Содержимое найденных сообщений передаётся Gemini "
        "для анализа.\n\n"
        "Для выхода: /telegram_agent_off"
    )


async def telegram_agent_stop(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Выключает режим Telegram-агента."""

    if update.effective_user.id != TG_AGENT_OWNER_ID:
        await update.message.reply_text("У вас нет доступа к агенту.")
        return

    context.user_data["telegram_agent_mode"] = False

    await update.message.reply_text(
        "Режим Telegram-агента выключен."
    )


async def run_telegram_agent(
    update: Update,
    question: str
) -> None:
    """Выполняет запрос к Telegram-агенту."""

    status = await update.message.reply_text(
        "🔎 Ищу информацию в разрешённых Telegram-чатах..."
    )

    try:
        user = await asyncio.to_thread(
            get_user,
            update.effective_user.id
        )
        message_limit = (
            user.get(
                "telegram_history_limit",
                DEFAULT_TELEGRAM_MESSAGE_LIMIT,
            )
            if user else DEFAULT_TELEGRAM_MESSAGE_LIMIT
        )

        answer = await ask_telegram_agent(
            question,
            message_limit=message_limit,
        )

        await status.edit_text(
            answer[:4000] if answer else "Агент не вернул ответ."
        )

    except ValueError as error:
        await status.edit_text(f"Некорректный запрос: {error}")

    except Exception as error:
        print("Ошибка Telegram-агента:")
        traceback.print_exception(error)

        await status.edit_text(
            "⚠️ Не удалось выполнить запрос к Telegram-агенту.\n"
            f"Ошибка: {type(error).__name__}"
        )


async def handle_telegram_agent_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Перехватывает текст только в активном режиме агента."""

    if update.effective_user.id != TG_AGENT_OWNER_ID:
        return

    if not context.user_data.get("telegram_agent_mode"):
        return

    question = (update.message.text or "").strip()

    if not question:
        return

    await run_telegram_agent(update, question)

    # Не передаём этот запрос обычному обработчику календаря и заметок.
    raise ApplicationHandlerStop


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Любая необработанная ошибка: в консоль, а пользователю короткий ответ."""
    traceback.print_exception(context.error, file=sys.stderr)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("⚠️ Внутренняя ошибка, попробуй ещё раз.")
        except Exception:
            pass


async def _post_init(application) -> None:
    application.bot_data["cleanup_task"] = asyncio.create_task(daily_cleanup_loop())


async def _post_shutdown(application) -> None:
    task = application.bot_data.get("cleanup_task")
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def main() -> None:
    if not TOKEN:
        raise RuntimeError("Нет TG_BOT_TOKEN в .env")
    init_db()
    archive_expired_notes()
    removed = cleanup_stale_reservations()
    if removed:
        print(f"Удалено зависших резервов: {removed}")

    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .concurrent_updates(True)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    print("start")
    app.bot_data["ai_sem"] = AI_SEM              # общий семафор для всех режимов
    app.add_handler(build_onboarding_handler())    
    app.add_handler(build_setconfig_handler())   

    app.add_handler(build_note_handler()) 
    app.add_handler(build_notes_handler())       
    for handler in build_telegram_access_handlers():
        app.add_handler(handler)

    app.add_handler(CommandHandler("whoami", whoami))
    app.add_handler(CommandHandler("clear_calendar", clear_calendar))

    app.add_handler(CommandHandler("telegram_agent", telegram_agent_start))
    app.add_handler(CommandHandler("telegram_agent_off", telegram_agent_stop))

    private = filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & private,
            handle_telegram_agent_message
        ),
        group=-1
    )

    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.PHOTO) & ~filters.COMMAND & private,
            handle_message
        )
    )

    app.add_handler(
        MessageHandler(
            ~filters.TEXT & ~filters.COMMAND & private,
            handle_not_text
        )
    )
    app.add_error_handler(on_error)
    app.run_polling()


if __name__ == "__main__":
    main()