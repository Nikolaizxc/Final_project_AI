import asyncio
import os
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Модули extract.py/embeddings.py требуют ключ Gemini уже на этапе импорта.
os.environ.setdefault("API_TOKEN", "test-token")
os.environ.setdefault("SEC_KEY", Fernet.generate_key().decode())


@pytest.fixture(autouse=True)
def fresh_session_lock(monkeypatch):
    """Свежий общий lock на каждый тест, чтобы не зависеть от event loop других тестов."""
    import telegram_client.client as client_module

    lock = asyncio.Lock()
    monkeypatch.setattr(client_module, "TELEGRAM_SESSION_LOCK", lock)

    import telegram_access_ui as ui_module

    monkeypatch.setattr(ui_module, "TELEGRAM_SESSION_LOCK", lock)
    return lock


@pytest.fixture
def access_db(tmp_path, monkeypatch):
    """Изолированная БД разрешённых Telegram-чатов."""
    import telegram_client.access as access

    monkeypatch.setattr(access, "DB_PATH", tmp_path / "telegram_access.db")
    return access
