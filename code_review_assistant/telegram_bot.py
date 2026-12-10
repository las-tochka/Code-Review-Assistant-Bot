import logging
import os
from functools import partial
from io import BytesIO

import httpx
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import InvalidToken, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .report_api import API_UNAVAILABLE, ReportError, fetch_report, parse_api_url
from .telegram_report import EXAMPLES, found_example_codes, html_text, prepare_reply

MAX_FILE_BYTES = 20 * 1024 * 1024
AWAITING_FILE_KEY = "awaiting_file"
AWAITING_ERROR_CODE_KEY = "awaiting_error_code"
LAST_REPORT_KEY = "last_report"
ERROR_CODE_HANDLED_UPDATE_KEY = "_error_code_handled_update_id"
UPLOAD_HINT = f"Отправьте один файл .py как документ. Максимальный размер — {MAX_FILE_BYTES // (1024 * 1024)} МиБ."
TOO_LARGE = f"Файл превышает лимит {MAX_FILE_BYTES // (1024 * 1024)} МиБ. Отправьте файл меньшего размера."
LOGGER = logging.getLogger(__name__)
BOT_DESCRIPTION = (
    "Помощник преподавателя для предварительной проверки лабораторных по Python. "
    "Проверяет синтаксис и оформление, показывает метрики функций и замечания по строкам. "
    + UPLOAD_HINT
)
INTRO = (
    "Отправьте файл .py на статическую проверку.\n\n"
    "Отчёт показывает результат проверки синтаксиса, замечания по оформлению "
    "и метрики функций. Если доступна оценка AI-авторства, она появится в отчёте."
)


def main_menu_keyboard():
    return ReplyKeyboardMarkup(
        [[
            KeyboardButton("📄 Описание"),
            KeyboardButton("❓ Пример ошибки"),
            KeyboardButton("📎 Отправить файл"),
        ]],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Отправьте .py документом",
    )


async def request_report(client, api_url, filename, content):
    payload = await fetch_report(client, api_url, filename, content)
    try:
        text, markdown = prepare_reply(payload)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        LOGGER.warning("Report API response does not match the report format")
        raise ReportError(API_UNAVAILABLE) from error
    return text, markdown, payload


async def configure_description(application: Application):
    try:
        await application.bot.set_my_description(description=BOT_DESCRIPTION)
    except TelegramError as error:
        LOGGER.warning(
            "Telegram bot description update failed (%s)", type(error).__name__
        )


async def show_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data[AWAITING_FILE_KEY] = False
    context.user_data[AWAITING_ERROR_CODE_KEY] = False
    context.user_data.pop(LAST_REPORT_KEY, None)
    await update.effective_message.reply_text(
        INTRO,
        parse_mode=ParseMode.HTML,
        reply_markup=main_menu_keyboard(),
        do_quote=True,
    )


async def show_upload_hint(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data[AWAITING_FILE_KEY] = False
    context.user_data[AWAITING_ERROR_CODE_KEY] = False
    handled_update_id = context.user_data.pop(ERROR_CODE_HANDLED_UPDATE_KEY, None)
    if handled_update_id == update.update_id:
        return
    await update.effective_message.reply_text(
        UPLOAD_HINT,
        reply_markup=main_menu_keyboard(),
        do_quote=True,
    )


async def reset_awaiting_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get(AWAITING_FILE_KEY) is not True:
        return
    context.user_data[AWAITING_FILE_KEY] = False
    await update.effective_message.reply_text(
        UPLOAD_HINT,
        reply_markup=main_menu_keyboard(),
        do_quote=True,
    )


async def handle_menu_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.text == "📄 Описание":
        await update.message.reply_text(
            INTRO,
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(),
            do_quote=True,
        )
    elif update.message.text == "❓ Пример ошибки":
        context.user_data[AWAITING_ERROR_CODE_KEY] = True
        await update.message.reply_text(
            "Пришлите номер ошибки, например N802 или E501.",
            reply_markup=main_menu_keyboard(),
            do_quote=True,
        )
        return
    elif update.message.text == "📎 Отправить файл":
        context.user_data[AWAITING_FILE_KEY] = True
        await update.message.reply_text(
            UPLOAD_HINT,
            reply_markup=main_menu_keyboard(),
            do_quote=True,
        )


def _format_example_block(code):
    example = EXAMPLES.get(code, EXAMPLES["MANUAL"])
    formatted_example = "\n".join(
        html_text(line) for line in example["example"].splitlines()
    )
    return (
        f"🔹 <b>{html_text(code)}</b> — {html_text(example['title'])}\n"
        f"{html_text(example['meaning'])}\n\n{formatted_example}"
    )


def _split_example_blocks(blocks, *, limit=4000):
    messages = []
    current_blocks = []
    current_length = 0
    for block in blocks:
        block_length = len(block.encode("utf-16-le")) // 2
        separator_length = 2 if current_blocks else 0
        if current_blocks and current_length + separator_length + block_length > limit:
            messages.append("\n\n".join(current_blocks))
            current_blocks = []
            current_length = 0
            separator_length = 0
        current_blocks.append(block)
        current_length += separator_length + block_length
    if current_blocks:
        messages.append("\n\n".join(current_blocks))
    return messages


async def show_examples(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    report = context.user_data.get(LAST_REPORT_KEY)
    if report is None:
        await query.message.reply_text(
            "Нет сохранённого отчёта. Сначала отправьте файл на проверку."
        )
        return

    codes = found_example_codes(report)
    if not codes:
        await query.message.reply_text("Для этого отчёта нет примеров ошибок.")
        return

    blocks = [_format_example_block(code) for code in codes]
    for text in _split_example_blocks(blocks):
        await query.message.reply_text(text, parse_mode=ParseMode.HTML)


async def handle_error_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get(AWAITING_ERROR_CODE_KEY) is not True:
        return

    context.user_data[AWAITING_ERROR_CODE_KEY] = False
    context.user_data[ERROR_CODE_HANDLED_UPDATE_KEY] = update.update_id
    code = update.message.text.strip().upper()
    if code in EXAMPLES:
        await update.message.reply_text(
            _format_example_block(code),
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(),
            do_quote=True,
        )
    else:
        await update.message.reply_text(
            f"Не знаю такой код. Доступные: {', '.join(sorted(EXAMPLES))}.",
            reply_markup=main_menu_keyboard(),
            do_quote=True,
        )


async def analyze_document(
    update: Update, context: ContextTypes.DEFAULT_TYPE, *, api_url
):
    message = update.effective_message
    if context.user_data.get(AWAITING_FILE_KEY) is not True:
        await message.reply_text(
            "Чтобы проверить файл, нажмите «📎 Отправить файл».",
            reply_markup=main_menu_keyboard(),
            do_quote=True,
        )
        return
    context.user_data[AWAITING_FILE_KEY] = False
    document = message.document
    filename = document.file_name or ""
    if not filename.lower().endswith(".py"):
        await message.reply_text(UPLOAD_HINT, do_quote=True)
        return
    if document.file_size is not None and document.file_size > MAX_FILE_BYTES:
        await message.reply_text(TOO_LARGE, do_quote=True)
        return

    try:
        file = await document.get_file()
        content = await file.download_as_bytearray()
    except TelegramError:
        LOGGER.warning("Telegram document download failed")
        await message.reply_text(
            "Не удалось скачать файл из Telegram. Отправьте его ещё раз.", do_quote=True
        )
        return
    if len(content) > MAX_FILE_BYTES:
        await message.reply_text(TOO_LARGE, do_quote=True)
        return

    status_message = await message.reply_text("⏳ Анализирую файл…")
    try:
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(15.0, connect=3.0), trust_env=False
            ) as client:
                text, markdown, report = await request_report(
                    client, api_url, filename, bytes(content)
                )
            context.user_data[LAST_REPORT_KEY] = report
        except ReportError as error:
            await message.reply_text(str(error), do_quote=True)
            return
    finally:
        try:
            await status_message.delete()
        except TelegramError as error:
            LOGGER.warning(
                "Telegram analysis status deletion failed (%s)",
                type(error).__name__,
            )

    examples_markup = None
    if found_example_codes(report):
        examples_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("📚 Показать примеры", callback_data="examples")]]
        )

    if markdown is None:
        await message.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=examples_markup,
            do_quote=True,
        )
    else:
        await message.reply_document(
            document=BytesIO(markdown.encode("utf-8")),
            filename="report.md",
            caption=text,
            parse_mode=ParseMode.HTML,
            reply_markup=examples_markup,
            do_quote=True,
        )


async def log_bot_error(update, context: ContextTypes.DEFAULT_TYPE):
    LOGGER.error("Telegram handler failed (%s)", type(context.error).__name__)


def create_application(token, api_url):
    application = (
        Application.builder().token(token).post_init(configure_description).build()
    )
    private_chat = filters.ChatType.PRIVATE
    application.add_handler(
        CommandHandler(["start", "help"], show_help, filters=private_chat)
    )
    application.add_handler(
        MessageHandler(
            private_chat & filters.Document.ALL,
            partial(analyze_document, api_url=api_url),
        )
    )
    application.add_handler(
        MessageHandler(
            private_chat
            & filters.TEXT
            & filters.Regex("^(📄 Описание|📎 Отправить файл|❓ Пример ошибки)$"),
            handle_menu_text,
        )
    )
    application.add_handler(
        MessageHandler(
            private_chat & filters.TEXT & ~filters.COMMAND,
            handle_error_code,
        )
    )
    application.add_handler(
        CallbackQueryHandler(show_examples, pattern="^examples$")
    )
    application.add_handler(
        MessageHandler(
            private_chat
            & filters.TEXT
            & ~filters.COMMAND
            & ~filters.Regex(
                "^(📄 Описание|📎 Отправить файл|❓ Пример ошибки)$"
            ),
            show_upload_hint,
        ),
        group=1,
    )
    application.add_handler(
        MessageHandler(
            private_chat
            & ~filters.Document.ALL
            & ~filters.TEXT
            & ~filters.COMMAND,
            reset_awaiting_file,
        )
    )
    application.add_error_handler(log_bot_error)
    return application


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Задайте TELEGRAM_BOT_TOKEN перед запуском бота.")
    try:
        api_url = parse_api_url(os.environ.get("CODE_REVIEW_API_URL", ""))
    except ValueError as error:
        raise SystemExit(str(error)) from None
    logging.basicConfig(level=logging.WARNING)
    try:
        create_application(token, api_url).run_polling()
    except InvalidToken:
        raise SystemExit(
            "Telegram не принял токен. Проверьте TELEGRAM_BOT_TOKEN."
        ) from None
    except TelegramError:
        raise SystemExit(
            "Не удалось запустить Telegram-бота. Проверьте подключение к Telegram."
        ) from None


if __name__ == "__main__":
    main()
