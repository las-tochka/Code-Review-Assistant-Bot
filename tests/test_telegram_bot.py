import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from telegram.constants import ParseMode
from telegram.error import NetworkError

from code_review_assistant.report_api import (
    ANALYSIS_REJECTED,
    ANALYSIS_TIMEOUT,
    API_UNAVAILABLE,
    INVALID_SOURCE,
    REPORT_TOO_LARGE,
    ReportError,
    parse_api_url,
)
from code_review_assistant.telegram_bot import (
    AWAITING_ERROR_CODE_KEY,
    AWAITING_FILE_KEY,
    BOT_DESCRIPTION,
    ERROR_CODE_HANDLED_UPDATE_KEY,
    INTRO,
    LAST_REPORT_KEY,
    MAX_FILE_BYTES,
    TOO_LARGE,
    UPLOAD_HINT,
    analyze_document,
    configure_description,
    create_application,
    handle_error_code,
    handle_menu_text,
    main,
    main_menu_keyboard,
    request_report,
    reset_awaiting_file,
    show_examples,
    show_help,
    show_upload_hint,
)
from code_review_assistant.telegram_report import (
    EXAMPLES,
    GRADE_PHRASES,
    found_example_codes,
    html_report,
    markdown_report,
    pick_grade,
    prepare_reply,
)


TEST_API_URL = httpx.URL("https://analysis.example.com:9443/custom/report/?workspace=course")


def make_report(*, syntax_valid=True, style_issues=0):
    finding = {
        "code": "N802",
        "description": "Имя функции содержит прописные буквы",
        "line": 2,
        "column": 1,
        "detail": None,
        "recommendation": "Используйте строчные буквы.",
    }
    findings = [{**finding, "line": index + 2} for index in range(style_issues)]
    reasons = ["style_violations"] if findings else []
    if not syntax_valid:
        reasons = ["syntax_error"]
        findings = [
            {
                **finding,
                "code": "SYNTAX",
                "description": "Синтаксическая ошибка",
                "line": 1,
                "detail": "invalid syntax",
                "recommendation": None,
            }
        ]
    functions = [
        {"name": "compute", "line": 1, "complexity": 2, "length": 6, "nesting": 1}
    ]
    return {
        "filename": "lab.py",
        "syntax": {"valid": syntax_valid},
        "metrics": {
            "functions": functions if syntax_valid else None,
            "maintainability_index": 78.9 if syntax_valid else None,
        },
        "findings": findings,
        "manual_review": {"required": bool(reasons), "reasons": reasons},
    }


class TelegramReportTests(unittest.TestCase):
    def test_ai_analysis_in_chat_and_markdown(self):
        report = make_report()
        self.assertNotIn("Оценка AI-авторства", html_report(report))
        report["ai_analysis"] = {
            "status": "available",
            "ai_probability": 0.8,
            "conditional_ai_ratio": 0.25,
            "estimated_ai_ratio": 0.2,
            "model_version": "1.0.0",
        }
        for formatted in (html_report(report), markdown_report(report)):
            self.assertIn("Вероятность присутствия AI-кода — 80%", formatted)
            self.assertIn("Предполагаемая доля AI-кода — 20%", formatted)
            self.assertNotIn("25%", formatted)

    def test_unavailable_ai_analysis_keeps_static_report(self):
        report = make_report()
        report["ai_analysis"] = {"status": "insufficient_code"}
        text, _ = prepare_reply(report)
        self.assertIn("Синтаксис корректен", text)
        self.assertIn("Оценка недоступна · слишком мало кода", text)

    def test_short_report_with_metrics_and_style_advice(self):
        text, attachment = prepare_reply(make_report(style_issues=1))
        self.assertIsNone(attachment)
        for expected in (
            "78.9 из 100",
            "<b>Функции</b>",
            "<code>compute</code> · строка 1",
            "• Цикломатическая сложность — 2",
            "• Длина — 6 стр.",
            "• Вложенность — 1",
            "Строка 2, столбец 1 · <code>N802</code>",
            "Рекомендация:",
            "замечаний по оформлению: 1",
        ):
            self.assertIn(expected, text)

    def test_function_cards_are_separated(self):
        report = make_report()
        report["metrics"]["functions"].append(
            {"name": "normalize", "line": 9, "complexity": 1, "length": 3, "nesting": 0}
        )
        text, attachment = prepare_reply(report)
        self.assertIsNone(attachment)
        self.assertLess(
            text.index("Индекс поддерживаемости"), text.index("<b>Функции</b>")
        )
        self.assertIn(
            "<b>Функции</b>\n"
            "<code>compute</code> · строка 1\n"
            "• Цикломатическая сложность — 2\n"
            "• Длина — 6 стр.\n"
            "• Вложенность — 1\n\n"
            "<code>normalize</code> · строка 9\n"
            "• Цикломатическая сложность — 1\n"
            "• Длина — 3 стр.\n"
            "• Вложенность — 0",
            text,
        )

    def test_syntax_error_report(self):
        text, attachment = prepare_reply(make_report(syntax_valid=False))
        self.assertIsNone(attachment)
        self.assertIn("Обнаружена синтаксическая ошибка", text)
        self.assertIn("недоступен", text)
        self.assertIn("invalid syntax", text)
        self.assertIn("Ручная проверка · синтаксическая ошибка", text)

    def test_long_report_keeps_all_findings_in_markdown(self):
        report = make_report(style_issues=70)
        report["filename"] = "[lab]<tag>.py"
        summary, attachment = prepare_reply(report)
        self.assertIn("замечаний по оформлению: 70", summary)
        self.assertIn("report.md", summary)
        self.assertTrue(attachment.startswith("# Отчёт статического анализа"))
        self.assertIn(r"\[lab\]&lt;tag&gt;.py", attachment)
        self.assertIn(
            "| Функция | Строка | Сложность | Длина, стр. | Вложенность |", attachment
        )
        self.assertIn("## Функции", attachment)
        self.assertIn("| compute | 1 | 2 | 6 | 1 |", attachment)
        self.assertEqual(summary.count("Индекс поддерживаемости"), 1)
        self.assertIn("Строка 71", attachment)
        self.assertEqual(attachment.count("**Рекомендация:**"), 70)

    def test_clean_report(self):
        text, attachment = prepare_reply(make_report())
        self.assertIsNone(attachment)
        self.assertIn("<b>Замечания</b>\nЗамечаний нет.", text)
        self.assertIn("Ручная проверка · отметок нет", text)

    def test_grade_categories_cover_all_count_boundaries(self):
        for count, category in (
            (0, "none"),
            (1, "one"),
            (2, "few"),
            (3, "few"),
            (4, "some"),
            (9, "some"),
            (10, "many"),
        ):
            with self.subTest(count=count):
                self.assertIn(pick_grade(count), GRADE_PHRASES[category])

    def test_grade_is_added_to_html_and_markdown_reports(self):
        report = make_report(style_issues=1)
        grade = "Оценка для теста 🌟"
        self.assertTrue(html_report(report, grade=grade).endswith(grade))
        self.assertTrue(
            markdown_report(report, grade=grade).endswith(
                f"## Оценка\n\n{grade}\n"
            )
        )

    def test_prepare_reply_picks_grade_once_for_long_markdown_report(self):
        report = make_report(style_issues=70)
        grade = "Одна оценка для обоих форматов ✨"
        with patch(
            "code_review_assistant.telegram_report.pick_grade", return_value=grade
        ) as choose_grade:
            _, attachment = prepare_reply(report)
        choose_grade.assert_called_once_with(len(report["findings"]))
        self.assertTrue(attachment.endswith(f"## Оценка\n\n{grade}\n"))

    def test_found_example_codes_are_unique_sorted_and_known(self):
        report = make_report(style_issues=2)
        report["findings"].append(
            {
                **report["findings"][0],
                "code": "UNKNOWN",
            }
        )
        self.assertEqual(found_example_codes(report), ["N802"])
        report["findings"] = []
        self.assertEqual(found_example_codes(report), [])

    def test_short_html_report_orders_findings_and_escapes_input(self):
        report = make_report(style_issues=2)
        report["filename"] = "<lab>&.py"
        report["findings"][1]["line"] = 1
        report["findings"][1]["detail"] = "x < y & z"
        text, attachment = prepare_reply(report)
        self.assertIsNone(attachment)
        self.assertLess(text.index("Строка 1"), text.index("Строка 2"))
        self.assertIn("<code>&lt;lab&gt;&amp;.py</code>", text)
        self.assertIn("x &lt; y &amp; z", text)

    def test_message_limit_is_based_on_visible_text(self):
        report = make_report(style_issues=1)
        report["findings"][0]["detail"] = "<" * 3000
        text, attachment = prepare_reply(report)
        self.assertGreater(len(text), 4096)
        self.assertIsNone(attachment)
        report["findings"][0]["detail"] = "🙂" * 2100
        summary, attachment = prepare_reply(report)
        self.assertIn("<code>report.md</code>", summary)
        self.assertIn("🙂" * 2100, attachment)


class TelegramClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_request_and_report(self):
        async def handler(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url, TEST_API_URL)
            self.assertEqual(request.headers["content-type"], "application/json")
            self.assertEqual(
                json.loads(await request.aread()),
                {"filename": "lab.py", "language": "python", "source": "print(1)\n"},
            )
            return httpx.Response(200, json=make_report())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            text, attachment, payload = await request_report(
                client, TEST_API_URL, "lab.py", b"print(1)\n"
            )
        self.assertIsNone(attachment)
        self.assertIn("Синтаксис корректен", text)
        self.assertEqual(payload["filename"], "lab.py")

    async def test_decodes_python_source_using_declared_encoding(self):
        async def handler(request):
            self.assertEqual(request.url, TEST_API_URL)
            self.assertEqual(
                json.loads(await request.aread())["source"], "# coding: latin-1\n# café\n"
            )
            return httpx.Response(200, json=make_report())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await request_report(
                client,
                TEST_API_URL,
                "lab.py",
                "# coding: latin-1\r\n# café\r\n".encode("latin-1"),
            )

    async def test_bad_source_is_rejected_before_http(self):
        client = Mock(post=AsyncMock())
        with self.assertRaisesRegex(ReportError, INVALID_SOURCE):
            await request_report(client, TEST_API_URL, "lab.py", b"\xff")
        client.post.assert_not_awaited()

    async def test_empty_source_is_sent_to_the_service(self):
        async def handler(request):
            self.assertEqual(json.loads(await request.aread())["source"], "")
            return httpx.Response(200, json=make_report())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await request_report(client, TEST_API_URL, "lab.py", b"")

    async def test_malformed_success_response_is_handled(self):
        for response in (
            httpx.Response(200, content=b"not json"),
            httpx.Response(200, json=[]),
            httpx.Response(200, json={"filename": "lab.py"}),
        ):
            with self.subTest(response=response.text):
                client = Mock(post=AsyncMock(return_value=response))
                with self.assertLogs("code_review_assistant", level="WARNING"):
                    with self.assertRaisesRegex(ReportError, API_UNAVAILABLE):
                        await request_report(client, TEST_API_URL, "lab.py", b"pass\n")

    async def test_http_errors(self):
        for status, payload, message in (
            (400, {"detail": "internal validation detail"}, ANALYSIS_REJECTED),
            (408, None, ANALYSIS_TIMEOUT),
            (413, None, REPORT_TOO_LARGE),
            (422, None, ANALYSIS_REJECTED),
            (500, None, API_UNAVAILABLE),
            (504, None, ANALYSIS_TIMEOUT),
        ):
            with self.subTest(status=status):
                transport = httpx.MockTransport(
                    lambda request, status=status, payload=payload: httpx.Response(
                        status, json=payload
                    )
                )
                async with httpx.AsyncClient(transport=transport) as client:
                    with self.assertRaises(ReportError) as error:
                        await request_report(
                            client, TEST_API_URL, "lab.py", b"pass\n"
                        )
                self.assertEqual(str(error.exception), message)

    async def test_http_transport_errors(self):
        for failure, message in (
            (httpx.ConnectError("unreachable"), API_UNAVAILABLE),
            (httpx.ReadTimeout("mock timeout"), ANALYSIS_TIMEOUT),
        ):
            with self.subTest(failure=type(failure).__name__):
                client = Mock(post=AsyncMock(side_effect=failure))
                with self.assertRaises(ReportError) as error:
                    await request_report(client, TEST_API_URL, "lab.py", b"pass\n")
                self.assertEqual(str(error.exception), message)


class TelegramConfigurationTests(unittest.TestCase):
    def test_api_url_requires_absolute_http_url(self):
        for value in ("", "/reports", "ftp://example.com/check", "https://[broken"):
            with self.subTest(value=value), self.assertRaisesRegex(
                ValueError, "CODE_REVIEW_API_URL"
            ):
                parse_api_url(value)

    def test_application_does_not_start_without_api_url(self):
        with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "123:test-token"}, clear=True):
            with patch("code_review_assistant.telegram_bot.create_application") as create:
                with self.assertRaisesRegex(SystemExit, "CODE_REVIEW_API_URL"):
                    main()
        create.assert_not_called()

    def test_application_uses_configured_api_url(self):
        environment = {
            "TELEGRAM_BOT_TOKEN": "123:test-token",
            "CODE_REVIEW_API_URL": str(TEST_API_URL),
        }
        with patch.dict("os.environ", environment, clear=True):
            with patch("code_review_assistant.telegram_bot.create_application") as create:
                main()
        create.assert_called_once_with("123:test-token", TEST_API_URL)
        create.return_value.run_polling.assert_called_once()


class TelegramHandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.file = Mock(
            download_as_bytearray=AsyncMock(return_value=bytearray(b"pass\n"))
        )
        self.document = Mock(
            file_name="lab.py", file_size=5, get_file=AsyncMock(return_value=self.file)
        )
        self.status_message = Mock(delete=AsyncMock())
        self.message = Mock(
            document=self.document,
            reply_text=AsyncMock(return_value=self.status_message),
            reply_document=AsyncMock(),
        )
        self.update = Mock(
            effective_message=self.message,
            message=self.message,
            update_id=1,
        )

    def test_application_registers_start_and_document_handlers(self):
        application = create_application("123:test-token", TEST_API_URL)
        (
            start_handler,
            document_handler,
            menu_handler,
            code_handler,
            callback_handler,
            reset_handler,
        ) = application.handlers[0]
        self.assertIn("start", start_handler.commands)
        self.assertIs(application.post_init, configure_description)
        self.assertIs(document_handler.callback.func, analyze_document)
        self.assertIs(menu_handler.callback, handle_menu_text)
        self.assertIs(callback_handler.callback, show_examples)
        self.assertIs(code_handler.callback, handle_error_code)
        self.assertIs(reset_handler.callback, reset_awaiting_file)
        self.assertIs(application.handlers[1][0].callback, show_upload_hint)

    async def test_start_instructions(self):
        context = Mock(
            user_data={
                AWAITING_FILE_KEY: True,
                AWAITING_ERROR_CODE_KEY: True,
                LAST_REPORT_KEY: make_report(),
            }
        )
        await show_help(self.update, context)
        self.message.reply_text.assert_awaited_once_with(
            INTRO,
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(),
            do_quote=True,
        )
        self.assertFalse(context.user_data[AWAITING_FILE_KEY])
        self.assertFalse(context.user_data[AWAITING_ERROR_CODE_KEY])
        self.assertNotIn(LAST_REPORT_KEY, context.user_data)
        self.assertIn("файл .py", INTRO)
        self.assertIn("синтаксиса", INTRO)
        self.assertIn("метрики функций", INTRO)

    async def test_menu_text_replies_and_preserves_keyboard(self):
        message = Mock(reply_text=AsyncMock())
        update = Mock(message=message)
        context = Mock(user_data={})
        for text, expected, parse_mode in (
            ("📄 Описание", INTRO, ParseMode.HTML),
            ("📎 Отправить файл", UPLOAD_HINT, None),
            (
                "❓ Пример ошибки",
                "Пришлите номер ошибки, например N802 или E501.",
                None,
            ),
        ):
            with self.subTest(text=text):
                message.text = text
                await handle_menu_text(update, context)
                kwargs = message.reply_text.await_args.kwargs
                self.assertEqual(message.reply_text.await_args.args, (expected,))
                self.assertEqual(kwargs["reply_markup"], main_menu_keyboard())
                self.assertEqual(kwargs.get("parse_mode"), parse_mode)
                self.assertTrue(kwargs["do_quote"])
                if text == "📄 Описание":
                    self.assertNotIn(AWAITING_FILE_KEY, context.user_data)
                elif text == "📎 Отправить файл":
                    self.assertTrue(context.user_data[AWAITING_FILE_KEY])
                else:
                    self.assertTrue(context.user_data[AWAITING_ERROR_CODE_KEY])

    async def test_non_document_message_cancels_file_waiting(self):
        context = Mock(user_data={})
        menu_message = Mock(text="📎 Отправить файл", reply_text=AsyncMock())
        await handle_menu_text(Mock(message=menu_message), context)
        self.assertTrue(context.user_data[AWAITING_FILE_KEY])

        photo_message = Mock(photo=[object()], reply_text=AsyncMock())
        photo_update = Mock(effective_message=photo_message, message=photo_message)
        await reset_awaiting_file(photo_update, context)

        self.assertFalse(context.user_data[AWAITING_FILE_KEY])
        photo_message.reply_text.assert_awaited_once_with(
            UPLOAD_HINT,
            reply_markup=main_menu_keyboard(),
            do_quote=True,
        )

        report_request = AsyncMock()
        with patch(
            "code_review_assistant.telegram_bot.request_report",
            report_request,
        ):
            context.user_data[AWAITING_FILE_KEY] = False
            await analyze_document(self.update, context, api_url=TEST_API_URL)
        self.message.reply_text.assert_awaited_once_with(
            "Чтобы проверить файл, нажмите «📎 Отправить файл».",
            reply_markup=main_menu_keyboard(),
            do_quote=True,
        )
        report_request.assert_not_awaited()

    async def test_non_document_message_does_not_prompt_without_file_waiting(self):
        context = Mock(user_data={})
        photo_message = Mock(photo=[object()], reply_text=AsyncMock())
        photo_update = Mock(effective_message=photo_message, message=photo_message)

        await reset_awaiting_file(photo_update, context)

        photo_message.reply_text.assert_not_awaited()
        self.assertNotIn(AWAITING_FILE_KEY, context.user_data)

    async def test_show_examples_displays_only_codes_found_in_report(self):
        query = Mock(
            answer=AsyncMock(),
            message=Mock(reply_text=AsyncMock()),
        )
        update = Mock(callback_query=query)
        context = Mock(user_data={LAST_REPORT_KEY: make_report(style_issues=2)})

        await show_examples(update, context)

        query.answer.assert_awaited_once()
        query.message.reply_text.assert_awaited_once()
        text = query.message.reply_text.await_args.args[0]
        self.assertEqual(text.count("🔹 <b>N802</b>"), 1)
        self.assertIn(EXAMPLES["N802"]["title"], text)
        self.assertNotIn("E401", text)
        self.assertEqual(
            query.message.reply_text.await_args.kwargs["parse_mode"], ParseMode.HTML
        )

    async def test_show_examples_splits_between_blocks(self):
        examples = {
            code: {
                "title": code,
                "meaning": "Описание " * 300,
                "example": "Пример",
            }
            for code in ("TEST_A", "TEST_B")
        }
        query = Mock(
            answer=AsyncMock(),
            message=Mock(reply_text=AsyncMock()),
        )
        update = Mock(callback_query=query)
        context = Mock(
            user_data={
                LAST_REPORT_KEY: {
                    "findings": [{"code": "TEST_A"}, {"code": "TEST_B"}]
                }
            }
        )

        with patch.dict(EXAMPLES, examples):
            await show_examples(update, context)

        sent = [
            call.args[0] for call in query.message.reply_text.await_args_list
        ]
        self.assertEqual(len(sent), 2)
        self.assertIn("TEST_A", sent[0])
        self.assertNotIn("TEST_B", sent[0])
        self.assertIn("TEST_B", sent[1])
        self.assertTrue(all(len(text.encode("utf-16-le")) // 2 <= 4000 for text in sent))

    async def test_handle_error_code_known_and_unknown(self):
        for code, expected_known in ((" n802 ", True), ("unknown", False)):
            with self.subTest(code=code):
                message = Mock(text=code, reply_text=AsyncMock())
                update = Mock(message=message, update_id=42)
                context = Mock(user_data={AWAITING_ERROR_CODE_KEY: True})

                await handle_error_code(update, context)

                self.assertFalse(context.user_data[AWAITING_ERROR_CODE_KEY])
                self.assertEqual(
                    context.user_data[ERROR_CODE_HANDLED_UPDATE_KEY], 42
                )
                kwargs = message.reply_text.await_args.kwargs
                self.assertEqual(kwargs["reply_markup"], main_menu_keyboard())
                self.assertTrue(kwargs["do_quote"])
                if expected_known:
                    self.assertEqual(kwargs["parse_mode"], ParseMode.HTML)
                    self.assertIn(EXAMPLES["N802"]["title"], message.reply_text.await_args.args[0])
                else:
                    self.assertNotIn("parse_mode", kwargs)
                    self.assertIn(", ".join(sorted(EXAMPLES)), message.reply_text.await_args.args[0])

    async def test_handle_error_code_does_nothing_without_pending_request(self):
        message = Mock(text="N802", reply_text=AsyncMock())
        context = Mock(user_data={AWAITING_ERROR_CODE_KEY: False})
        await handle_error_code(Mock(message=message, update_id=43), context)
        message.reply_text.assert_not_awaited()

    async def test_startup_configures_description(self):
        api = Mock(set_my_description=AsyncMock())
        await configure_description(Mock(bot=api))
        api.set_my_description.assert_awaited_once_with(description=BOT_DESCRIPTION)
        self.assertLessEqual(len(BOT_DESCRIPTION), 512)

    async def test_startup_description_failure_is_handled(self):
        api = Mock(set_my_description=AsyncMock(side_effect=NetworkError("test")))
        with self.assertLogs("code_review_assistant.telegram_bot", level="WARNING"):
            await configure_description(Mock(bot=api))

    async def test_rejects_invalid_filename_and_size_before_download(self):
        for name, size, expected in (
            ("README.md", 10, UPLOAD_HINT),
            ("large.py", MAX_FILE_BYTES + 1, TOO_LARGE),
        ):
            with self.subTest(name=name):
                context = Mock(user_data={AWAITING_FILE_KEY: True})
                self.document.file_name, self.document.file_size = name, size
                await analyze_document(
                    self.update, context, api_url=TEST_API_URL
                )
                self.message.reply_text.assert_awaited_with(expected, do_quote=True)
                self.assertFalse(context.user_data[AWAITING_FILE_KEY])
        self.document.get_file.assert_not_awaited()

    async def test_rejects_document_without_upload_request(self):
        context = Mock(user_data={AWAITING_FILE_KEY: False})
        await analyze_document(self.update, context, api_url=TEST_API_URL)
        self.message.reply_text.assert_awaited_once_with(
            "Чтобы проверить файл, нажмите «📎 Отправить файл».",
            reply_markup=main_menu_keyboard(),
            do_quote=True,
        )
        self.document.get_file.assert_not_awaited()

    async def test_rejects_oversized_content_when_metadata_missing(self):
        self.document.file_size = None
        self.file.download_as_bytearray.return_value = bytearray(MAX_FILE_BYTES + 1)
        context = Mock(user_data={AWAITING_FILE_KEY: True})
        await analyze_document(self.update, context, api_url=TEST_API_URL)
        self.message.reply_text.assert_awaited_once_with(TOO_LARGE, do_quote=True)
        self.assertFalse(context.user_data[AWAITING_FILE_KEY])

    async def test_telegram_download_error(self):
        self.document.get_file.side_effect = NetworkError("mock download failure")
        with self.assertLogs("code_review_assistant.telegram_bot", level="WARNING"):
            await analyze_document(
                self.update,
                Mock(user_data={AWAITING_FILE_KEY: True}),
                api_url=TEST_API_URL,
            )
        self.assertIn(
            "Не удалось скачать файл", self.message.reply_text.call_args.args[0]
        )

    async def test_reply_text_or_markdown_document(self):
        with patch(
            "code_review_assistant.telegram_bot.request_report", new_callable=AsyncMock
        ) as http:
            report = make_report(style_issues=1)
            http.return_value = ("короткий отчёт", None, report)
            context = Mock(
                user_data={
                    AWAITING_FILE_KEY: True,
                    AWAITING_ERROR_CODE_KEY: False,
                }
            )
            await analyze_document(
                self.update,
                context,
                api_url=TEST_API_URL,
            )
            self.assertEqual(
                self.message.reply_text.await_args_list[0].args[0],
                "⏳ Анализирую файл…",
            )
            self.status_message.delete.assert_awaited_once()
            self.message.reply_text.assert_awaited_with(
                "короткий отчёт",
                parse_mode=ParseMode.HTML,
                reply_markup=self.message.reply_text.await_args.kwargs["reply_markup"],
                do_quote=True,
            )
            markup = self.message.reply_text.await_args.kwargs["reply_markup"]
            self.assertEqual(markup.inline_keyboard[0][0].text, "📚 Показать примеры")
            self.assertEqual(markup.inline_keyboard[0][0].callback_data, "examples")
            self.assertEqual(context.user_data[LAST_REPORT_KEY], report)
            self.assertEqual(
                http.call_args.args[1:], (TEST_API_URL, "lab.py", b"pass\n")
            )

            http.return_value = ("резюме", "# Полный отчёт", report)
            await analyze_document(
                self.update,
                Mock(user_data={AWAITING_FILE_KEY: True}),
                api_url=TEST_API_URL,
            )
            attachment = self.message.reply_document.call_args.kwargs
            self.assertEqual(attachment["filename"], "report.md")
            self.assertEqual(attachment["caption"], "резюме")
            self.assertTrue(attachment["do_quote"])
            self.assertEqual(attachment["parse_mode"], ParseMode.HTML)
            self.assertEqual(
                attachment["reply_markup"].inline_keyboard[0][0].callback_data,
                "examples",
            )
            self.assertEqual(attachment["document"].read().decode(), "# Полный отчёт")

    async def test_report_without_examples_has_no_inline_keyboard(self):
        with patch(
            "code_review_assistant.telegram_bot.request_report",
            new_callable=AsyncMock,
            return_value=("короткий отчёт", None, make_report()),
        ):
            await analyze_document(
                self.update,
                Mock(user_data={AWAITING_FILE_KEY: True}),
                api_url=TEST_API_URL,
            )
        self.message.reply_text.assert_awaited_with(
            "короткий отчёт",
            parse_mode=ParseMode.HTML,
            reply_markup=None,
            do_quote=True,
        )

    async def test_status_delete_failure_does_not_fail_report(self):
        self.status_message.delete.side_effect = NetworkError("delete failed")
        with patch(
            "code_review_assistant.telegram_bot.request_report",
            new_callable=AsyncMock,
            return_value=("чистый отчёт", None, make_report()),
        ), self.assertLogs("code_review_assistant.telegram_bot", level="WARNING"):
            await analyze_document(
                self.update,
                Mock(user_data={AWAITING_FILE_KEY: True}),
                api_url=TEST_API_URL,
            )
        self.status_message.delete.assert_awaited_once()
        self.message.reply_text.assert_awaited_with(
            "чистый отчёт",
            parse_mode=ParseMode.HTML,
            reply_markup=None,
            do_quote=True,
        )

    async def test_status_is_deleted_when_analysis_raises_unexpected_error(self):
        with patch(
            "code_review_assistant.telegram_bot.request_report",
            new_callable=AsyncMock,
            side_effect=RuntimeError("analysis failed"),
        ), self.assertRaisesRegex(RuntimeError, "analysis failed"):
            await analyze_document(
                self.update,
                Mock(user_data={AWAITING_FILE_KEY: True}),
                api_url=TEST_API_URL,
            )
        self.status_message.delete.assert_awaited_once()

    async def test_error_from_api_is_replied_in_chat(self):
        with patch(
            "code_review_assistant.telegram_bot.request_report",
            side_effect=ReportError(API_UNAVAILABLE),
        ):
            await analyze_document(
                self.update,
                Mock(user_data={AWAITING_FILE_KEY: True}),
                api_url=TEST_API_URL,
            )
        self.message.reply_text.assert_awaited_with(API_UNAVAILABLE, do_quote=True)
        self.status_message.delete.assert_awaited_once()
