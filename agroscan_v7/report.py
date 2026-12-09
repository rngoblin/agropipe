"""Isolated A4 renderer for immutable diagnostic evidence."""

import base64
import hashlib
from html import escape
from io import BytesIO
from pathlib import Path
import secrets
from weasyprint import HTML
from weasyprint.urls import URLFetcherResponse
from pypdf import PdfReader
from .contracts import observations, reasoning_v2
from .report_composer import ReportComposer, CompositionError
from datetime import datetime, timezone
from .images import validate_inline
from .store import Conflict, canonical

PROFESSIONAL_PAGE_LIMIT = 12

FONTS = Path(__file__).resolve().parents[1] / "template/fonts"
CROPS = {
    "UNKNOWN": "Не установлена",
    "sunflower": "Подсолнечник",
    "corn": "Кукуруза",
    "winter_wheat": "Озимая пшеница",
}


class ReportError(ValueError):
    pass


def _painted_images(page):
    """Count images used in page content, excluding shared but unused resources."""
    resources = (page["/Resources"].get("/XObject", {}) if "/Resources" in page else {})
    if hasattr(resources, "get_object"):
        resources = resources.get_object()
    contents = page.get_contents()
    if contents is None:
        return 0
    return sum(operator == b"Do" and arguments[0] in resources
               and resources[arguments[0]].get_object().get("/Subtype") == "/Image"
               for arguments, operator in contents.operations)


def _verify_pdf(pdf, photo_count, *, max_pages, title=None):
    if not isinstance(pdf, bytes) or not pdf.startswith(b"%PDF-") or len(pdf) > 5_000_000:
        raise ReportError("invalid_pdf")
    reader = PdfReader(BytesIO(pdf))
    if (not 1 <= len(reader.pages) <= max_pages
            or sum(_painted_images(page) for page in reader.pages) != photo_count
            or any(abs(float(page.mediabox.width) - 595.276) > 0.1
                   or abs(float(page.mediabox.height) - 841.89) > 0.1 for page in reader.pages)
            or title and title not in " ".join(reader.pages[0].extract_text().split())):
        raise ReportError("pdf_verification_failed")


def fetch(url, *args, **kwargs):
    permitted = {
        (FONTS / name).as_uri()
        for name in ("IBMPlexSans-Regular.woff", "IBMPlexSans-SemiBold.woff")
    }
    if url not in permitted and not url.startswith("data:image/jpeg;base64,"):
        raise ReportError("external_resource_forbidden")
    if url in permitted:
        from urllib.parse import unquote, urlsplit

        return URLFetcherResponse(
            url,
            body=Path(unquote(urlsplit(url).path)).read_bytes(),
            headers={"Content-Type": "font/woff"},
        )
    return URLFetcherResponse(
        url,
        body=base64.b64decode(url.split(",", 1)[1], validate=True),
        headers={"Content-Type": "image/jpeg"},
    )


def render(case, revision, normalized, result, *, report_date=None, restricted=False):
    validate_inline(normalized["images"])
    obs = observations(
        result["observations"], photo_ids=[i["id"] for i in normalized["images"]]
    )
    reason = reasoning_v2(result["assessment"], accepted_observations=obs)
    if result["schema"] != "agro.v7.validated-assessment/v1":
        raise ReportError("validation_required")
    manifest = [
        {k: i[k] for k in ("id", "sha256", "source_sha256")}
        for i in normalized["images"]
    ]
    if manifest != result["photos"]:
        raise ReportError("photo_binding_mismatch")
    e = lambda value: escape(str(value), quote=True)
    from . import premium_report, texts

    def rows(items):
        return "<ul>" + "".join("<li>" + e(i) + "</li>" for i in items) + "</ul>"

    gate = result.get("quality_gate", {})
    date = report_date or datetime.now(timezone.utc).strftime("%d.%m.%Y")
    title = texts.TEXT["report_title"]
    premium = restricted or gate.get("status") == "PASS"
    rules = ""
    if premium:
        try:
            title, body = premium_report.render_body(normalized, result, date, restricted=restricted, case_id=case, revision=revision)
            rules = premium_report.CSS.read_text(encoding="utf-8")
        except (ValueError, KeyError, TypeError) as exc:
            raise ReportError("report_projection_invalid") from exc
    else:
        try:
            model = ReportComposer().compose(
                obs, reason, allow_legacy_edition=True
            )
        except CompositionError as exc:
            raise ReportError(str(exc)) from exc
        source_labels = {i["id"]: f"F{n}" for n, i in enumerate(normalized["images"], start=1)}
        photos = premium_report._photo_strip(normalized["images"], source_labels, {})
        source_labels["client_text"] = "со слов клиента"
        observation_rows = [
            o["text"] + " (" + ", ".join(source_labels[r] for r in o["source_refs"]) + ")"
            for o in model.observations
        ]
        hypotheses = []
        confidence = {"low": "низкая", "medium": "средняя", "high": "высокая"}
        counter_evidence = []
        for h in model.hypotheses:
            hypotheses.append(
                h["label"] + ". Уверенность: " + confidence[h["confidence"]] + "."
            )
            # Only reviewed concrete statements; otherwise retain contrary refs in full analysis.
            if h.get("counter_evidence") and h["counter_evidence"] not in counter_evidence:
                counter_evidence.append(h["counter_evidence"])
        contrary_html = "".join(
            '<p class="counter">' + e(t) + "</p>" for t in counter_evidence
        )
        body = f"""<header class="masthead"><span class="brand">AGROSCAN</span>
        <span class="detail">Диагностика растений<br>{e(date)}</span></header>
        <h1>Агрономическое заключение</h1>
        <p class="crop">Культура со слов клиента: {e(CROPS[normalized["crop"]])}</p>
        <p class="summary">{e(model.summary)}</p>
        {photos}
        <h2>Ключевые наблюдения</h2>{rows(observation_rows or ["Недостаточно различимых признаков."])}
        <h2>Возможные причины</h2>{rows(hypotheses or ["Обоснованная диагностическая гипотеза отсутствует."])}{contrary_html}
        <h2>Практические действия</h2><ol class="priorities">{"".join("<li>" + e(a) + "</li>" for a in model.actions)}</ol>
        <div class="caveat"><strong>Ограничения оценки.</strong> {e(model.uncertainty)}</div>
        <footer>Предварительное заключение · Для внутренней приёмки</footer>"""
        rules = premium_report.CSS.read_text(encoding="utf-8") + """
        h2{margin-top:3mm;text-transform:uppercase;font-size:10pt}
        ul{margin:0;padding-left:4.8mm}li{margin-bottom:1.2mm}
        .crop{color:#53625a;margin:0 0 2mm}.caveat{margin-top:3mm}
        """
    css = f"""@font-face{{font-family:Plex;src:url('{(FONTS / "IBMPlexSans-Regular.woff").as_uri()}')}}
    @font-face{{font-family:Plex;src:url('{(FONTS / "IBMPlexSans-SemiBold.woff").as_uri()}');font-weight:600}}
    {rules}"""
    doc = HTML(
        string='<html lang="ru"><meta charset="utf-8"><style>'
        + css
        + "</style>"
        + body
        + "</html>",
        url_fetcher=fetch,
    ).render()
    max_pages = PROFESSIONAL_PAGE_LIMIT if premium else 1
    if not 1 <= len(doc.pages) <= max_pages:
        raise ReportError("composition_requires_review:report_overflow")
    identifier = hashlib.sha256(canonical(["agroscan-v7-report", case, revision]).encode()).hexdigest()
    pdf = doc.write_pdf(pdf_identifier=identifier.encode("ascii"), custom_metadata=False)
    _verify_pdf(pdf, len(normalized["images"]), max_pages=max_pages, title=title)
    return pdf


def run_once(store, renderer=render, *, case_id=None, commercial=False):
    job = store.claim(stages=("RENDERING",), lease_seconds=120, case_id=case_id, commercial=commercial)
    if job is None:
        return False
    case = job["case_id"]
    try:
        normalized = store.checkpoint(case, "NORMALIZING", cycle=job["cycle"])
        result = store.checkpoint(case, "VALIDATING", cycle=job["cycle"])
        with store.db() as db:
            revision = db.execute(
                "SELECT coalesce(max(revision),0)+1 FROM reports WHERE case_id=?",
                (case,),
            ).fetchone()[0]
        pdf = renderer(case, revision, normalized, result)
        # Check renderer boundary independently, including injected implementations.
        max_pages = PROFESSIONAL_PAGE_LIMIT if result.get("quality_gate", {}).get("status") == "PASS" else 1
        _verify_pdf(pdf, len(normalized["images"]), max_pages=max_pages)
        sha = hashlib.sha256(pdf).hexdigest()
        ident = secrets.token_hex(16)
        with store.db(write=True) as db:
            current = store._leased(db, job["lease"])
            db.execute(
                "INSERT INTO reports VALUES(?,?,?,?,?,?,?)",
                (
                    ident,
                    case,
                    revision,
                    sha,
                    pdf,
                    hashlib.sha256(canonical(result).encode()).hexdigest(),
                    store.now(),
                ),
            )
            store._complete(
                db,
                current,
                canonical(
                    {
                        "schema": "agro.v7.report/v1",
                        "report_id": ident,
                        "revision": revision,
                        "sha256": sha,
                    }
                ),
            )
    except Conflict:
        raise
    except ReportError as exc:
        category = (
            "report_composition_requires_review"
            if str(exc).startswith("composition_requires_review:")
            else "report_render_failed"
        )
        store.block(job["lease"], category)
    except Exception:
        store.block(job["lease"], "report_render_failed")
    return True
