import asyncio
from telegram_client.client import TelegramUserClient


async def main():
    telegram = TelegramUserClient()

    try:
        await telegram.authorize()

    except Exception as error:
        print(
            f"Ошибка авторизации: "
            f"{type(error).__name__}: {error}"
        )

    finally:
        await telegram.disconnect()


if __name__ == "__main__":
    asyncio.run(main())