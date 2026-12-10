import logging
import tokenize
from http import HTTPStatus
from io import BytesIO
from urllib.parse import urlsplit

import httpx

API_UNAVAILABLE = (
    "Сервис анализа временно недоступен. Попробуйте отправить файл ещё раз."
)
ANALYSIS_TIMEOUT = (
    "Анализ занял слишком много времени. Попробуйте отправить файл ещё раз."
)
INVALID_SOURCE = "Не удалось прочитать файл. Сохраните код в UTF-8 и повторите загрузку."
ANALYSIS_REJECTED = "Сервис анализа отклонил файл. Проверьте содержимое и попробуйте ещё раз."
REPORT_TOO_LARGE = "Сервис анализа отклонил файл из-за размера. Отправьте файл меньшего размера."
LOGGER = logging.getLogger(__name__)


class ReportError(Exception):
    """The report request failed with a message suitable for chat."""


def parse_api_url(value: str) -> httpx.URL:
    message = "Задайте в CODE_REVIEW_API_URL полный HTTP(S)-адрес эндпоинта анализа."
    value = value.strip()
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as error:
        raise ValueError(message) from error
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.fragment
        or port == 0
    ):
        raise ValueError(message)
    try:
        return httpx.URL(value)
    except httpx.InvalidURL as error:
        raise ValueError(message) from error


async def fetch_report(
    client: httpx.AsyncClient, api_url: httpx.URL, filename: str, content: bytes
) -> dict:
    try:
        encoding, _ = tokenize.detect_encoding(BytesIO(content).readline)
        source = content.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
    except (SyntaxError, LookupError, UnicodeError) as error:
        raise ReportError(INVALID_SOURCE) from error

    try:
        response = await client.post(
            api_url,
            json={"filename": filename, "language": "python", "source": source},
        )
    except UnicodeError as error:
        raise ReportError(INVALID_SOURCE) from error
    except httpx.TimeoutException as error:
        raise ReportError(ANALYSIS_TIMEOUT) from error
    except (httpx.RequestError, httpx.InvalidURL) as error:
        raise ReportError(API_UNAVAILABLE) from error

    if response.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE:
        raise ReportError(REPORT_TOO_LARGE)
    if response.status_code in (HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.GATEWAY_TIMEOUT):
        raise ReportError(ANALYSIS_TIMEOUT)
    if response.status_code in (HTTPStatus.BAD_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY):
        raise ReportError(ANALYSIS_REJECTED)
    if response.status_code != HTTPStatus.OK:
        LOGGER.warning("Report API returned HTTP %s", response.status_code)
        raise ReportError(API_UNAVAILABLE)

    try:
        payload = response.json()
    except ValueError as error:
        LOGGER.warning("Report API returned invalid JSON")
        raise ReportError(API_UNAVAILABLE) from error
    if not isinstance(payload, dict):
        LOGGER.warning("Report API returned a non-object response")
        raise ReportError(API_UNAVAILABLE)
    return payload
