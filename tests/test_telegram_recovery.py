import asyncio

from app.config import TelegramConfig
from app.telegram import RECREATE_AFTER_ERRORS, TelegramBot, TelegramError


def make_bot():
    return TelegramBot(TelegramConfig(bot_token="t", proxy_url="http://proxy:3128", timeout=1))


def test_client_recreated_after_repeated_network_errors():
    async def scenario():
        bot = make_bot()
        first = bot._client
        for _ in range(RECREATE_AFTER_ERRORS):
            await bot._on_network_error("test")
        assert bot._client is not first
        await bot.close()

    asyncio.run(scenario())


def test_client_kept_on_single_error():
    async def scenario():
        bot = make_bot()
        first = bot._client
        await bot._on_network_error("test")
        assert bot._client is first
        await bot.close()

    asyncio.run(scenario())


def test_hanging_request_raises_instead_of_freezing():
    class HangingClient:
        async def post(self, *args, **kwargs):
            await asyncio.sleep(30)

    async def scenario():
        bot = make_bot()
        bot._client = HangingClient()
        try:
            await bot._call("getMe", hard_timeout=0.2)
        except TelegramError as exc:
            assert "getMe" in str(exc)
        else:
            raise AssertionError("TelegramError expected")

    asyncio.run(scenario())
