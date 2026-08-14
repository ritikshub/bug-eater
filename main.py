"""Bug Eater — Telegram bug reports in, Jira tickets out.

Flow: Telegram -> POST /webhook -> python-telegram-bot handler ->
download photo to memory -> create Jira issue -> attach image -> reply.
No image analysis, no disk writes.
"""

from __future__ import annotations

import io
import logging
import re
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Request, Response
from telegram import Message, Update
from telegram.constants import ChatType
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import settings
from jira_service import JiraService

logging.basicConfig(
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("bug-eater")

# Jira caps summaries at 255 characters.
MAX_SUMMARY_LENGTH = 255

WELCOME_TEMPLATE = (
    "🐛 Bug Eater is hungry.\n\n"
    "Send me a screenshot with a caption describing the bug and I'll open a "
    f"{settings.jira_issue_type} in {settings.jira_project_key} with the image attached.\n\n"
    "The first line of your caption becomes the ticket summary; the rest becomes "
    "the description. Text-only reports work too.\n\n"
    "*In a group* I stay quiet unless you ask me directly — @{bot} in the caption, "
    "/bug, or a reply to one of my messages. In a direct chat just send the "
    "screenshot."
)

jira_service = JiraService(
    server_url=settings.jira_server_url,
    user_email=settings.jira_user_email,
    api_token=settings.jira_api_token,
    project_key=settings.jira_project_key,
    issue_type=settings.jira_issue_type,
    assignee_account_id=settings.jira_assignee_account_id,
)


# --------------------------------------------------------------------------- #
# Telegram handlers
# --------------------------------------------------------------------------- #
def _build_summary(text: str, reporter: str) -> str:
    """First non-empty line of the report, trimmed to Jira's limit."""
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if not first_line:
        return f"Bug report from {reporter}"[:MAX_SUMMARY_LENGTH]
    if len(first_line) > MAX_SUMMARY_LENGTH:
        return first_line[: MAX_SUMMARY_LENGTH - 1] + "…"
    return first_line


def _build_description(text: str, message: Message, reporter: str) -> str:
    body = text.strip() or "_(no description provided)_"
    chat = message.chat
    return (
        f"{body}\n\n"
        "----\n"
        "Reported via Telegram (Bug Eater)\n"
        f"* Reporter: {reporter}\n"
        f"* Chat: {chat.title or chat.full_name or chat.id} (id {chat.id})\n"
        f"* Message ID: {message.message_id}\n"
        f"* Sent at: {message.date.isoformat()}"
    )


def _reporter_name(message: Message) -> str:
    user = message.from_user
    if user is None:
        return "unknown"
    return f"@{user.username}" if user.username else user.full_name


async def _download_largest_photo(message: Message) -> tuple[io.BytesIO, str] | None:
    """Pull the highest-resolution photo straight into memory. Never touches disk."""
    if not message.photo:
        return None

    largest = message.photo[-1]  # Telegram orders PhotoSize ascending by resolution
    telegram_file = await largest.get_file()

    buffer = io.BytesIO()
    await telegram_file.download_to_memory(buffer)
    buffer.seek(0)

    extension = "jpg"
    if telegram_file.file_path and "." in telegram_file.file_path.rsplit("/", 1)[-1]:
        extension = telegram_file.file_path.rsplit(".", 1)[-1].lower()
    filename = f"telegram-{message.message_id}.{extension}"

    logger.info(
        "Downloaded photo %s (%d bytes) into memory", filename, buffer.getbuffer().nbytes
    )
    return buffer, filename


def _is_directed_at_bot(message: Message, bot_username: str | None) -> bool:
    """True when a group message explicitly asks the bot to act.

    Groups are shared spaces: without this, ordinary chatter would become Jira
    tickets. A report counts as directed at us if it @-mentions the bot, is a
    reply to something the bot said, or uses the /bug command.
    """
    body = message.caption or message.text or ""
    if bot_username and f"@{bot_username}".lower() in body.lower():
        return True

    replied = message.reply_to_message
    if replied is not None and replied.from_user is not None and replied.from_user.is_bot:
        return True

    return body.lstrip().lower().startswith("/bug")


def _strip_trigger(text: str, bot_username: str | None) -> str:
    """Drop the @mention / /bug prefix so it never leaks into the Jira summary."""
    cleaned = text
    if bot_username:
        cleaned = re.sub(rf"@{re.escape(bot_username)}\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^\s*/bug(@\S+)?\b", " ", cleaned, flags=re.IGNORECASE)
    # Collapse the whitespace the removal leaves behind, per line.
    return "\n".join(" ".join(line.split()) for line in cleaned.splitlines()).strip()


async def _acknowledge(message: Message) -> None:
    """Instant 👀 on the report itself. Best-effort: reactions need permissions
    the bot may not have, and a missing emoji must never block ticket creation."""
    try:
        await message.set_reaction("👀")
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not react to message %s: %s", message.message_id, exc)


async def handle_bug_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return

    in_private = message.chat.type == ChatType.PRIVATE
    if not in_private and not _is_directed_at_bot(message, context.bot.username):
        # Someone else's conversation — stay out of it.
        return

    raw = (message.caption or message.text or "").strip()
    text = raw if in_private else _strip_trigger(raw, context.bot.username)
    reporter = _reporter_name(message)

    await _acknowledge(message)
    status = await message.reply_text("👀 Got it — filing this as a Bug in PAL…")

    image: io.BytesIO | None = None
    try:
        photo = await _download_largest_photo(message)
        filename = "screenshot.jpg"
        if photo is not None:
            image, filename = photo

        issue_key = await jira_service.create_bug(
            summary=_build_summary(text, reporter),
            description=_build_description(text, message, reporter),
            image=image,
            filename=filename,
        )
    except Exception:  # noqa: BLE001 — surface any failure to the reporter
        logger.exception("Failed to create Jira ticket for message %s", message.message_id)
        await status.edit_text(
            "❌ Could not create the Jira ticket. The error has been logged — "
            "please try again or ping an admin."
        )
        return
    finally:
        if image is not None:
            image.close()

    await status.edit_text(
        f"✅ Ticket created successfully: {issue_key}\n{settings.browse_url(issue_key)}"
    )


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(
            WELCOME_TEMPLATE.format(bot=context.bot.username)
        )


async def handle_unsupported(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    # Same gate as the report handler: never nag a group that didn't address us.
    if message.chat.type != ChatType.PRIVATE and not _is_directed_at_bot(
        message, context.bot.username
    ):
        return
    await message.reply_text(
        "🤔 I only understand photos and text. Send a screenshot with a caption "
        "describing the bug."
    )


async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception("Unhandled error while processing update", exc_info=context.error)


def build_telegram_app() -> Application:
    # updater(None) => PTB will not poll; updates arrive from the FastAPI webhook.
    application = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .updater(None)
        .build()
    )

    application.add_handler(CommandHandler(["start", "help"], handle_start))
    application.add_handler(CommandHandler("bug", handle_bug_report))
    application.add_handler(
        MessageHandler(filters.PHOTO | (filters.TEXT & ~filters.COMMAND), handle_bug_report)
    )
    application.add_handler(
        MessageHandler(~filters.StatusUpdate.ALL & ~filters.COMMAND, handle_unsupported)
    )
    application.add_error_handler(handle_error)
    return application


telegram_app = build_telegram_app()


# --------------------------------------------------------------------------- #
# FastAPI
# --------------------------------------------------------------------------- #
@asynccontextmanager
async def lifespan(_: FastAPI):
    await jira_service.connect()

    await telegram_app.initialize()
    await telegram_app.bot.set_webhook(
        url=settings.webhook_endpoint,
        secret_token=settings.telegram_webhook_secret or None,
        allowed_updates=Update.ALL_TYPES,
        # Keep anything Telegram queued while we were restarting — a dropped
        # update is a bug report that silently never became a ticket.
        drop_pending_updates=False,
    )
    await telegram_app.start()
    logger.info("Webhook registered at %s", settings.webhook_endpoint)

    try:
        yield
    finally:
        await telegram_app.stop()
        # On a rolling deploy the new instance registers the webhook before the
        # old one shuts down, so tearing it down here would deafen the live bot.
        # Only do it for local runs, where the tunnel URL dies with the process.
        if settings.delete_webhook_on_shutdown:
            await telegram_app.bot.delete_webhook()
            logger.info("Webhook deleted")
        await telegram_app.shutdown()
        await jira_service.close()
        logger.info("Webhook removed, shutdown complete")


app = FastAPI(
    title="Bug Eater",
    description="Telegram bug reports → Jira tickets with the screenshot attached.",
    version="1.0.0",
    lifespan=lifespan,
)


@app.post("/webhook")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: Annotated[str | None, Header()] = None,
) -> Response:
    if (
        settings.telegram_webhook_secret
        and x_telegram_bot_api_secret_token != settings.telegram_webhook_secret
    ):
        raise HTTPException(status_code=HTTPStatus.FORBIDDEN, detail="Invalid secret token")

    update = Update.de_json(await request.json(), telegram_app.bot)
    if update is not None:
        # Queue it and return 200 immediately — Telegram retries on slow responses.
        await telegram_app.update_queue.put(update)
    return Response(status_code=HTTPStatus.OK)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "project": settings.jira_project_key}
