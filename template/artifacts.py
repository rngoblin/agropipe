#!/usr/bin/env python3
"""Пост-обработка машинных артефактов в клиентском тексте.

BRIEF_v3_2_clean_service_text.md §2. Промпты не трогаются – это заплатка
на симптом (модель тащит ключи и коды extraction.json/reasoning.json
внутрь прозы обоснования), настоящее лечение – задача на промпт, записана
в TAILS.md отдельной строкой, не делается здесь.

Три слоя:

  2.1 карта замен известных токенов (obs_NN, checked_absent, extraction,
      memory, ключи полей в тексте противоречий – field_key_label из
      i18n/ru.yaml) – применяется всегда, тихо, без следа в логе;
  2.2 детектор неизвестных – снейк-кейс `[a-z]{2,}_[a-z0-9]{2,}` плюс
      чёрный список голых слов без подчёркивания. Ничего не чинит, только
      предупреждает в лог: карта покрывает известное, для нового поля
      документ не должен падать, но находка не должна проходить незаметно.
      Находка, повторившаяся дважды (CLAUDE.md), переезжает из детектора
      в карту 2.1 – так уже случилось с extraction/memory/raw_tension
      после первого прогона CHECK_artifacts.py на реальных кейсах;
  2.3 сам тест – template/CHECK_artifacts.py.

clean_case() применяется к данным ПЕРЕД шаблоном (template/render.py,
рядом с _with_constant_executor), не в build_case.py – так один и тот же
случайно не пересобранный case.json на диске всё равно выйдет чистым при
рендере, а не только свежесобранный.
"""
import re

OBS_RE = re.compile(r"obs_\d+")
OBJ_LETTER_RE = re.compile(r"Объект\s+([A-Za-zА-Яа-я])")

CHECKED_ABSENT_PAREN_RE = re.compile(r"\s*\(checked_absent\)")
CHECKED_ABSENT_BARE_RE = re.compile(r"\bchecked_absent\b")

# extraction: не одна формулировка ("в extraction классифицирован"), а
# слово в любом окружении – реальные кейсы дали "По extraction поверхность
# ...", "количественно в extraction не зафиксированы", "(extraction,
# confidence 0.5)". Порядок пассов важен: сперва скобочный технический
# довесок целиком (как checked_absent), потом короткий предложный оборот
# перед словом ("в"/"по" + extraction), потом голое слово – каждый пасс
# видит только то, что не забрал предыдущий.
EXTRACTION_PAREN_RE = re.compile(r"\s*\([^()]*\bextraction\b[^()]*\)")
EXTRACTION_PREP_RE = re.compile(r"\b(?:в|по)\s+extraction\b", re.IGNORECASE)
EXTRACTION_BARE_RE = re.compile(r"\bextraction\b")

# memory: та же логика, что extraction, плюс запятая как разделитель
# перечисления (реальный случай: значение поля "Фаза" заканчивалось
# "..., оценка по фото, memory" – голое слово в хвосте списка, не в
# скобках и не с двоеточием).
MEMORY_PAREN_RE = re.compile(r"\s*\(\s*memory\s*\)")
MEMORY_COMMA_LEAD_RE = re.compile(r",\s*memory\b")
MEMORY_COMMA_TRAIL_RE = re.compile(r"\bmemory\s*,\s*")
MEMORY_COLON_RE = re.compile(r"\bmemory\s*:\s*")
MEMORY_BARE_RE = re.compile(r"\bmemory\b")

# 2.2: снейк-кейс без подчёркивания не бывает у BBCH/EXIF/F1-F9/p.p./
# латинских биномиалов (Ustilago maydis, Zea mays, Bacillus thuringiensis
# var. kurstaki) – у них либо капс без подчёркивания, либо пробел вместо
# него, регулярка их не видит структурно, белый список не нужен отдельным
# кодом.
# BRIEF_v3_2 §2.2, регулярка дословно: [a-z]{2,}_[a-z0-9]{2,}, с границами
# слова, чтобы не резать середину более длинного идентификатора.
SNAKE_RE = re.compile(r"\b[a-z]{2,}_[a-z0-9]{2,}\b")
# extraction/memory остаются в чёрном списке как страховка, не как рабочая
# линия: карта 2.1 выше вычищает их раньше детектора при любой известной
# сегодня формулировке. Сработает этот пункт – значит, нашлась ещё одна
# формулировка, которую пассы выше не предусмотрели, и это повод расширить
# их, а не сам чёрный список.
BARE_BLACKLIST = (
    "extraction", "memory", "reasoning", "intake", "screening",
    "fixture", "payload", "null", "none", "true", "false",
)
BARE_RE = re.compile(r"\b(?:" + "|".join(BARE_BLACKLIST) + r")\b")


def _object_letter(label: str, index: int) -> str:
    m = OBJ_LETTER_RE.search(label or "")
    return m.group(1) if m else chr(ord("A") + index)


def _scan_all_obs(value, found: list, skip_key: str = None) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if k == skip_key:
                continue
            _scan_all_obs(v, found)
    elif isinstance(value, list):
        for item in value:
            _scan_all_obs(item, found)
    elif isinstance(value, str):
        for m in OBS_RE.finditer(value):
            token = m.group(0)
            if token not in found:
                found.append(token)


def _build_obs_map(case: dict) -> dict:
    """Источник буквы – тот же, что у заголовка "Объект A" (парсинг label),
    не отдельный счётчик: если разметка объекта когда-нибудь разойдётся
    с буквой, разойдётся заодно и здесь, а не тихо – в двух разных местах.

    obs_NN, упомянутый внутри прозы своего же объекта (label/pro/contra/sub),
    получает букву этого объекта. Но не всякий obs_id живёт внутри объекта –
    "Что зафиксировано" (case["observed"]) хранит их плоским списком
    независимо от диагностических версий, и один и тот же id может быть
    процитирован версией ДРУГОГО объекта как перекрёстное доказательство
    (реальный случай: kurgan_sunflower, obs_05 описывает объект E, но
    приведён в подкрепление версии объекта A). Восстанавливать исходную
    привязку не из чего – case.json её не хранит, extraction.json сюда не
    передаётся. Для остатка – ровно то, что просит бриф п.2.1: "построить
    карту один раз", буквы продолжают алфавит объектов по порядку первого
    появления id в кейсе, чтобы каждый обрывок текста читался как ссылка
    на конкретный (пусть и произвольно пронумерованный) объект, а не как
    голый код."""
    objects = case.get("objects") or []
    mapping: dict = {}
    used_letters = set()
    for i, o in enumerate(objects):
        letter = _object_letter(o.get("label", ""), i)
        used_letters.add(letter)
        texts = [o.get("label", "")]
        for v in o.get("versions", []) or []:
            texts.append(v.get("text", ""))
            texts.append(v.get("sub", ""))
            texts.append(v.get("name", ""))
        for text in texts:
            for m in OBS_RE.finditer(text or ""):
                mapping.setdefault(m.group(0), letter)

    remaining: list = []
    _scan_all_obs(case, remaining, skip_key="meta")
    fallback_letters = (chr(c) for c in range(ord("A"), ord("Z") + 1)
                         if chr(c) not in used_letters)
    for token in remaining:
        if token not in mapping:
            mapping[token] = next(fallback_letters, token)
    return mapping


def _sub_obs(text: str, obs_map: dict) -> str:
    def repl(m):
        letter = obs_map.get(m.group(0))
        return f"объект {letter}" if letter else m.group(0)
    return OBS_RE.sub(repl, text)


# TASK_polish_queue.md, блок C3: obs_NN как префикс-ярлык в начале строки
# ("obs_01 – текст") – не перекрёстная ссылка внутри чужой прозы (тот
# случай уже осмыслен и принят выше, в _build_obs_map: буква хотя бы
# образует консистентный, пусть и произвольный, ярлык на существующий
# объект), а плоский список case["observed"], которому REASONING_2.0.md
# прямо запрещает нести интерпретацию через привязку к объекту. Если
# такая буква ни разу не встретилась ни в одном реальном объекте,
# получается ссылка на объект, которого читатель не найдёт больше нигде
# в документе – хуже, чем просто голый код (реальный случай:
# kurgan_sunflower, "объект G" при шести объектах A-F). Строка остаётся
# описанием без ярлыка.
OBS_BULLET_RE = re.compile(r"^obs_\d+\s*[–-]\s*")


def _strip_obs_bullet(text: str) -> str:
    m = OBS_BULLET_RE.match(text)
    if not m:
        return text
    rest = text[m.end():]
    return (rest[:1].upper() + rest[1:]) if rest else rest


def _sub_extraction(text: str) -> str:
    text = EXTRACTION_PAREN_RE.sub("", text)
    text = EXTRACTION_PREP_RE.sub("", text)
    text = EXTRACTION_BARE_RE.sub("", text)
    return text


def _sub_memory(text: str) -> str:
    text = MEMORY_PAREN_RE.sub("", text)
    text = MEMORY_COMMA_LEAD_RE.sub("", text)
    text = MEMORY_COMMA_TRAIL_RE.sub("", text)
    text = MEMORY_COLON_RE.sub("", text)
    text = MEMORY_BARE_RE.sub("", text)
    return text


def build_field_key_re(field_key_label: dict):
    """i18n/ru.yaml field_key_label – человеческие названия для ключей
    полей схемы, просочившихся в текст (обнаружено на raw_tension в
    conflicts[].text: extraction.raw_tensions – "натяжения", реальное
    поле схемы, REASONING_2.0.md §5). Словарь, не единичный литерал –
    пополняется по мере находок, регулярка собирается из его ключей."""
    if not field_key_label:
        return None
    return re.compile(r"\b(" + "|".join(re.escape(k) for k in field_key_label) + r")\b")


def _sub_field_keys(text: str, field_key_label: dict, field_key_re) -> str:
    if not field_key_re:
        return text
    return field_key_re.sub(lambda m: field_key_label[m.group(1)], text)


def _tidy(text: str) -> str:
    """После вырезания токена может остаться двойной пробел или пробел
    перед знаком препинания (запятой, точкой, закрывающей скобкой) –
    убираем, не пытаясь исправить согласование слов вокруг: цель – чтобы
    не осталось машинного токена, не идеальная грамматика на каждый
    случай (BRIEF_v3_2, доработка после ревью)."""
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\s+([.,;:!?)»])", r"\1", text)
    text = re.sub(r"([(«])\s+", r"\1", text)
    return text.strip()


def clean_text(text, obs_map: dict, field_key_label: dict = None, field_key_re=None):
    """Карта 2.1. Порядок важен: obs_NN до чистки скобок вокруг
    checked_absent, чтобы не задеть цифры внутри obs_NN самих по себе."""
    if not isinstance(text, str) or not text:
        return text
    text = _strip_obs_bullet(text)
    text = _sub_obs(text, obs_map)
    text = CHECKED_ABSENT_PAREN_RE.sub("", text)
    text = CHECKED_ABSENT_BARE_RE.sub("проверено, не обнаружено", text)
    text = _sub_extraction(text)
    text = _sub_memory(text)
    text = _sub_field_keys(text, field_key_label, field_key_re)
    return _tidy(text)


def detect_unknown(text) -> list:
    """Детектор 2.2. Возвращает найденные токены (без дублей), не чинит
    ничего – вызывающий код решает, что с находкой делать (в render.py –
    предупреждение в лог, рендер не падает)."""
    if not isinstance(text, str) or not text:
        return []
    found = set(SNAKE_RE.findall(text)) | set(BARE_RE.findall(text))
    return sorted(found)


def _snippet(text: str, token: str, radius: int = 30) -> str:
    idx = text.find(token)
    if idx < 0:
        return text[:radius * 2]
    start, end = max(0, idx - radius), min(len(text), idx + len(token) + radius)
    return text[start:end].replace("\n", " ")


# Ключи, которые в шаблонах используются только как условие ({% if v.src ==
# "memory" %}) или служебный идентификатор для build_case.py (score_criterion
# lookup) – их СЫРОЕ значение ("memory", "extraction: identification.crop,
# фото", "comment_present"...) в вёрстку не попадает никогда, только выбирает
# готовую переведённую подпись. Сканировать их детектором – значит предупреждать
# о находке, которую читатель документа никогда не увидит: шум, подрывающий
# доверие к логу больше, чем сама находка. Не путать с c.check в consistency –
# это имя проверки, обычный текст, показывается дословно; коллизия имени
# с r.check (bool-флаг в survey) неопасна – bool не строка, walk его не тронет.
_NEVER_RENDERED_KEYS = {"src", "flag", "refs"}


def _walk(value, obs_map: dict, field_key_label: dict, field_key_re, warnings: list):
    if isinstance(value, str):
        cleaned = clean_text(value, obs_map, field_key_label, field_key_re)
        for token in detect_unknown(cleaned):
            warnings.append((token, _snippet(cleaned, token)))
        return cleaned
    if isinstance(value, list):
        return [_walk(v, obs_map, field_key_label, field_key_re, warnings) for v in value]
    if isinstance(value, dict):
        return {k: (v if k in _NEVER_RENDERED_KEYS
                    else _walk(v, obs_map, field_key_label, field_key_re, warnings))
                for k, v in value.items()}
    return value


def clean_case(case: dict, case_label: str = "", field_key_label: dict = None, log=print) -> dict:
    """Чистит весь case.json, кроме meta – там живут структурные поля
    (case_id, version, даты, executor и т.п.), не проза модели; case_id
    сознательно остаётся читаемым в шапке (BRIEF_v3_2 §3), сканировать
    его тем же детектором, что и прозу, значило бы ловить собственный
    слаг кейса как "неизвестный токен" при каждом прогоне.

    field_key_label – i18n t["field_key_label"] (может отсутствовать
    в старом словаре языка, тогда просто не подставляется)."""
    obs_map = _build_obs_map(case)
    field_key_re = build_field_key_re(field_key_label or {})
    warnings: list = []
    cleaned = dict(case)
    for key, value in case.items():
        if key == "meta":
            continue
        cleaned[key] = _walk(value, obs_map, field_key_label or {}, field_key_re, warnings)
    for token, snippet in warnings:
        log(f"! артефакт в кейсе {case_label!r}: {token!r} – «…{snippet}…»")
    return cleaned
