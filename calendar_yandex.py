'''
в этом файле написано ии: шаблон для заполнения ics строки, тесты и исключения ошибок
'''


import caldav #календарь
from caldav.lib import error as caldav_error  #обработка ошибок
from db import get_user #для тестов только 
from datetime import datetime, timedelta #перенос времени, не стал сам реализовывать, не стал делать перенос через полночь и через месяц, доверился профессионалам

from zoneinfo import ZoneInfo #для разных таймзон
from crypto import decrypt_secret #библиотека там внутри для кодировки паролей в бд

#класс для обработки ошибок календаря для записи в лог
class EventNotFound(Exception):
    """События с таким UID нет в календаре."""

#обработка неэкранированных элементов для ics текста(может вызвать ошибку если пользователь напишет например через ; несколько задач)
def esc(s: str) -> str:
    return (s.replace("\\", "\\\\").replace(";", "\\;")
             .replace(",", "\\,").replace("\r", "").replace("\n", "\\n"))

#создание ics текста, несколько раз используется, вынес в отд функцию
def create_ics(item, t_zne, id, lesson_timedelta):
    #print(id)
    summary = (item.get("summary") or "").strip()
    if not summary:
        raise ValueError("summary обязателен для события в календаре")
    if item["time"]:
        parsed_date = datetime.strptime(item["date"], "%Y-%m-%d").date()
        parsed_time = datetime.strptime(item["time"], "%H:%M").time()
        t_start = datetime.combine(parsed_date, parsed_time)
        t_end = t_start + timedelta(minutes=lesson_timedelta)
        ical_data = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "PRODID:-//TestStub//YandexCalDAV//RU\r\n"
            "BEGIN:VEVENT\r\n"
            f"UID:{id}@yandex.ru\r\n" 
            f"DTSTAMP:{datetime.now(ZoneInfo(t_zne)).strftime("%Y%m%dT%H%M%SZ")}\r\n"
            f"DTSTART;TZID={t_zne}:{t_start.strftime('%Y%m%dT%H%M%S')}\r\n"
            f"DTEND;TZID={t_zne}:{t_end.strftime('%Y%m%dT%H%M%S')}\r\n"
            f"SUMMARY:{item["subject"]}\r\n"
            f"DESCRIPTION:{esc(summary)}\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
    else:
        datastart = datetime.strptime(item["date"], "%Y-%m-%d").date()
        dataend = datastart + timedelta(days=1)
        ical_data = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "PRODID:-//TestStub//YandexCalDAV//RU\r\n"
            "BEGIN:VEVENT\r\n"
            f"UID:{id}@yandex.ru\r\n"
            f"DTSTAMP:{datetime.now(ZoneInfo(t_zne)).strftime("%Y%m%dT%H%M%SZ")}\r\n"
            f"DTSTART;VALUE=DATE:{datastart.strftime('%Y%m%d')}\r\n"
            f"DTEND;VALUE=DATE:{dataend.strftime('%Y%m%d')}\r\n"
            f"SUMMARY:{item["subject"]}\r\n"
            f"DESCRIPTION:{esc(summary)}\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
    return ical_data


#проверка при первом подключении, разделил на ошибку сети сервера, ошибка с логином и паролем, ошибку с отсутствием календаря. Тут можно было бы добавить проверку календарей zфункцией чтобы типо с одной ошибкой, но я не стал, не очень полезно мне кажется
def check_yandex(login: str, password: str, cal_name: str) -> tuple[bool, str]:
    try:
        with caldav.get_davclient(url="https://caldav.yandex.ru",
                                  username=login, password=password) as client:
            principal = client.get_principal()
            names = [c.name for c in principal.get_calendars() if c.name]

    except caldav_error.AuthorizationError:
        return False, "неверный логин или пароль приложения"

    except Exception as e:
        # сеть, таймаут, сбой сервера и тп
        return False, f"не удалось подключиться ({type(e).__name__})"

    if cal_name not in names:
        return False, f"календарь «{cal_name}» не найден. Есть такие: " + ", ".join(names)

    return True, ""


#создание событие
def create_event(user, item, id):
    
    ical_data = create_ics(item, user["timezone"], id, user["event_minutes"])

    with caldav.get_davclient(url="https://caldav.yandex.ru", username=user["yandex_login"],password=decrypt_secret(user["yandex_password"]) ) as client:
        principal = client.get_principal()
        calendars = principal.get_calendars()
        target_cal = next(
            (
                c for c in calendars
                if c.name == user["calendar_name"]
            ),
            None,
        )
        if not target_cal:
            raise RuntimeError(f"Рабочий календарь {user["calendar_name"]} не найден")
        
        event = target_cal.save_event(ical_data)
        url = str(event.url)

        print(f"Успешно создано! URL события: {url}")
        return url



#перенос события
def reschedule_event(user, item, id):
    ical_data = create_ics(item, user["timezone"], id, user["event_minutes"])
    with caldav.get_davclient(url="https://caldav.yandex.ru", username=user["yandex_login"],password=decrypt_secret(user["yandex_password"]) ) as client:
        principal = client.get_principal()
        calendars = principal.get_calendars()
        target_cal = next(
            (
                c for c in calendars
                if c.name == user["calendar_name"]
            ),
            None,
        )
        if not target_cal:
            raise RuntimeError(f"Рабочий календарь {user["calendar_name"]} не найден")
        event = target_cal.save_event(ical_data)
        print(f"Успешно создано! URL события: {event.url}")

#получить UID всех событий в рабочем календаре пользователя
def get_event_uids(user) -> set[str]:
    with caldav.get_davclient(url="https://caldav.yandex.ru", username=user["yandex_login"],password=decrypt_secret(user["yandex_password"]) ) as client:
        principal = client.get_principal()
        calendars = principal.get_calendars()
        target_cal = next(
            (
                c for c in calendars
                if c.name == user["calendar_name"]
            ),
            None,
        )
        if not target_cal:
            raise RuntimeError(f"Рабочий календарь {user['calendar_name']} не найден")
        uids = set()
        for event in target_cal.get_events():
            try:
                uid = str(event.icalendar_component.get("UID") or "").strip()
            except Exception:
                continue
            if uid.endswith("@yandex.ru"):
                uid = uid[:-len("@yandex.ru")]
            if uid:
                uids.add(uid)
        return uids


#удаелние события
def del_event(user, id):
    #print(user, id)
    with caldav.get_davclient(url="https://caldav.yandex.ru", username=user["yandex_login"],password=decrypt_secret(user["yandex_password"]) ) as client:
        principal = client.get_principal()
        calendars = principal.get_calendars()
        target_cal = next(
            (
                c for c in calendars
                if c.name == user["calendar_name"]
            ),
            None,
        )
        if not target_cal:
            raise RuntimeError(f"Рабочий календарь {user['calendar_name']} не найден")
        try:
            target_cal.get_event_by_uid(f"{id}@yandex.ru").delete()
        except caldav_error.NotFoundError as e:
            raise EventNotFound(f"Событие {id} не найдено в календаре") from e


#тесты 
if __name__ == "__main__":
    import os
    from dotenv import load_dotenv
    load_dotenv()
    YA_PASS = os.getenv("YA_PASSWD")
    YA_LOG = os.getenv("YA_LOGIN")
    
    #print(check_yandex(YA_LOG, YA_PASS, "Учеба"))
    #print(check_yandex(YA_LOG, YA_PASS, "Ext,f"))
    #print(check_yandex("YA_LOG", "YA_PASS", "Ext,f"))
    del_event(get_user(5438107051),"b2b60836-c6b3-4ea9-b172-7ec98e9d9a6f")
    #reshleude(,"d2699ac2-65af-463d-800a-d447cbcd26b5", )
    #create_event(get_user(5438107051),  {"type": "event", "subject": "история", "date": "2026-12-14", "time": "23:30","summary": "ТЕСТ через полночь", "confidence": 0.9})