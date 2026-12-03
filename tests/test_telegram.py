"""Exercise the real aiogram dispatcher through a local Bot API transport."""

import asyncio
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import AnswerCallbackQuery, EditMessageText, GetMe, GetUpdates, SendMessage
from aiogram.types import Message, Update, User

from app.storage import Store
from app.telegram_bot import PAGE_SIZE, build_dispatcher, deliver_one, run_bot


MANAGER = 3001


class RecordingSession(BaseSession):
    """Accept Bot API methods in memory and retain their original aiogram objects."""

    def __init__(self):
        super().__init__()
        self.calls = []
        self.fail_next_send = False
        self.unchanged_edit = False

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        raise AssertionError("Unexpected file download")
        yield b""

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, GetMe):
            return User(id=bot.id, is_bot=True, first_name="Каталог", username="catalog_demo_bot")
        if isinstance(method, AnswerCallbackQuery):
            return True
        if isinstance(method, (SendMessage, EditMessageText)):
            if self.fail_next_send and isinstance(method, SendMessage):
                self.fail_next_send = False
                raise TelegramRetryAfter(method=method, message="Retry after 1 second", retry_after=1)
            if self.unchanged_edit and isinstance(method, EditMessageText):
                raise TelegramBadRequest(method=method, message="Bad Request: message is not modified")
            return Message(
                message_id=getattr(method, "message_id", len(self.calls)), date=1700000000,
                chat={"id": method.chat_id, "type": "private"}, text=method.text,
                reply_markup=method.reply_markup,
            ).as_(bot)
        raise AssertionError(f"Unexpected method {method.__class__.__name__}")


def _message(user_id: int, chat_id: int | None, message_id: int) -> dict:
    identifier = user_id if chat_id is None else chat_id
    return {
        "message_id": message_id, "date": 1700000000,
        "from": {"id": user_id, "is_bot": False, "first_name": "Менеджер"},
        "chat": {"id": identifier, "type": "group" if identifier < 0 else "private"},
    }


def command_update(text: str, user_id: int, chat_id: int | None = None) -> Update:
    message = _message(user_id, chat_id, 2)
    message["text"] = text
    return Update.model_validate({"update_id": 1, "message": message})


def callback_update(data: str, user_id: int, chat_id: int | None = None, message_id: int = 10) -> Update:
    message = _message(user_id, chat_id, message_id)
    return Update.model_validate({
        "update_id": 2, "callback_query": {
            "id": "callback-2", "from": message["from"], "message": message,
            "chat_instance": "sample", "data": data,
        },
    })


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"
        self.store = Store(self.path)
        self.session = RecordingSession()
        self.bot = Bot("123456:local-test", session=self.session)
        self.addAsyncCleanup(self.bot.session.close)
        self.dispatcher = build_dispatcher(self.store, MANAGER)

    def create_lead(self):
        lead, created = self.store.create_lead(str(uuid.uuid4()), "dg-60", "Алексей", "demo@example.test")
        self.assertTrue(created)
        return lead

    async def press(self, data, user_id=MANAGER, chat_id=None):
        await self.dispatcher.feed_update(self.bot, callback_update(data, user_id, chat_id))

    async def test_delivery_status_and_repeated_buttons(self):
        lead = self.create_lead()
        self.assertTrue(await deliver_one(self.store, self.bot, MANAGER))
        card = self.session.calls[-1]
        self.assertIsInstance(card, SendMessage)
        self.assertEqual(card.chat_id, MANAGER)
        for value in (f"№{lead['id']}", lead["product_name"], lead["name"], lead["contact"], "Новая"):
            self.assertIn(value, card.text)
        take = card.reply_markup.inline_keyboard[0][0]
        self.assertEqual(take.text, "В работу")
        await self.press(f"lead:close:{lead['id']}")
        self.assertEqual(self.store.get_lead(lead["id"])["status"], "new")
        await self.press(take.callback_data)
        self.assertEqual(self.store.get_lead(lead["id"])["status"], "in_progress")
        edited = self.session.calls[-2]
        self.assertIsInstance(edited, EditMessageText)
        self.assertIn("В работе", edited.text)
        close = edited.reply_markup.inline_keyboard[0][0]
        self.assertEqual(close.text, "Закрыть")
        self.session.unchanged_edit = True
        await self.press(take.callback_data)
        self.session.unchanged_edit = False
        await self.press(close.callback_data)
        self.assertIsNone(self.session.calls[-2].reply_markup)
        for data in (close.callback_data, take.callback_data):
            await self.press(data)
            self.assertEqual(self.store.get_lead(lead["id"])["status"], "closed")
        self.assertFalse(await deliver_one(self.store, self.bot, MANAGER))

    async def test_private_manager_only(self):
        lead = self.create_lead()
        action = f"lead:take:{lead['id']}"
        for actor, chat in ((99, 99), (99, MANAGER), (MANAGER, -100)):
            self.session.calls.clear()
            await self.press(action, actor, chat)
            self.assertEqual(len(self.session.calls), 1)
            self.assertIsInstance(self.session.calls[0], AnswerCallbackQuery)
            self.assertTrue(self.session.calls[0].show_alert)
            self.assertEqual(self.store.get_lead(lead["id"])["status"], "new")
            await self.dispatcher.feed_update(self.bot, command_update("/new", actor, chat))
            self.assertEqual(len(self.session.calls), 1)

    async def test_new_command_pagination_and_view(self):
        leads = [self.create_lead() for _ in range(PAGE_SIZE + 2)]
        self.store.transition(leads[-1]["id"], "new", "in_progress")
        await self.dispatcher.feed_update(self.bot, command_update("/new", MANAGER))
        rows = self.session.calls[-1].reply_markup.inline_keyboard
        self.assertEqual(len(rows), PAGE_SIZE + 1)
        self.assertEqual(rows[0][0].callback_data, f"lead:view:{leads[-2]['id']}")
        await self.press(rows[-1][0].callback_data)
        last_page = self.session.calls[-1].reply_markup.inline_keyboard
        self.assertEqual(len(last_page), 1)
        await self.press(last_page[0][0].callback_data)
        self.assertIn(f"№{leads[0]['id']}", self.session.calls[-1].text)

    async def test_telegram_outage_and_restart(self):
        lead = self.create_lead()
        self.session.fail_next_send = True
        self.assertTrue(await deliver_one(self.store, self.bot, MANAGER))
        reopened = Store(self.path)
        self.assertEqual(reopened.get_lead(lead["id"])["status"], "new")
        self.assertFalse(await deliver_one(reopened, self.bot, MANAGER))
        await asyncio.sleep(1.1)
        self.assertTrue(await deliver_one(reopened, self.bot, MANAGER))
        self.assertEqual(self.session.calls[0].text, self.session.calls[-1].text)
        self.assertFalse(await deliver_one(reopened, self.bot, MANAGER))

    async def test_polling_delivery_and_shutdown(self):
        lead = self.create_lead()
        cards = asyncio.Queue()
        updates = asyncio.Queue()
        stopped = asyncio.Event()

        class PollingSession(RecordingSession):
            async def make_request(self, bot, method, timeout=None):
                if isinstance(method, GetUpdates):
                    return [await updates.get()]
                reply = await super().make_request(bot, method, timeout)
                if isinstance(method, (SendMessage, EditMessageText)):
                    await cards.put(method)
                return reply

            async def close(self):
                stopped.set()

        bot = Bot("123456:local-test", session=PollingSession())
        with patch("app.telegram_bot.Bot", return_value=bot):
            worker = asyncio.create_task(run_bot(self.store, "123456:local-test", MANAGER))
            try:
                card = await asyncio.wait_for(cards.get(), timeout=3)
                self.assertIn(f"№{lead['id']}", card.text)
                take = card.reply_markup.inline_keyboard[0][0]
                await updates.put(callback_update(take.callback_data, MANAGER))
                updated = await asyncio.wait_for(cards.get(), timeout=3)
                self.assertIn("В работе", updated.text)
            finally:
                worker.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(worker, timeout=3)
        self.assertTrue(stopped.is_set())
        self.assertEqual(self.store.get_lead(lead["id"])["status"], "in_progress")
