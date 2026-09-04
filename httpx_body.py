"""Общий помощник для внешних HTTP-вызовов конвейера.

raise_for_status() голое теряет тело ответа – а причина отказа (400/422/...)
почти всегда лежит именно там, не в одном коде статуса. Один реальный случай
уже стоил часа поисков: intake.py.send_file падал "400 Bad Request" без
единого слова о причине, пока raise_with_body() не показал
{"code": "attachment.not.ready", ...} (кейс 2026-09-04_001, TASK_polish_queue.md,
блок A3). Приём общий для всех вызовов наружу – geo.py, weather.py, intake.py
(MAX) – один помощник, не копия кода в каждом месте.
"""
import httpx

BODY_LOG_LIMIT = 4000  # байт – чтобы HTML-страница ошибки не раздувала лог


def raise_with_body(r: httpx.Response) -> None:
    """Вызывать вместо r.raise_for_status() везде, где тело ответа наружного
    сервиса может объяснить отказ. Для потокового httpx.Response (client.stream)
    тело нужно сначала дочитать (await r.aread()) – r.text до этого недоступен."""
    if not r.is_error:
        return
    body = r.text
    if len(body) > BODY_LOG_LIMIT:
        body = body[:BODY_LOG_LIMIT] + "…(обрезано)"
    raise httpx.HTTPStatusError(
        f"{r.status_code} {r.reason_phrase} для {r.request.method} {r.url}: {body}",
        request=r.request, response=r)
