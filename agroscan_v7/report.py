"""Small isolated one-page renderer. Stored evidence -> immutable PDF revision."""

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

FONTS = Path(__file__).resolve().parents[1] / "template/fonts"
CROPS = {
    "UNKNOWN": "Не установлена",
    "sunflower": "Подсолнечник",
    "corn": "Кукуруза",
    "winter_wheat": "Озимая пшеница",
}


class ReportError(ValueError):
    pass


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
    from . import texts

    def rows(items):
        return "<ul>" + "".join("<li>" + e(i) + "</li>" for i in items) + "</ul>"

    photos = "".join(
        '<div class="photo"><img src="'
        + i["data_uri"]
        + '"><span>'
        + e(texts.text("report_photo_caption", number=n + 1))
        + "</span></div>"
        for n, i in enumerate(normalized["images"])
    )
    gate = result.get("quality_gate", {})
    date = report_date or datetime.now(timezone.utc).strftime("%d.%m.%Y")
    title = texts.TEXT["report_title"]
    if restricted or gate.get("status") == "PASS":
        from . import client_report

        try:
            if restricted:
                if gate.get("status") not in ("CLARIFY", "HOLD"):
                    raise ValueError("restricted_report_requires_non_pass")
                title_key, sections = client_report.restricted_sections(normalized, result)
                title = texts.TEXT[title_key]
            else:
                sections = client_report.sections(normalized, result)
        except (ValueError, KeyError, TypeError) as exc:
            raise ReportError("report_projection_invalid") from exc
        body = (
            f'<div class="brand">АГРОСКАН <span>{e(date)}</span></div>'
            f'<h1>{e(title)}</h1>'
            f'<div class="photos">{photos}</div>'
            + "".join(f"<h2>{e(texts.TEXT[title])}</h2>{rows(items)}" for title, items in sections)
        )
    else:
        try:
            model = ReportComposer().compose(
                obs, reason, allow_legacy_edition=True
            )
        except CompositionError as exc:
            raise ReportError(str(exc)) from exc
        source_labels = {
            i["id"]: "фото " + str(n + 1) for n, i in enumerate(normalized["images"])
        }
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
        body = f"""<div class="brand">AGROSCAN <span>{e(date)} · {e(case[:12])}</span></div>
        <h1>Агрономическое заключение</h1>
        <p class="crop">Культура со слов клиента: {e(CROPS[normalized["crop"]])}</p>
        <p class="summary">{e(model.summary)}</p>
        <div class="photos">{photos}</div>
        <h2>01 / Ключевые наблюдения</h2>{rows(observation_rows or ["Недостаточно различимых признаков."])}
        <h2>02 / Возможные причины</h2>{rows(hypotheses or ["Обоснованная диагностическая гипотеза отсутствует."])}{contrary_html}
        <h2>03 / Практические действия</h2><ol>{"".join("<li>" + e(a) + "</li>" for a in model.actions)}</ol>
        <div class="caveat"><strong>Ограничения оценки.</strong> {e(model.uncertainty)}</div>
        <footer>Report {model.version} · Редакция {revision} · Кейс {e(case)}<br>
        Предварительное заключение · Для внутренней приёмки</footer>"""
    css = f"""@font-face{{font-family:Plex;src:url('{(FONTS / "IBMPlexSans-Regular.woff").as_uri()}')}}
    @font-face{{font-family:Plex;src:url('{(FONTS / "IBMPlexSans-SemiBold.woff").as_uri()}');font-weight:600}}
    @page{{size:A4;margin:13mm 15mm}}*{{box-sizing:border-box}}
    body{{font:10pt Plex;color:#202020;line-height:1.24;margin:0;overflow-wrap:anywhere}}
    .brand{{font-weight:600;border-bottom:1px solid #264a36;color:#264a36;padding-bottom:2mm;font-size:16pt;letter-spacing:1px}}
    .brand span{{float:right;font-size:8pt;font-weight:400;letter-spacing:0;padding-top:2mm}}
    h1{{font-size:21pt;font-weight:600;margin:4mm 0 2mm;line-height:1.1}}
    .crop{{font-size:8pt;color:#555;margin:0 0 2mm}}
    .summary{{font-size:11pt;line-height:1.3;margin:0 0 3mm}}
    .photos{{display:flex;gap:3mm;margin:3mm 0 4mm}}
    .photo{{width:42.75mm;text-align:left;font-size:8pt;color:#555}}
    .photo img{{width:42.75mm;height:44mm;object-fit:contain;display:block;margin-bottom:1mm}}
    h2{{font-size:10pt;text-transform:uppercase;letter-spacing:.5px;border-top:0.5px solid #999;padding-top:2mm;margin:3mm 0 1.5mm;break-after:avoid}}
    ul,ol{{margin:0;padding-left:5mm}}li{{margin-bottom:1.8mm;break-inside:avoid}}
    .counter{{font-size:10pt;color:#444;margin:2mm 0}}
    .caveat{{font-size:10pt;color:#444;margin-top:3mm;line-height:1.22}}
    footer{{border-top:0.5px solid #999;margin-top:3mm;padding-top:2mm;font-size:7.5pt;color:#555}}
    """
    doc = HTML(
        string='<html lang="ru"><meta charset="utf-8"><style>'
        + css
        + "</style>"
        + body
        + "</html>",
        url_fetcher=fetch,
    ).render()
    if len(doc.pages) != 1:
        raise ReportError("composition_requires_review:report_overflow")
    pdf = doc.write_pdf(pdf_identifier=b"agroscan-v7-report", custom_metadata=False)
    reader = PdfReader(BytesIO(pdf))
    if (
        len(reader.pages) != 1
        or len(reader.pages[0].images) != len(normalized["images"])
        or title not in " ".join(reader.pages[0].extract_text().split())
    ):
        raise ReportError("pdf_verification_failed")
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
        if not isinstance(pdf, bytes) or not pdf.startswith(b"%PDF-"):
            raise ReportError("invalid_pdf")
        reader = PdfReader(BytesIO(pdf))
        if len(reader.pages) != 1 or len(reader.pages[0].images) != len(
            normalized["images"]
        ):
            raise ReportError("invalid_pdf")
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
