EVENTS_FILE = "events.csv"
import os
import csv
import datetime
import caldav
import uuid 


def save_event(item: dict, original_text: str, received: datetime) -> None:
    is_new = not os.path.exists(EVENTS_FILE)
    with open(EVENTS_FILE, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["received", "type", "subject", "date", "summary", "time", "original"])
        w.writerow([received.strftime("%Y-%m-%d %H:%M"), item["type"],
                    item["subject"] or "", item["date"], item["summary"], item["time"],
                    original_text])


def check_yandex(login: str, password: str, calendar_name: str) -> tuple[bool, str]:
    try:
        with caldav.get_davclient(url="https://caldav.yandex.ru",
                                  username=login, password=password) as client:
            names = [c.name for c in client.get_principal().get_calendars() if c.name]
    except Exception as e:
        return False, f"не удалось войти ({type(e).__name__}). Проверь логин и пароль приложения."
    if calendar_name not in names:
        return False, "календарь не найден. Есть такие: " + ", ".join(names)
    return True, ""