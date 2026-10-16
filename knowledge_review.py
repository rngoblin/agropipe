"""Адресная проверка записей справочника (R10-KNOWLEDGE-P1).

Один вопрос, один ответ: вправе ли утверждение опереться на **конкретную**
запись знания для **конкретного** использования.

    item_state("refbook:corn", "corn-phase-r5", "phase_reference")

Устройство и его границы:

- **проверка адресуется записью, а не файлом.** Запись несёт `item_id` в самом
  справочнике, манифест проверок ссылается на этот `item_id`. Состояние одной
  записи не наследуется ни соседней записью, ни разделом, ни файлом;
- **наследуется только запрет.** Открытый пункт `needs_review`, указывающий на
  запись или любого её предка по точечному пути, закрывает запись. Добавление
  `item_id` обойти этот запрет не может;
- **ссылка не является проверкой.** Источник без записи о проверке даёт
  `not_reviewed`; запись без локатора или с неизвестным источником – отказ;
- **содержание сверяется дайджестом.** `record_sha256` считается по
  каноническому JSON записи целиком: любая правка записи снимает проверку;
- **закрытое поведение.** Единственное положительное состояние – `VERIFIED`;
  всё остальное отказ с машинным кодом. Нечитаемый манифест – тоже отказ.

Чего проверка **не** даёт ни при каком состоянии: установленного диагноза,
выбора препарата, нормы расхода и безусловного агрономического назначения.
Перечень `APPROVED_USES` таких значений не содержит физически.

Манифесты проверок и реестр источников живут на стороне A и во второй проход
не уезжают: в них имя проверяющего и его обоснование. Справочник с `item_id`
уходит модели как раньше – идентификатор непрозрачен и персональных данных не
несёт.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from artifact_contracts import (
    APPROVED_USES,
    ArtifactContractError,
    validate_knowledge_review,
    validate_knowledge_sources,
    validate_refbook,
)
from crop_domain import REFBOOK_DIR, refbook_filename

# Положительное состояние ровно одно.
VERIFIED = "verified"
# Отказы. Каждый – машинный код, а не прозаическое пояснение.
KNOWLEDGE_SET_UNKNOWN = "knowledge_set_unknown"
ITEM_UNKNOWN = "item_unknown"
NOT_REVIEWED = "not_reviewed"
REVIEW_UNREADABLE = "review_unreadable"
CONFLICTING_REVIEWS = "conflicting_reviews"
REVIEW_REJECTED = "review_rejected"
SOURCE_MISSING = "source_missing"
LOCATOR_MISSING = "locator_missing"
CLAIM_MISSING = "reviewed_claim_missing"
DIGEST_MISMATCH = "digest_mismatch"
NEEDS_REVIEW_OPEN = "needs_review_open"
REVIEW_EXPIRED = "review_expired"
SCOPE_MISMATCH = "scope_mismatch"
USE_UNKNOWN = "use_unknown"

REVIEW_DIRNAME = "review"
SOURCES_FILENAME = "sources.yaml"
KNOWLEDGE_SET_PREFIX = "refbook:"


@dataclass(frozen=True)
class ItemState:
    """Состояние записи знания для запрошенного использования."""

    state: str
    reason: str
    item_path: str | None = None
    source_id: str | None = None
    locator: str | None = None

    @property
    def verified(self) -> bool:
        return self.state == VERIFIED


def knowledge_set_for_crop(crop_value: object) -> str | None:
    """`refbook:corn` для культуры, у которой есть справочник, иначе None."""
    filename = refbook_filename(crop_value)
    return f"{KNOWLEDGE_SET_PREFIX}{Path(filename).stem}" if filename else None


def canonical_record_digest(record: object) -> str:
    """sha256 канонического JSON записи целиком, включая `item_id` и пояснения.

    Грубо намеренно: любая правка записи снимает проверку. Выбирать, какие
    подполя «значимые», значит заводить произвол там, где нужен факт.
    """
    payload = json.dumps(record, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str)
    import hashlib

    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _refbook_path(knowledge_set: str, refbook_dir: Path) -> Path | None:
    if not knowledge_set.startswith(KNOWLEDGE_SET_PREFIX):
        return None
    slug = knowledge_set[len(KNOWLEDGE_SET_PREFIX):]
    path = refbook_dir / f"{slug}.yaml"
    return path if path.is_file() else None


def _load_yaml(path: Path) -> object:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _walk(node: object, trail: tuple[str, ...]) -> list[tuple[tuple[str, ...], dict]]:
    """Все записи-отображения справочника вместе с их путём."""
    found: list[tuple[tuple[str, ...], dict]] = []
    if isinstance(node, dict):
        found.append((trail, node))
        for key, value in node.items():
            found.extend(_walk(value, trail + (str(key),)))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(_walk(value, trail + (str(index),)))
    return found


def _find_item(refbook: dict, item_id: str) -> tuple[tuple[str, ...], dict] | None:
    matches = [(trail, record) for trail, record in _walk(refbook, ())
               if record.get("item_id") == item_id]
    return matches[0] if len(matches) == 1 else None


def _needs_review_open(refbook: dict, trail: tuple[str, ...]) -> str | None:
    """Открытый пункт проверки на самой записи или на любом её предке.

    `needs_review[].field` адресует точечным путём (`maturity_groups`,
    `yield_components.typical_tkw_g`). Путь записи сравнивается по сегментам,
    поэтому пункт на разделе закрывает и вложенную запись. Это единственное
    наследование состояния в резолвере, и оно направлено в сторону запрета.
    """
    for row in refbook.get("needs_review") or []:
        field = str((row or {}).get("field") or "").strip()
        if not field:
            continue
        flagged = tuple(part for part in field.split(".") if part)
        if trail[:len(flagged)] == flagged:
            return field
    return None


def item_state(knowledge_set: str, item_id: str, use: str, *,
               refbook_dir: Path | str | None = None,
               today: date | None = None) -> ItemState:
    """Состояние записи знания. Положительное – только `VERIFIED`."""
    if use not in APPROVED_USES:
        return ItemState(USE_UNKNOWN, f"использование «{use}» не входит в перечень допусков")

    directory = Path(refbook_dir) if refbook_dir is not None else REFBOOK_DIR
    path = _refbook_path(knowledge_set, directory)
    if path is None:
        return ItemState(KNOWLEDGE_SET_UNKNOWN,
                         f"набора знаний «{knowledge_set}» нет на диске")
    try:
        refbook = validate_refbook(_load_yaml(path) or {}, str(path))
    except (ArtifactContractError, OSError, ValueError) as exc:
        return ItemState(KNOWLEDGE_SET_UNKNOWN, f"справочник не читается: {exc}")

    located = _find_item(refbook, item_id)
    if located is None:
        return ItemState(ITEM_UNKNOWN,
                         f"записи «{item_id}» в наборе «{knowledge_set}» нет "
                         f"либо идентификатор повторяется")
    trail, record = located
    item_path = ".".join(trail)

    review_path = directory / REVIEW_DIRNAME / f"{Path(path).stem}.yaml"
    if not review_path.is_file():
        return ItemState(NOT_REVIEWED, "манифеста проверок для набора нет", item_path)
    try:
        manifest = validate_knowledge_review(_load_yaml(review_path) or {}, str(review_path))
    except (ArtifactContractError, OSError, ValueError) as exc:
        return ItemState(REVIEW_UNREADABLE, f"манифест проверок не читается: {exc}", item_path)
    if manifest.get("knowledge_set") != knowledge_set:
        return ItemState(REVIEW_UNREADABLE,
                         f"манифест объявляет набор «{manifest.get('knowledge_set')}», "
                         f"а спрошен «{knowledge_set}»", item_path)

    records = [row for row in manifest.get("records", []) if row.get("item_id") == item_id]
    if not records:
        return ItemState(NOT_REVIEWED, "записи о проверке нет", item_path)
    if len(records) > 1:
        return ItemState(CONFLICTING_REVIEWS,
                         f"на запись «{item_id}» приходится {len(records)} проверок",
                         item_path)
    review = records[0]
    source_id, locator = review.get("source_id"), review.get("locator")

    if review.get("decision") != "approved":
        return ItemState(REVIEW_REJECTED, "проверка завершилась отказом",
                         item_path, source_id, locator)

    flagged = _needs_review_open(refbook, trail)
    if flagged:
        return ItemState(NEEDS_REVIEW_OPEN,
                         f"в справочнике открыт пункт проверки «{flagged}»",
                         item_path, source_id, locator)

    if not (locator or "").strip():
        return ItemState(LOCATOR_MISSING, "локатор в записи о проверке пуст",
                         item_path, source_id, locator)
    if not (review.get("reviewed_claim") or "").strip():
        return ItemState(CLAIM_MISSING, "не названо, какое утверждение проверено",
                         item_path, source_id, locator)

    sources_path = directory / SOURCES_FILENAME
    if not sources_path.is_file():
        return ItemState(SOURCE_MISSING, "реестра источников нет",
                         item_path, source_id, locator)
    try:
        registry = validate_knowledge_sources(_load_yaml(sources_path) or {}, str(sources_path))
    except (ArtifactContractError, OSError, ValueError) as exc:
        return ItemState(SOURCE_MISSING, f"реестр источников не читается: {exc}",
                         item_path, source_id, locator)
    if not any(row.get("source_id") == source_id for row in registry.get("sources", [])):
        return ItemState(SOURCE_MISSING,
                         f"источника «{source_id}» нет в реестре",
                         item_path, source_id, locator)

    if canonical_record_digest(record) != review.get("record_sha256"):
        return ItemState(DIGEST_MISMATCH,
                         "запись изменилась после проверки: дайджест не совпадает",
                         item_path, source_id, locator)

    expires_at = review.get("expires_at")
    if expires_at:
        try:
            deadline = date.fromisoformat(expires_at)
        except ValueError:
            return ItemState(REVIEW_EXPIRED, f"срок проверки нечитаем: {expires_at}",
                             item_path, source_id, locator)
        if deadline < (today or date.today()):
            return ItemState(REVIEW_EXPIRED, f"срок проверки истёк {expires_at}",
                             item_path, source_id, locator)

    if use not in (review.get("approved_uses") or []):
        return ItemState(SCOPE_MISMATCH,
                         f"проверка не разрешает использование «{use}»",
                         item_path, source_id, locator)

    return ItemState(VERIFIED, f"проверено по источнику «{source_id}», {locator}",
                     item_path, source_id, locator)
