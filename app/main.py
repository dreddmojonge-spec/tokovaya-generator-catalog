import asyncio
from contextlib import asynccontextmanager
import logging
import mimetypes
import os
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StringConstraints

from .catalog import PRODUCTS
from .storage import KeyConflict, Store

ROOT = Path(__file__).resolve().parents[1]
logger = logging.getLogger("uvicorn.error")


class LeadForm(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    product_id: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    name: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    contact: Annotated[str, StringConstraints(min_length=3, max_length=120)]


def invalid(message):
    return JSONResponse({"error": "validation", "message": message}, status_code=422)


async def supervise_bot(store, token, manager_id):
    from .telegram_bot import run_bot

    while True:
        try:
            await run_bot(store, token, manager_id)
        except Exception as error:
            # Telegram exceptions may contain request URLs or contact details.
            logger.error("Сервис Telegram перезапустится через 10 секунд (%s).", type(error).__name__)
        await asyncio.sleep(10)


def create_app(db_path=None, *, bot_token="", manager_id=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.store = Store(db_path or ROOT / "data" / "leads.sqlite3")
        task = None
        if bot_token:
            task = asyncio.create_task(supervise_bot(app.state.store, bot_token, manager_id))
        else:
            logger.info("Telegram отключён. Новые заявки сохраняются в очереди SQLite.")
        try:
            yield
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app = FastAPI(title="Каталог генераторов", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        field = exc.errors()[0]["loc"][-1]
        messages = {
            "name": "Проверьте имя (от 1 до 80 символов).",
            "contact": "Проверьте контакт (от 3 до 120 символов).",
            "product_id": "Выберите модель из каталога.",
            "Idempotency-Key": "Не удалось определить попытку отправки. Повторите заявку.",
        }
        return invalid(messages.get(field, "Проверьте поля заявки."))

    @app.get("/api/products")
    def products():
        return {"items": list(PRODUCTS.values())}

    @app.post("/api/leads", status_code=201, responses={200: {}, 409: {}, 422: {}})
    def create_lead(form: LeadForm, request_key: Annotated[UUID, Header(alias="Idempotency-Key")]):
        if form.product_id not in PRODUCTS:
            return invalid("Выберите модель из каталога.")
        if not form.name.isprintable() or not form.contact.isprintable():
            return invalid("Введите имя и контакт без управляющих символов.")
        try:
            row, created = app.state.store.create_lead(str(request_key), form.product_id, form.name, form.contact)
        except KeyConflict:
            return JSONResponse({"error": "key_conflict"}, status_code=409)
        return JSONResponse(
            {"id": row["id"], "status": row["status"]},
            status_code=201 if created else 200,
        )

    mimetypes.add_type("image/webp", ".webp")
    app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="catalog")
    return app


def configured_app():
    from aiogram.utils.token import validate_token
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    token = os.environ.get("BOT_TOKEN", "").strip()
    manager = os.environ.get("MANAGER_ID", "").strip()
    if token or manager:
        if not (token and manager.isascii() and manager.isdigit() and 0 < int(manager) < 2**63):
            raise ValueError("Для Telegram укажите BOT_TOKEN и числовой MANAGER_ID в .env.")
        validate_token(token)
    return create_app(os.environ.get("DATABASE_PATH"), bot_token=token, manager_id=int(manager) if manager else None)
