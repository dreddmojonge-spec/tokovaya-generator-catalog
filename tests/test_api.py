import asyncio
from pathlib import Path
import sqlite3
import tempfile
import unittest
from uuid import uuid4

import httpx
from aiogram import Bot

from app.main import create_app
from app.storage import Store
from app.telegram_bot import build_dispatcher, deliver_one
from tests.test_telegram import MANAGER, RecordingSession, callback_update


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "leads.sqlite3"
        self.app = create_app(self.path)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://catalog.test",
        ))
        self.headers = {"Idempotency-Key": str(uuid4())}
        self.form = {"product_id": "dg-60", "name": "  Ольга ", "contact": " olga@example.test "}

    async def post(self, **changes):
        return await self.client.post("/api/leads", headers=self.headers, json=self.form | changes)

    async def test_site_routes_and_catalog(self):
        for path in ("/", "/app.js", "/app.css"):
            self.assertEqual((await self.client.get(path)).status_code, 200)
        items = (await self.client.get("/api/products")).json()["items"]
        self.assertEqual([item["power_kw"] for item in items], [30, 60, 100])
        for item in items:
            asset = await self.client.get(f"/assets/{item['id']}.webp")
            self.assertEqual(asset.headers["Content-Type"], "image/webp")
            self.assertEqual(asset.content[8:12], b"WEBP")

    async def test_concurrent_retries_return_one_number_after_restart(self):
        replies = await asyncio.gather(*(self.post() for _ in range(8)))
        self.assertEqual(sorted(r.status_code for r in replies), [200] * 7 + [201])
        lead_id = replies[0].json()["id"]
        self.assertTrue(all(r.json() == {"id": lead_id, "status": "new"} for r in replies))
        reopened = Store(self.path)
        self.assertEqual(len(reopened.list_new()), 1)
        claimed = reopened.claim_notification()
        self.assertEqual((claimed["id"], claimed["name"], claimed["contact"]),
                         (lead_id, "Ольга", "olga@example.test"))
        reopened.finish_notification(lead_id, claimed["lease_token"])
        self.assertIsNone(reopened.claim_notification())
        conflict = await self.post(product_id="dg-100")
        self.assertEqual((conflict.status_code, conflict.json()), (409, {"error": "key_conflict"}))

    async def test_invalid_fields_and_key(self):
        for change in ({"name": " "}, {"contact": "  "}, {"contact": "x" * 121},
                       {"name": "x" * 81}, {"product_id": "missing"}, {"contact": 123}):
            response = await self.post(**change)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["error"], "validation")
        for headers in ({}, {"Idempotency-Key": "broken"}):
            response = await self.client.post("/api/leads", json=self.form, headers=headers)
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.app.state.store.list_new(), [])

    async def test_http_to_manager_card_and_close(self):
        response = await self.post()
        self.assertEqual(response.status_code, 201)
        lead_id = response.json()["id"]
        transport = RecordingSession()
        bot = Bot("123456:local-test", session=transport)
        self.addAsyncCleanup(bot.session.close)
        store = self.app.state.store
        dispatcher = build_dispatcher(store, MANAGER)
        self.assertTrue(await deliver_one(store, bot, MANAGER))
        card = transport.calls[-1]
        for value in (f"№{lead_id}", "Дизельный генератор ДГ-60", "Ольга", "olga@example.test"):
            self.assertIn(value, card.text)
        for label, target in (("В работу", "in_progress"), ("Закрыть", "closed")):
            button = card.reply_markup.inline_keyboard[0][0]
            self.assertEqual(button.text, label)
            await dispatcher.feed_update(bot, callback_update(button.callback_data, MANAGER))
            self.assertEqual(store.get_lead(lead_id)["status"], target)
            card = transport.calls[-2]
        self.assertIsNone(card.reply_markup)

    async def test_lead_rolls_back_if_queue_insert_fails(self):
        store = self.app.state.store
        with store.connection() as db:
            db.execute("""CREATE TRIGGER queue_failure BEFORE INSERT ON notifications
                          BEGIN SELECT RAISE(ABORT, 'unavailable'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            await self.post()
        self.assertEqual(store.list_new(), [])
        self.assertIsNone(store.claim_notification())

    async def test_expired_lease_survives_late_ack(self):
        lead_id = (await self.post()).json()["id"]
        store = self.app.state.store
        first = store.claim_notification()
        self.assertIsNone(store.claim_notification())
        # Simulate process death and the expiration of its notification lease.
        with store.connection(write=True) as db:
            db.execute("UPDATE notifications SET available_at=0 WHERE lead_id=?", (lead_id,))
        second = Store(self.path).claim_notification()
        store.finish_notification(lead_id, first["lease_token"])
        store.retry_notification(lead_id, first["lease_token"], 0)
        self.assertIsNone(store.claim_notification())
        store.retry_notification(lead_id, second["lease_token"], 0)
        self.assertEqual(store.claim_notification()["attempts"], 3)
