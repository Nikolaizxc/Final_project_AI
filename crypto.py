#тесты ии
import os 
from dotenv import load_dotenv

from cryptography.fernet import Fernet, InvalidToken
load_dotenv()
key = os.getenv("SEC_KEY")
_fernet = Fernet(key)

class CryptoError(Exception):
    """Не удалось расшифровать данные (неверный ключ или повреждённая строка)."""

if not key:
    raise RuntimeError("Нет ключа шифрования(SEC_KEY) в .env")


def encrypt_secret(text: str):
    return _fernet.encrypt(text.encode("utf-8")).decode("utf-8")

    

def decrypt_secret(text: str):
    try:
        return _fernet.decrypt(text.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        raise CryptoError("не удалось расшифровать данные") from None #эта строчка также была написана ии, не совсем понял зачем


if __name__ == "__main__":
    print(decrypt_secret(encrypt_secret("привет")))
    
    a = encrypt_secret("hi")
    _fernet = Fernet(Fernet.generate_key().decode("utf-8"))
    decrypt_secret(a)
