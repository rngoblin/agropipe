"""Чтение состояния конвейера с диска – никакой своей логики (TASK_dashboard.md,
п.3): стадия кейса определяется по меткам, которые уже пишут build_case.py,
render.py, intake.py, mark_analysis_started.py и outbound.py, а не по правилам,
придуманным здесь. Если для показа чего-то не хватает метки на диске – это
повод завести метку в конвейере, не повод считать её тут.

Ничего не пишет в cases/ – только Path.read_text/glob/stat. Единственная
запись, которую делает пакет dashboard, – кеш превью в dashboard/.cache/
(thumbs.py), вне cases/ намеренно (см. её докстринг)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import dashboard.config as config
import outbound
import outcome
import case_state
import owner_workflow_state
from safe_errors import safe_error_category
from dashboard import services
from dashboard.lifecycle import derive_case_lifecycle

STAGE_ORDER = [
    "черновик", "принят", "в разборе", "собран", "одобрен",
    "готов к отправке", "отправляется", "отправлен", "застрял", "повреждён",
]
# Стадии, на которых кейс может "зависнуть" достаточно надолго, чтобы это
# было находкой – "отправлен" уже финал, "застрял" и так виден отдельно.
STALE_STAGES = {"принят", "в разборе", "собран", "одобрен"}


def _mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return None


def _read_text(path: Path) -> str | None:
    try:
        if path.is_symlink():
            return None
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _read_json(path: Path):
    text = _read_text(path)
    if text is None:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"_parse_error": "файл есть, но не разобрался как JSON"}


def age_hours(since: datetime | None) -> float | None:
    if since is None:
        return None
    return (datetime.now() - since).total_seconds() / 3600


def _pdf_path(case_dir: Path) -> Path | None:
    pdfs = sorted(
        path for path in case_dir.glob("*_zakluchenie.pdf")
        if path.is_file() and not path.is_symlink()
    )
    return pdfs[0] if pdfs else None


def _list_pdf_path(case_dir: Path) -> Path | None:
    pdfs = sorted(
        path for path in case_dir.glob("*_list.pdf")
        if path.is_file() and not path.is_symlink()
    )
    return pdfs[0] if pdfs else None


def intake_fields(case_dir: Path) -> dict:
    text = _read_text(case_dir / "intake.md")
    if text is None:
        return {}
    fields, _ = outbound.parse_intake_md(text)
    return fields


def _field(fields: dict, key: str) -> str | None:
    # outbound._clean_value уже умеет снимать заглушки intake.py ("не
    # заявлено", "нет", "со слов X" -> "X") – та же функция, что и в
    # outbound.build_package(), не переписываю то же самое regex второй раз.
    return outbound._clean_value(fields.get(key))


def case_stage(case_dir: Path) -> tuple[str, datetime | None]:
    """(стадия, время последней смены стадии = mtime метки, которая её
    определила). Порядок проверки – от самого позднего исхода к самому
    раннему, первое совпадение и есть стадия."""
    sent = case_dir / "SENT"
    if sent.is_file():
        return "отправлен", _mtime(sent)
    stuck = case_dir / "STUCK"
    if stuck.is_file():
        return "застрял", _mtime(stuck)
    sending = case_dir / "SENDING"
    if sending.is_file():
        return "отправляется", _mtime(sending)
    send_requested = case_dir / "SEND_REQUESTED"
    if send_requested.is_file():
        return "готов к отправке", _mtime(send_requested)
    approved = case_dir / "APPROVED"
    if approved.is_file():
        return "одобрен", _mtime(approved)
    pdf = _pdf_path(case_dir)
    if pdf is not None:
        return "собран", _mtime(pdf)
    analysis_started = case_dir / "ANALYSIS_STARTED"
    if analysis_started.is_file():
        return "в разборе", _mtime(analysis_started)
    notified_assembled = case_dir / "NOTIFIED_ASSEMBLED"
    if notified_assembled.is_file():
        return "принят", _mtime(notified_assembled)
    # Кейсы, собранные вручную по РУНБУКУ (не через бота) не получают
    # NOTIFIED_ASSEMBLED вовсе – она пишется только "if api is not None"
    # (intake.py). Запасное время для "принят": intake.md, иначе сама папка.
    fallback = _mtime(case_dir / "intake.md") or _mtime(case_dir)
    return "принят", fallback


def workflow_stage_code(case_dir: Path) -> str:
    if (case_dir / "SENT").is_file():
        return "sent"
    if (case_dir / "STUCK").is_file():
        return "stuck"
    if (case_dir / "SENDING").is_file():
        return "sending"
    if (case_dir / "SEND_REQUESTED").is_file():
        return "send_requested"
    if (case_dir / "APPROVED").is_file():
        return "approved"
    if (case_dir / "publication.json").is_file():
        if (case_dir / "NOTIFIED_AWAITING_APPROVAL").is_file():
            return "awaiting_approval"
        return "report_ready"
    if _pdf_path(case_dir) is not None:
        return "report_ready_legacy"
    if (case_dir / "reasoning.json").is_file():
        return "reasoning_ready"
    if (case_dir / "extraction.json").is_file():
        return "extraction_ready"
    if (case_dir / "ANALYSIS_STARTED").is_file():
        return "extraction_pending"
    return "ready_for_analysis"


@dataclass
class CaseSummary:
    case_id: str
    stage: str
    stage_since: datetime | None
    stage_age_hours: float | None
    stale: bool
    culture: str | None
    region: str | None
    client: str | None
    max_user_id: int | None
    date_intake: str | None
    date_survey: str | None
    needs_review_reason: str | None
    privacy_review_reasons: list[str] | None
    stuck_reason: str | None
    awaiting_approval: bool
    # TASK_outcome_and_health.md, блок A4: только для отправленных – для
    # остального "нет ответа" было бы шумом (ответ ещё не может появиться),
    # не находкой.
    outcome_status: str | None
    state_issues: list[dict]
    stage_code: str
    classification: str
    created_at: datetime | None
    updated_at: datetime | None
    updated_age_hours: float | None
    revision: str | None
    confidence: int | None
    technical_stage: str
    operator_state: str
    attention_state: str
    attention_reasons: tuple[str, ...]
    delivery_state: str
    ready_to_send: bool
    publication_state: str
    privacy_state: str
    approval_state: str
    last_operator: str | None


def _client_label(fields: dict) -> str | None:
    return _field(fields, "отправитель") or _field(fields, "представитель") or _field(fields, "хозяйство")


def case_summary(case_dir: Path) -> CaseSummary:
    stage, since = case_stage(case_dir)
    issue_objects = case_state.validate_case_state(case_dir)
    state_issues = [issue.as_dict() for issue in issue_objects]
    try:
        operator_metadata = services.load_operator_metadata(case_dir)
        classification = (
            operator_metadata["classification"] if operator_metadata else "unclassified"
        )
    except Exception as exc:
        classification = "corrupt"
        state_issues.append({
            "severity": "CRITICAL",
            "code": "operator_metadata_invalid",
            "case": case_dir.name,
            "artifact": services.OPERATOR_METADATA_FILENAME,
            "detail": safe_error_category(type(exc).__name__),
            "operator_action": "restore or reclassify only after inspecting the evidence",
        })
    lifecycle = derive_case_lifecycle(case_dir, issues=issue_objects)
    if any(issue["severity"] == "CRITICAL" for issue in state_issues):
        stage, since = "повреждён", _mtime(case_dir)
    hours = age_hours(since)
    fields = intake_fields(case_dir)

    needs_review = case_dir / "NEEDS_REVIEW"
    needs_review_reason = _read_text(needs_review).strip() if needs_review.is_file() else None

    privacy = case_dir / "PRIVACY_REVIEW_REQUIRED"
    privacy_reasons = None
    if privacy.is_file():
        data = _read_json(privacy) or {}
        privacy_reasons = data.get("reasons", [])

    stuck = case_dir / "STUCK"
    stuck_reason = None
    if stuck.is_file():
        stuck_data = _read_json(stuck)
        if isinstance(stuck_data, dict) and not stuck_data.get("_parse_error"):
            stuck_reason = stuck_data.get("reason") or "причина не указана"
        else:
            stuck_reason = (_read_text(stuck) or "").strip()

    awaiting = (case_dir / "NOTIFIED_AWAITING_APPROVAL").is_file() and not (case_dir / "APPROVED").is_file()

    max_user_id_raw = fields.get("max_user_id")
    max_user_id = int(max_user_id_raw) if max_user_id_raw and str(max_user_id_raw).strip().isdigit() else None

    sent = (case_dir / "SENT").is_file()
    outcome_status = None
    if sent:
        try:
            outcome_status = outcome.status_code(outcome.load_outcome(case_dir))
        except Exception:
            outcome_status = None

    publication = _read_json(case_dir / "publication.json") or {}
    revision = publication.get("revision") if isinstance(publication, dict) else None
    score = _read_json(case_dir / "score.json") or {}
    confidence = None
    if isinstance(score, dict) and isinstance(score.get("confidence"), dict):
        value = score["confidence"].get("score")
        confidence = value if isinstance(value, int) else None
    tracked_times = [
        _mtime(case_dir / name)
        for name in (
            "intake.md", "extraction.json", "reasoning.json", "publication.json",
            "APPROVED", "SEND_REQUESTED", "SENDING", "SENT", "STUCK",
            services.OPERATOR_METADATA_FILENAME,
            case_state.OPERATOR_STATE_FILENAME,
            outbound.PRIVACY_REVIEWED_FILENAME,
        )
        if (case_dir / name).is_file()
    ]
    note_directory = case_dir / case_state.OPERATOR_NOTES_DIRNAME
    if note_directory.is_dir():
        tracked_times.extend(
            _mtime(path) for path in note_directory.glob("*.json") if path.is_file()
        )
    remote_directory = case_dir / "remote_bundles"
    if remote_directory.is_dir():
        tracked_times.extend(
            _mtime(path) for path in remote_directory.rglob("*.json") if path.is_file()
        )
    approval_exact = next(
        item.satisfied for item in lifecycle.readiness
        if item.code == "approval_exact"
    )
    try:
        has_superseded_approval = any(
            row.get("status") == "superseded"
            for row in case_state.approval_history(case_dir)
        )
    except Exception:
        has_superseded_approval = False

    return CaseSummary(
        case_id=case_dir.name,
        stage=stage,
        stage_since=since,
        stage_age_hours=hours,
        stale=stage in STALE_STAGES and hours is not None and hours >= config.STALE_CASE_HOURS,
        culture=_field(fields, "культура"),
        region=_field(fields, "регион"),
        client=_client_label(fields),
        max_user_id=max_user_id,
        date_intake=_field(fields, "обращение"),
        date_survey=_field(fields, "съёмка"),
        needs_review_reason=needs_review_reason,
        privacy_review_reasons=privacy_reasons,
        stuck_reason=stuck_reason,
        awaiting_approval=awaiting,
        outcome_status=outcome_status,
        state_issues=state_issues,
        stage_code="corrupt" if stage == "повреждён" else workflow_stage_code(case_dir),
        classification=classification,
        created_at=_mtime(case_dir / "intake.md") or _mtime(case_dir),
        updated_at=max((value for value in tracked_times if value), default=since),
        updated_age_hours=age_hours(
            max((value for value in tracked_times if value), default=since)
        ),
        revision=revision,
        confidence=confidence,
        technical_stage=lifecycle.technical_stage,
        operator_state=lifecycle.operator_state,
        attention_state=lifecycle.attention_state,
        attention_reasons=lifecycle.attention_reasons,
        delivery_state=lifecycle.delivery_state,
        ready_to_send=lifecycle.ready_to_send,
        publication_state=(
            "COMMITTED"
            if lifecycle.current_revision is not None
            else ("INVALID" if (case_dir / "publication.json").is_file() else "MISSING")
        ),
        privacy_state=lifecycle.privacy_state,
        approval_state=(
            "CURRENT" if approval_exact
            else ("SUPERSEDED" if has_superseded_approval else "REQUIRED")
        ),
        last_operator=lifecycle.last_operator,
    )


def list_case_dirs() -> list[Path]:
    """Папки, начинающиеся с "_", – не кейсы: `_draft` (черновики, свой
    обход в list_drafts), `_pre_*` (архивные рендеры внутри кейса, сюда
    не попадают – это не имя папки кейса) и любая другая служебная/
    синтетическая папка верхнего уровня cases/ (тот же принцип, что и
    в list_drafts для _stale/_last_case)."""
    if not config.CASES_DIR.is_dir():
        return []
    return sorted(
        p for p in config.CASES_DIR.iterdir()
        if p.is_dir() and not p.name.startswith(("_", "."))
    )


def list_cases(*, include_archived: bool = False) -> list[CaseSummary]:
    rows = [case_summary(d) for d in list_case_dirs()]
    if include_archived:
        return rows
    return [row for row in rows if row.operator_state != "ARCHIVED"]


@dataclass
class DraftSummary:
    user_id: str
    name: str | None
    photos: int
    voice: int
    texts: int
    last_activity: datetime | None
    idle_hours: float | None
    abandoned: bool
    state_issues: list[dict]


def _dir_last_activity(d: Path) -> datetime | None:
    files = [p for p in d.rglob("*") if p.is_file()]
    if not files:
        return None
    return datetime.fromtimestamp(max(p.stat().st_mtime for p in files))


def list_drafts() -> list[DraftSummary]:
    if not config.DRAFTS_DIR.is_dir():
        return []
    out = []
    for d in sorted(config.DRAFTS_DIR.iterdir()):
        # cases/_draft/ несёт не только черновики по user_id, но и свою
        # служебную бухгалтерию – _stale/ (архив просроченных черновиков,
        # intake.py.reset_draft_if_stale) и _last_case/ (метки последнего
        # кейса, intake.py.record_last_case). Оба начинаются с "_" – тот же
        # признак, по которому cases/ отличает служебные/синтетические папки
        # от настоящих кейсов (list_case_dirs ниже), не два разных правила.
        if not d.is_dir() or d.name.startswith("_"):
            continue
        meta = _read_json(d / "meta.json") or {}
        last = _dir_last_activity(d)
        hours = age_hours(last)
        state_issues = [issue.as_dict() for issue in case_state.validate_draft_state(d)]
        out.append(DraftSummary(
            user_id=d.name,
            name=meta.get("name"),
            photos=meta.get("photos", 0),
            voice=meta.get("voice", 0),
            texts=meta.get("texts", 0),
            last_activity=last,
            idle_hours=hours,
            abandoned=hours is not None and hours >= config.DRAFT_ABANDONED_HOURS,
            state_issues=state_issues,
        ))
    return out


@dataclass
class AttentionBoard:
    corrupt: list[CaseSummary] = field(default_factory=list)
    needs_review: list[CaseSummary] = field(default_factory=list)
    privacy_review: list[CaseSummary] = field(default_factory=list)
    stuck: list[CaseSummary] = field(default_factory=list)
    awaiting_approval: list[CaseSummary] = field(default_factory=list)
    stale: list[CaseSummary] = field(default_factory=list)
    abandoned_drafts: list[DraftSummary] = field(default_factory=list)
    corrupt_drafts: list[DraftSummary] = field(default_factory=list)
    audit_required: list[CaseSummary] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not any([self.corrupt, self.needs_review, self.privacy_review, self.stuck,
                        self.awaiting_approval, self.stale, self.abandoned_drafts,
                        self.corrupt_drafts, self.audit_required])


def attention_board(cases: list[CaseSummary] | None = None,
                     drafts: list[DraftSummary] | None = None) -> AttentionBoard:
    cases = list_cases() if cases is None else cases
    drafts = list_drafts() if drafts is None else drafts
    board = AttentionBoard()
    for c in cases:
        if any(issue["severity"] == "CRITICAL" for issue in c.state_issues):
            board.corrupt.append(c)
        if c.needs_review_reason is not None:
            board.needs_review.append(c)
        if c.privacy_review_reasons is not None:
            board.privacy_review.append(c)
        if c.stuck_reason is not None:
            board.stuck.append(c)
        if c.awaiting_approval or c.technical_stage == "APPROVAL_REQUIRED":
            board.awaiting_approval.append(c)
        if "unresolved_audit_action" in c.attention_reasons:
            board.audit_required.append(c)
        if c.stale:
            board.stale.append(c)
    board.abandoned_drafts = [d for d in drafts if d.abandoned]
    board.corrupt_drafts = [d for d in drafts if d.state_issues]
    return board


# ---------- карточка кейса (4.3) ----------

ARTIFACT_FILES = ["extraction.json", "score.json", "cropcalc.json", "geo.json",
                   "weather.json", "reasoning.json", "case.json"]

# (метка на диске, подпись в истории)
HISTORY_MARKERS = [
    ("AUTO_CLASSIFIED_TEST_OWNER.json", "owner case автоматически классифицирован TEST", "classified_at"),
    ("NOTIFIED_ASSEMBLED", "принят", None),
    ("ANALYSIS_STARTED", "разбор начат", None),
    ("extraction.json", "extraction artifact готов", None),
    ("reasoning.json", "reasoning artifact готов", None),
    ("case.json", "case artifact собран", None),
    ("publication.json", "публикация собрана", "committed_at"),
    ("NOTIFIED_AWAITING_APPROVAL", "запрошено одобрение", "sent_at"),
    ("APPROVED", "точная публикация одобрена", "approved_at"),
    ("SEND_REQUESTED", "отправка запрошена оператором", "requested_at"),
    ("SENDING", "отправка начата", "started_at"),
    ("SENT", "доставка подтверждена", "sent_at"),
    ("STUCK", "доставка остановлена как неоднозначная", "detected_at"),
    (".CASE_MUTATION.json", "изменение кейса начато", "started_at"),
]


def _parse_event_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def case_history(case_dir: Path) -> list[dict]:
    out = []
    intake = case_dir / "intake.md"
    if intake.is_file():
        out.append({
            "label": "intake зафиксирован",
            "when": _mtime(intake),
            "authoritative": False,
        })
    for marker_name, label, timestamp_key in HISTORY_MARKERS:
        path = case_dir / marker_name
        if not path.is_file():
            continue
        when = None
        authoritative = False
        if timestamp_key:
            payload = _read_json(path)
            if isinstance(payload, dict):
                when = _parse_event_time(payload.get(timestamp_key))
                authoritative = when is not None
        else:
            when = _parse_event_time(_read_text(path))
            authoritative = when is not None
        if when is None:
            when = _mtime(path)
        if when is not None:
            out.append({"label": label, "when": when, "authoritative": authoritative})
    try:
        operator_state = case_state.load_operator_state(case_dir)
        for row in operator_state["history"]:
            when = _parse_event_time(row.get("at"))
            if when is not None:
                out.append({
                    "label": f"operator state → {row['state']}: {row['reason']}",
                    "when": when,
                    "authoritative": True,
                    "operator": row["by"],
                })
    except Exception:
        pass
    try:
        for row in case_state.approval_history(case_dir):
            when = _parse_event_time(row.get("recorded_at"))
            if when is not None:
                out.append({
                    "label": f"approval {row.get('status', 'event')}",
                    "when": when,
                    "authoritative": True,
                    "operator": row.get("approved_by"),
                })
    except Exception:
        pass
    delivery_dir = case_dir / case_state.DELIVERY_HISTORY_DIRNAME
    if delivery_dir.is_dir():
        for path in sorted(delivery_dir.glob("*.json")):
            payload = _read_json(path)
            if not isinstance(payload, dict) or payload.get("_parse_error"):
                continue
            when = _parse_event_time(
                payload.get("recorded_at")
                or payload.get("at")
                or payload.get("started_at")
                or payload.get("sent_at")
            )
            if when is not None:
                out.append({
                    "label": "delivery event " + str(
                        payload.get("status") or payload.get("kind") or path.stem
                    ),
                    "when": when,
                    "authoritative": True,
                })
    try:
        for row in case_state.operator_notes(case_dir):
            when = _parse_event_time(row["created_at"])
            if when is not None:
                out.append({
                    "label": "operator note added",
                    "when": when,
                    "authoritative": True,
                    "operator": row["operator"],
                })
    except Exception:
        pass
    out.sort(key=lambda row: row["when"])
    return out


def case_artifacts(case_dir: Path) -> dict:
    return {name: _read_json(case_dir / name) for name in ARTIFACT_FILES
            if (case_dir / name).is_file()}


def case_photos(case_dir: Path) -> list[str]:
    photos_dir = case_dir / "photos"
    if not photos_dir.is_dir() or photos_dir.is_symlink():
        return []
    exts = (".jpg", ".jpeg", ".png", ".webp")
    return [
        p.name for p in sorted(photos_dir.iterdir())
        if p.suffix.lower() in exts and p.is_file() and not p.is_symlink()
    ]


def case_audio(case_dir: Path) -> list[dict]:
    exts = {".mp3", ".ogg", ".wav", ".m4a", ".webm"}
    candidates = [
        path for path in case_dir.iterdir()
        if path.is_file() and not path.is_symlink() and path.suffix.lower() in exts
    ]
    voice_dir = case_dir / "voice"
    if voice_dir.is_dir() and not voice_dir.is_symlink():
        candidates.extend(
            path for path in voice_dir.iterdir()
            if path.is_file() and not path.is_symlink() and path.suffix.lower() in exts
        )
    return [
        {
            "index": index,
            "name": path.name,
            "relative": str(path.relative_to(case_dir)),
            "size_bytes": path.stat().st_size,
        }
        for index, path in enumerate(sorted(candidates), start=1)
    ]


def _safe_workflow_marker(case_dir: Path, name: str, kind: str) -> dict | None:
    path = case_dir / name
    if not path.is_file():
        return None
    try:
        return case_state.load_workflow_marker(path, kind)
    except Exception:
        return None


def delivery_history(case_dir: Path) -> list[dict]:
    rows = []
    directory = case_dir / case_state.DELIVERY_HISTORY_DIRNAME
    if not directory.is_dir():
        return rows
    for path in sorted(directory.glob("*.json")):
        payload = _read_json(path)
        if not isinstance(payload, dict) or payload.get("_parse_error"):
            continue
        for event in payload.get("events", []):
            if not isinstance(event, dict):
                continue
            rows.append({
                "attempt_id": payload.get("attempt_id") or path.stem,
                "category": event.get("category") or "unknown",
                "recorded_at": _parse_event_time(event.get("recorded_at")),
                "operator": event.get("operator"),
                "reason": event.get("reason"),
            })
    rows.sort(key=lambda row: row["recorded_at"] or datetime.min)
    return rows


def case_detail(case_id: str) -> dict | None:
    case_dir = config.CASES_DIR / case_id
    if not case_dir.is_dir() or case_id.startswith(("_", ".")):
        return None
    summary = case_summary(case_dir)
    publication = None
    publication_error = None
    try:
        if (case_dir / "publication.json").is_symlink():
            raise ValueError("publication manifest symlink is forbidden")
        publication = case_state.load_publication(case_dir)
        if publication is not None:
            case_state.current_case_binding(case_dir)
    except Exception:
        publication_error = "publication_invalid"
        publication = None
    artifact_by_role = {
        item["role"]: item for item in (publication or {}).get("artifacts", [])
    }
    zakl = artifact_by_role.get("zakluchenie_pdf")
    lst = artifact_by_role.get("list_pdf")
    if publication is None:
        legacy_zakl = _pdf_path(case_dir)
        legacy_lst = _list_pdf_path(case_dir)
        zakl = {"filename": legacy_zakl.name, "sha256": None} if legacy_zakl else None
        lst = {"filename": legacy_lst.name, "sha256": None} if legacy_lst else None
    # R10-H4B: одобрение и отправка привязаны к клиентскому артефакту
    # (case_state.current_case_binding). У публикаций до H4B роли report_pdf
    # нет – там клиентским остаётся прежнее заключение.
    client_pdf = artifact_by_role.get(case_state.CLIENT_PUBLICATION_ROLE) or zakl
    attempts = _read_json(case_dir / "delivery_attempts.json")
    try:
        outcome_data = outcome.load_outcome(case_dir)
    except Exception:
        outcome_data = None
    observation = services.observe_case(case_dir)
    lifecycle = derive_case_lifecycle(case_dir)
    audio = case_audio(case_dir)
    try:
        owner_workflow = owner_workflow_state.load(case_dir)
    except Exception:
        owner_workflow = {
            "status": "CORRUPT",
            "current_stage": "STATE_INVALID",
            "blocker": {"category": "state_invalid", "detail": "owner_workflow.json"},
        }
    if owner_workflow:
        started = _parse_event_time(owner_workflow.get("started_at"))
        updated = _parse_event_time(owner_workflow.get("updated_at"))
        delivery_stage = (
            "SENT" if (case_dir / "SENT").is_file()
            else "SENDING" if (case_dir / "SENDING").is_file()
            else "APPROVED_SEND_REQUESTED"
            if (case_dir / "SEND_REQUESTED").is_file()
            else None
        )
        owner_workflow = {
            **owner_workflow,
            "display_stage": delivery_stage or owner_workflow.get("current_stage"),
            "elapsed_seconds": (
                round((updated - started).total_seconds(), 1)
                if started is not None and updated is not None
                else None
            ),
        }
    ready_notification = _read_json(case_dir / "NOTIFIED_AWAITING_APPROVAL")
    workflow = {
        "approval": _safe_workflow_marker(case_dir, "APPROVED", "approved"),
        "send_request": _safe_workflow_marker(
            case_dir, "SEND_REQUESTED", "send_requested"
        ),
        "sending": _safe_workflow_marker(case_dir, "SENDING", "sending"),
        "sent": _safe_workflow_marker(case_dir, "SENT", "sent"),
        "stuck": _safe_workflow_marker(case_dir, "STUCK", "stuck"),
    }
    try:
        notes = case_state.operator_notes(case_dir)
    except Exception:
        notes = []
    return {
        "summary": summary,
        "intake_md": _read_text(case_dir / "intake.md"),
        "photos": case_photos(case_dir),
        "photo_metadata": [
            {"name": name, "size_bytes": (case_dir / "photos" / name).stat().st_size}
            for name in case_photos(case_dir)
        ],
        "audio": audio,
        "voice_transcript": _read_text(case_dir / "voice.txt"),
        "artifacts": case_artifacts(case_dir),
        "artifact_names": [n for n in ARTIFACT_FILES if (case_dir / n).is_file()],
        "zakluchenie_pdf": zakl,
        "list_pdf": lst,
        "client_pdf": client_pdf,
        "publication": publication,
        "publication_error": publication_error,
        "observation": observation,
        "lifecycle": lifecycle,
        "workflow": workflow,
        "owner_workflow": owner_workflow,
        "quality_gate": __import__("v6.runtime_gate",fromlist=["read"]).read(case_dir),
        "ready_notification": ready_notification,
        "approval_history": case_state.approval_history(case_dir),
        "history": case_history(case_dir),
        "notes": _read_text(case_dir / "NOTES.md"),
        "operator_notes": notes,
        "delivery_attempts": attempts,
        "delivery_history": delivery_history(case_dir),
        "outcome": outcome_data,
    }


# ---------- клиенты (4.4) ----------

@dataclass
class ClientSummary:
    key: str
    max_user_id: int | None
    name: str | None
    case_count: int
    last_case_at: datetime | None
    by_stage: dict


def clients_summary(cases: list[CaseSummary] | None = None) -> list[ClientSummary]:
    cases = list_cases() if cases is None else cases
    groups: dict[str, list[CaseSummary]] = {}
    for c in cases:
        key = str(c.max_user_id) if c.max_user_id is not None else f"без max_user_id: {c.client or c.case_id}"
        groups.setdefault(key, []).append(c)
    out = []
    for key, group in groups.items():
        by_stage: dict[str, int] = {}
        for c in group:
            by_stage[c.stage] = by_stage.get(c.stage, 0) + 1
        last = max((c.stage_since for c in group if c.stage_since), default=None)
        out.append(ClientSummary(
            key=key,
            max_user_id=group[0].max_user_id,
            name=group[0].client,
            case_count=len(group),
            last_case_at=last,
            by_stage=by_stage,
        ))
    out.sort(key=lambda cs: cs.last_case_at or datetime.min, reverse=True)
    return out


# ---------- обратная связь по результату (TASK_outcome_and_health.md, A4) ----------

@dataclass
class OutcomeStats:
    issued: int      # заключений выпущено (SENT)
    answered: int    # из них есть outcome.json
    confirmed: int   # из ответивших — "ведущая версия верна"


def outcome_stats(cases: list[CaseSummary] | None = None) -> OutcomeStats:
    """Три сырых числа, без графиков и процентов точности – их рано считать
    на выборке меньше полусотни (TASK_outcome_and_health.md, "Чего не
    делать"). outcome_status уже посчитан в case_summary(), только для
    отправленных кейсов (None у остальных)."""
    cases = list_cases() if cases is None else cases
    issued = [c for c in cases if c.outcome_status is not None]
    answered = [c for c in issued if c.outcome_status != outcome.NO_ANSWER]
    confirmed = [c for c in answered if c.outcome_status == "confirmed"]
    return OutcomeStats(issued=len(issued), answered=len(answered), confirmed=len(confirmed))
