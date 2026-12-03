"""Telegram delivery and private manager actions for the equipment catalogue."""

import asyncio
import logging
import re
import sqlite3
from contextlib import suppress

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from .storage import Store


logger = logging.getLogger(__name__)
STATUSES = {"new": "Новая", "in_progress": "В работе", "closed": "Закрыта"}
TRANSITIONS = {"take": ("new", "in_progress"), "close": ("in_progress", "closed")}
PAGE_SIZE = 8
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def card_text(lead: dict) -> str:
    return (
        f"Заявка №{lead['id']}\n"
        f"{lead['product_name']}\n\n"
        f"Имя: {lead['name']}\n"
        f"Контакт: {lead['contact']}\n\n"
        f"Статус: {STATUSES[lead['status']]}"
    )


def card_keyboard(lead: dict) -> InlineKeyboardMarkup | None:
    actions = {"new": ("В работу", "take"), "in_progress": ("Закрыть", "close")}
    action = actions.get(lead["status"])
    if not action:
        return None
    label, code = action
    button = InlineKeyboardButton(text=label, callback_data=f"lead:{code}:{lead['id']}")
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


async def send_card(bot: Bot, manager_id: int, lead: dict) -> None:
    await bot.send_message(
        manager_id, card_text(lead), reply_markup=card_keyboard(lead),
        parse_mode=None, link_preview_options=NO_PREVIEW,
    )


async def deliver_one(store: Store, bot: Bot, manager_id: int) -> bool:
    """Try one leased notification. The lead is durable before this function runs."""
    lead = await asyncio.to_thread(store.claim_notification)
    if not lead:
        return False
    try:
        await send_card(bot, manager_id, lead)
    except (TelegramAPIError, OSError, asyncio.TimeoutError) as error:
        delay = min(300, 5 * 2 ** min(lead["attempts"] - 1, 6))
        if isinstance(error, TelegramRetryAfter):
            delay = error.retry_after
        await asyncio.to_thread(
            store.retry_notification, lead["id"], lead["lease_token"], max(1, delay)
        )
        logger.warning("Telegram delivery deferred for lead %s (%s)", lead["id"], type(error).__name__)
    else:
        await asyncio.to_thread(store.finish_notification, lead["id"], lead["lease_token"])
    return True


async def _delivery_loop(store: Store, bot: Bot, manager_id: int) -> None:
    while True:
        try:
            await deliver_one(store, bot, manager_id)
        except sqlite3.OperationalError:
            # A retained lease becomes available again if acknowledging it was interrupted.
            logger.exception("Unable to process the notification queue")
        await asyncio.sleep(1)


async def _show_new(store: Store, bot: Bot, manager_id: int, before_id: int | None = None) -> None:
    leads = await asyncio.to_thread(store.list_new, PAGE_SIZE + 1, before_id)
    if not leads:
        await bot.send_message(manager_id, "Новых заявок нет.")
        return
    rows = [
        [InlineKeyboardButton(text=f"№{lead['id']} · {lead['product_name']}",
                              callback_data=f"lead:view:{lead['id']}")]
        for lead in leads[:PAGE_SIZE]
    ]
    if len(leads) > PAGE_SIZE:
        cursor = leads[PAGE_SIZE - 1]["id"]
        rows.append([InlineKeyboardButton(text="Ещё заявки", callback_data=f"lead:page:{cursor}")])
    await bot.send_message(manager_id, "Новые заявки", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


def build_dispatcher(store: Store, manager_id: int) -> Dispatcher:
    dispatcher = Dispatcher(disable_fsm=True)

    def is_manager(message: Message, user_id: int) -> bool:
        return user_id == manager_id and message.chat.id == manager_id and message.chat.type == "private"

    @dispatcher.message(Command("start", "new"))
    async def list_leads(message: Message, bot: Bot) -> None:
        if not message.from_user or not is_manager(message, message.from_user.id):
            return
        await _show_new(store, bot, manager_id)

    @dispatcher.callback_query()
    async def select_action(query: CallbackQuery, bot: Bot) -> None:
        message = query.message
        if not isinstance(message, Message) or not is_manager(message, query.from_user.id):
            await query.answer("Доступ только для менеджера.", show_alert=True)
            return
        match = re.fullmatch(r"lead:(view|page|take|close):([1-9][0-9]{0,18})", query.data or "")
        if not match or int(match[2]) > 2**63 - 1:
            await query.answer("Кнопка недействительна.", show_alert=True)
            return
        action, lead_id = match[1], int(match[2])
        if action == "page":
            await query.answer()
            await _show_new(store, bot, manager_id, before_id=lead_id)
            return
        if action == "view":
            lead = await asyncio.to_thread(store.get_lead, lead_id)
        else:
            lead = await asyncio.to_thread(store.transition, lead_id, *TRANSITIONS[action])
        if not lead:
            await query.answer("Заявка не найдена.", show_alert=True)
            return
        if action == "view":
            await query.answer()
            await send_card(bot, manager_id, lead)
            return
        try:
            await message.edit_text(
                card_text(lead), reply_markup=card_keyboard(lead),
                parse_mode=None, link_preview_options=NO_PREVIEW,
            )
        except TelegramBadRequest as error:
            # A repeated or stale button can already be showing the current state.
            if "message is not modified" not in error.message.lower():
                raise
        await query.answer(STATUSES[lead["status"]])

    return dispatcher


async def run_bot(store: Store, token: str, manager_id: int) -> None:
    bot = Bot(token=token)
    dispatcher = build_dispatcher(store, manager_id)

    async def poll() -> None:
        while True:
            try:
                await dispatcher.start_polling(
                    bot, handle_signals=False, close_bot_session=False,
                    handle_as_tasks=False, allowed_updates=["message", "callback_query"],
                )
                return
            except (TelegramAPIError, OSError, asyncio.TimeoutError) as error:
                # getMe during startup can fail before aiogram enters its polling backoff.
                logger.warning("Telegram polling will retry (%s)", type(error).__name__)
                await asyncio.sleep(15)

    polling = asyncio.create_task(poll())
    delivery = asyncio.create_task(_delivery_loop(store, bot, manager_id))
    try:
        done, _ = await asyncio.wait((polling, delivery), return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        delivery.cancel()
        if not polling.done():
            with suppress(RuntimeError):
                await dispatcher.stop_polling()
        polling.cancel()
        await asyncio.gather(delivery, polling, return_exceptions=True)
        await bot.session.close()
