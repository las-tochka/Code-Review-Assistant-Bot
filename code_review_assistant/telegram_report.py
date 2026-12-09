import random
import re
from html import escape, unescape

TELEGRAM_TEXT_LIMIT = 4096
HTML_TAGS = re.compile(r"</?(?:b|code|i)>")
MARKDOWN_SPECIAL = re.compile(r"([\\`*_[\]~|])")
GRADE_PHRASES = {
    "one": [
        "Ты почти у цели! 🌟",
        "Остался один штрих — и идеально! ✨",
        "Почти идеально, поправь мелочь 🎯",
        "Ещё чуть-чуть, и будет отлично! 💪",
    ],
    "few": [
        "Неплохо! Пара правок — и готово 👍",
        "Хороший старт, осталось немного 🙂",
        "Уже близко, поправь пару моментов 🔧",
        "Совсем немного до чистого кода ✨",
    ],
    "some": [
        "Постарайся: есть над чем поработать 💡",
        "Есть что улучшить, но ты справишься 🚀",
        "Не сдавайся, разберись с замечаниями 📚",
        "Работы хватает, но всё поправимо 🛠️",
    ],
    "many": [
        "Мрак! Но не переживай, разберёмся 🌑",
        "Ох, много замечаний — но всё исправимо 🌪️",
        "Тут есть над чем потрудиться 😅",
        "Много правок, но главное — начать 🧗",
    ],
    "none": [
        "Идеально! Замечаний нет 🎉",
        "Чистый код, так держать! 🏆",
        "Отлично, ни одного замечания ✨",
        "Безупречно! Продолжай в том же духе 👏",
    ],
}
EXAMPLES = {
    "E401": {
        "title": "Несколько импортов в строке",
        "meaning": "Импорты лучше разделять: так проще видеть, что именно подключает программа.",
        "example": "Плохо:\nimport os, sys\n\nХорошо:\nimport os\nimport sys",
    },
    "E402": {
        "title": "Импорт не в начале файла",
        "meaning": "Импорты после исполняемых инструкций затрудняют понимание зависимостей модуля.",
        "example": "Плохо:\nprint('start')\nimport math\n\nХорошо:\nimport math\n\nprint('start')",
    },
    "E501": {
        "title": "Слишком длинная строка",
        "meaning": "Длинные строки сложнее читать и просматривать. Разбейте выражение на несколько строк.",
        "example": "Плохо:\nmessage = 'Это очень длинная строка, которую неудобно читать целиком в редакторе'\n\nХорошо:\nmessage = (\n    'Это более короткая часть '\n    'и продолжение строки.'\n)",
    },
    "N801": {
        "title": "Неверное имя класса",
        "meaning": "Имена классов принято писать в CapWords, чтобы их было легко отличить от функций и переменных.",
        "example": "Плохо:\nclass student_record:\n    pass\n\nХорошо:\nclass StudentRecord:\n    pass",
    },
    "N802": {
        "title": "Неверное имя функции",
        "meaning": "Имена функций принято писать строчными буквами, разделяя слова подчёркиваниями.",
        "example": "Плохо:\ndef CalculateTotal():\n    return 0\n\nХорошо:\ndef calculate_total():\n    return 0",
    },
    "N803": {
        "title": "Неверное имя аргумента",
        "meaning": "Имена аргументов функций должны быть в snake_case, как и имена обычных переменных.",
        "example": "Плохо:\ndef greet(UserName):\n    return UserName\n\nХорошо:\ndef greet(user_name):\n    return user_name",
    },
    "N806": {
        "title": "Неверное имя локальной переменной",
        "meaning": "Локальные переменные принято называть строчными буквами и разделять слова подчёркиваниями.",
        "example": "Плохо:\ndef calculate():\n    TotalValue = 1\n    return TotalValue\n\nХорошо:\ndef calculate():\n    total_value = 1\n    return total_value",
    },
    "W191": {
        "title": "Табуляция в отступе",
        "meaning": "Смешивание табуляций и пробелов может привести к непоследовательным отступам.",
        "example": "Плохо:\n\tprint('Привет')\n\nХорошо:\n    print('Привет')",
    },
    "SYNTAX": {
        "title": "Синтаксическая ошибка",
        "meaning": "Код не соответствует грамматике Python, поэтому его нельзя разобрать и запустить.",
        "example": "Плохо:\nif ready\n    print('Поехали')\n\nХорошо:\nif ready:\n    print('Поехали')",
    },
    "MANUAL": {
        "title": "Нужна ручная проверка",
        "meaning": "Статический анализ не может подтвердить правильность логики и поведения программы.",
        "example": "Проверьте граничные случаи и добавьте тесты для ожидаемого поведения.",
    },
}


def pick_grade(findings_count):
    if findings_count == 0:
        category = "none"
    elif findings_count == 1:
        category = "one"
    elif findings_count <= 3:
        category = "few"
    elif findings_count <= 9:
        category = "some"
    else:
        category = "many"
    return random.choice(GRADE_PHRASES[category])


def single_line(value):
    return " ".join(str(value).splitlines())


def html_text(value):
    return escape(single_line(value), quote=False)


def markdown_text(value):
    return MARKDOWN_SPECIAL.sub(r"\\\1", html_text(value))


def sorted_findings(report):
    return sorted(
        report["findings"],
        key=lambda finding: (
            finding["line"] is None,
            finding["line"] or 0,
            finding["column"] or 0,
            finding["code"],
        ),
    )


def found_example_codes(report) -> list[str]:
    return sorted(
        {
            finding["code"]
            for finding in report["findings"]
            if finding["code"] in EXAMPLES
        }
    )


def location_text(finding):
    line = finding["line"]
    if line is None:
        return ""
    column = finding["column"]
    location = (
        f"Строка {line}" if column is None else f"Строка {line}, столбец {column}"
    )
    return f"{location} · "


def syntax_status(report):
    return (
        "✅ Синтаксис корректен"
        if report["syntax"]["valid"]
        else "❌ Обнаружена синтаксическая ошибка"
    )


def review_status(report):
    review = report["manual_review"]
    if not review["required"]:
        return "Ручная проверка · отметок нет"
    if "syntax_error" in review["reasons"]:
        return "⚠️ Ручная проверка · синтаксическая ошибка"
    if "style_violations" in review["reasons"]:
        return f"⚠️ Ручная проверка · замечаний по оформлению: {len(report['findings'])}"
    return "⚠️ Требуется ручная проверка"


def maintainability_text(report):
    index = report["metrics"]["maintainability_index"]
    return "недоступен" if index is None else f"{index:g} из 100"


def html_overview(report, *, compact=False):
    filename = single_line(report["filename"])
    if compact and len(filename) > 120:
        filename = filename[:119] + "…"
    return [
        f"<b>Отчёт по</b> <code>{html_text(filename)}</code>",
        syntax_status(report),
        review_status(report),
        f"Индекс поддерживаемости — {maintainability_text(report)}",
    ]


def html_report(report, *, grade=None):
    if grade is None:
        grade = pick_grade(len(report["findings"]))
    lines = html_overview(report)
    lines.extend(("", "<b>Замечания</b>"))
    findings = sorted_findings(report)
    if not findings:
        lines.append("Замечаний нет.")
    for index, finding in enumerate(findings):
        if index:
            lines.append("")
        lines.append(
            f"{location_text(finding)}<code>{html_text(finding['code'])}</code>"
            f" — {html_text(finding['description'])}"
        )
        if finding["detail"]:
            lines.append(html_text(finding["detail"]))
        if finding["recommendation"]:
            lines.append(f"<i>Рекомендация:</i> {html_text(finding['recommendation'])}")

    lines.extend(("", "<b>Функции</b>"))
    functions = report["metrics"]["functions"]
    if functions is None:
        lines.append("Метрики функций недоступны.")
    elif not functions:
        lines.append("Функций в файле нет.")
    else:
        for index, function in enumerate(functions):
            if index:
                lines.append("")
            lines.extend(
                (
                    f"<code>{html_text(function['name'])}</code> · строка {function['line']}",
                    f"• Цикломатическая сложность — {function['complexity']}",
                    f"• Длина — {function['length']} стр.",
                    f"• Вложенность — {function['nesting']}",
                )
            )
    lines.extend(("", "<b>Оценка</b>", grade))
    return "\n".join(lines)


def markdown_report(report, *, grade=None):
    if grade is None:
        grade = pick_grade(len(report["findings"]))
    filename = markdown_text(report["filename"])
    lines = [
        "# Отчёт статического анализа",
        "",
        f"**Файл:** {filename}",
        "",
        f"- {syntax_status(report)}",
        f"- {review_status(report)}",
        f"- **Индекс поддерживаемости:** {maintainability_text(report)}",
        "",
        "## Замечания",
        "",
    ]
    findings = sorted_findings(report)
    if not findings:
        lines.append("Замечаний нет.")
    for finding in findings:
        lines.append(
            f"- {location_text(finding)}{markdown_text(finding['code'])}"
            f" — {markdown_text(finding['description'])}"
        )
        if finding["detail"]:
            lines.append(f"  - Подробности: {markdown_text(finding['detail'])}")
        if finding["recommendation"]:
            lines.append(
                f"  - **Рекомендация:** {markdown_text(finding['recommendation'])}"
            )
    lines.extend(("", "## Функции", ""))
    functions = report["metrics"]["functions"]
    if functions is None:
        lines.append("Метрики функций недоступны.")
    elif not functions:
        lines.append("Функций в файле нет.")
    else:
        lines.extend(
            (
                "| Функция | Строка | Сложность | Длина, стр. | Вложенность |",
                "| --- | ---: | ---: | ---: | ---: |",
            )
        )
        for function in functions:
            lines.append(
                f"| {markdown_text(function['name'])} | {function['line']}"
                f" | {function['complexity']} | {function['length']} | {function['nesting']} |"
            )
    lines.extend(("", "## Оценка", "", grade))
    return "\n".join(lines) + "\n"


def prepare_reply(report):
    grade = pick_grade(len(report["findings"]))
    text = html_report(report, grade=grade)
    visible_text = unescape(HTML_TAGS.sub("", text))
    if len(visible_text.encode("utf-16-le")) // 2 <= TELEGRAM_TEXT_LIMIT:
        return text, None
    summary = html_overview(report, compact=True)
    summary.extend(("", "Полный отчёт — в файле <code>report.md</code>."))
    return "\n".join(summary), markdown_report(report, grade=grade)
