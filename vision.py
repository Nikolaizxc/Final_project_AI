from datetime import datetime
from typing import Literal, Optional

from google.genai import types
from pydantic import BaseModel

from extract import client, MODELS, WEEKDAYS      # тот же клиент и список дней, что в extract.py
from quality_reply import check
from guard import check_message

VISION_MODELS = MODELS        # оставь только модели, которые принимают изображения
MIN_QUALITY = 0.6
GUARD_METHODS = ("svd_lr", "svd_knn")


def _get_guard_key(text: str) -> int:
    """Самый строгий ключ защиты: 1 — опасно, 2 — подозрительно, 3 — безопасно."""
    return min(check_message(text, method)["flag"] for method in GUARD_METHODS)


class ImageEvent(BaseModel):          # то, что пойдёт в БД и календарь
    type: Literal["deadline", "event"]
    subject: Optional[str]
    date: Optional[str]               # YYYY-MM-DD
    time: Optional[str]               # HH:MM
    summary: str
    confidence: float


class ImageNote(BaseModel):           # то, что пойдёт в notes.md
    subject: Optional[str]
    text: str                         # например, список тем
    valid_until: Optional[str]        # YYYY-MM-DD, когда заметка перестаёт быть нужной


class ImageResult(BaseModel):
    kind: Literal["schedule", "announcement", "notes", "other", "unreadable"]
    transcription: str                # весь прочитанный с картинки текст
    events: list[ImageEvent]
    notes: list[ImageNote]


SYSTEM_IMAGE = """Ты разбираешь изображения из студенческого чата: скриншоты сообщений,
расписания, объявления.

Сначала дословно перепиши весь читаемый текст в transcription.
Определи kind:
- schedule: расписание занятий;
- announcement: объявление или сообщение с датами и заданиями;
- notes: конспект или список тем без дат;
- other: изображение без учебного содержания;
- unreadable: текст не читается.

Затем раздели содержание на два списка.
events: всё, что имеет дату или время и требует действия (экзамен, зачёт, пара,
срок сдачи). type=event для занятий и экзаменов, deadline для сроков сдачи.
notes: материал для запоминания, который не событие: темы к экзамену, список
литературы, требования. Один блок на предмет. В text перечисли пункты полностью.
valid_until: если заметка актуальна до даты события (например, темы до экзамена),
поставь эту дату, иначе null.

Правила:
- Ничего не придумывай. Если дата, время или предмет не видны или не читаются,
  ставь null и снижай confidence. Если текст не читается совсем, kind=unreadable
  и пустые списки.
- Даты в формате YYYY-MM-DD, время HH:MM (24 часа). Если год не указан, бери
  ближайшую будущую дату относительно сегодняшней, которую я пришлю.
- Названия предметов бери из текста, исправляй только явные опечатки.
- Подпись пользователя к картинке учитывай как контекст, но данные бери из изображения.
- confidence от 0 до 1; ниже 0.7, если что-то неразборчиво или двусмысленно.
"""


def _ask_image(model: str, image: bytes, mime_type: str, prompt: str, caption: str) -> dict:
    response = client.models.generate_content(
        model=model,
        contents=[types.Part.from_bytes(data=image, mime_type=mime_type), prompt],
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_IMAGE,
            response_mime_type="application/json",
            response_schema=ImageResult,
        ),
    )
    data = ImageResult.model_validate_json(response.text).model_dump()

    for ev in data["events"]:                       # проверка форматов
        if ev["date"]:
            datetime.strptime(ev["date"], "%Y-%m-%d")
        if ev["time"]:
            datetime.strptime(ev["time"], "%H:%M")
    for n in data["notes"]:
        if n["valid_until"]:
            datetime.strptime(n["valid_until"], "%Y-%m-%d")

    # согласованность: summary должен опираться на прочитанный текст и подпись
    source = f"{caption} {data['transcription']}"
    if data["kind"] not in ("other", "unreadable"):
        for ev in data["events"]:
            ev["quality_score"] = check(source, [ev["summary"]])
            if ev["quality_score"] < MIN_QUALITY:
                raise ValueError(f"summary не опирается на текст картинки ({ev['quality_score']:.2f})")

    data["model"] = model
    return data


def extract_from_image(image: bytes, mime_type: str = "image/jpeg",
                       caption: str = "", tz=None, models: list[str] | None = None) -> dict:
    """Возвращает словарь: kind, transcription, events, notes, model, guard_key.
    guard_key: 1 — опасный текст с картинки, 2 — подозрительный, 3 — безопасный.
    При полном провале: {'kind': 'error', 'reason': ..., 'events': [], 'notes': []}."""
    models = models or [VISION_MODELS["default"]]
    now = datetime.now(tz)
    prompt = (f"Сегодня {now:%Y-%m-%d}, {WEEKDAYS[now.weekday()]}.\n"
              f"Подпись пользователя: {caption or '(нет)'}\n"
              "Разбери изображение.")
    last_error = "неизвестная ошибка"

    for model in models:                            # один запрос на модель
        print(model)
        try:
            result = _ask_image(model, image, mime_type, prompt, caption)
        except Exception as e:
            last_error = f"{model}: {type(e).__name__}: {e}"
            print(last_error)
            continue

        guard_key = _get_guard_key(result["transcription"])
        result["guard_key"] = guard_key
        match guard_key:
            case 1:
                result["kind"] = "danger"
                result["events"] = []
                result["notes"] = []
            case 2:
                result["kind"] = "clarify"
                result["events"] = []
                result["notes"] = []
            case 3:
                pass

        return result
    return {"kind": "error", "reason": last_error, "events": [], "notes": []}