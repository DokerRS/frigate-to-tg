import asyncio

from app.bot import WATCHDOG_FATAL_ROUNDS, AlertBot
from app.config import AlertsConfig, AppConfig, FrigateConfig, GroupsConfig, Route, TelegramConfig


class FakeTG:
    def __init__(self):
        self.last_ok_monotonic = 0.0
        self.recreates = 0

    async def recreate_client(self):
        self.recreates += 1


def make_bot():
    cfg = AppConfig(
        frigate=FrigateConfig(url="http://frigate:5000"),
        telegram=TelegramConfig(bot_token="t"),
        alerts=AlertsConfig(),
        groups=GroupsConfig(from_frigate=False),
        routes=[Route(chat_id=-1)],
    )
    tg = FakeTG()
    bot = AlertBot(cfg, frigate=None, tg=tg, router=None)  # type: ignore[arg-type]
    return bot, tg


def test_watchdog_recreates_client_when_stale():
    async def scenario():
        bot, tg = make_bot()
        task = asyncio.create_task(bot._watchdog_loop(check_interval=0.01, stale_after=0.0))
        await asyncio.sleep(0.2)
        assert tg.recreates >= 1
        bot.request_stop()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(scenario())


def test_watchdog_exits_after_uneffective_recreates():
    async def scenario():
        bot, tg = make_bot()
        task = asyncio.create_task(bot._watchdog_loop(check_interval=0.01, stale_after=0.0))
        await asyncio.wait_for(task, timeout=2)
        assert tg.recreates >= WATCHDOG_FATAL_ROUNDS - 1
        assert bot._fatal
        assert bot._stop.is_set()

    asyncio.run(scenario())


def test_watchdog_idle_when_healthy():
    import time

    async def scenario():
        bot, tg = make_bot()
        tg.last_ok_monotonic = time.monotonic()
        task = asyncio.create_task(bot._watchdog_loop(check_interval=0.01, stale_after=5))
        await asyncio.sleep(0.1)
        assert tg.recreates == 0
        bot.request_stop()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(scenario())
