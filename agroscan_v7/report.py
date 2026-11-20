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
from .contracts import observations, reasoning_v2, ACTION_TEXT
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


def render(case, revision, normalized, result):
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

    def rows(items):
        return "<ul>" + "".join("<li>" + e(i) + "</li>" for i in items) + "</ul>"

    photos = "".join(
        '<div class="photo"><img src="'
        + i["data_uri"]
        + '"><span>Фото '
        + str(n + 1)
        + "</span></div>"
        for n, i in enumerate(normalized["images"])
    )
    labels = {o["id"]: str(n + 1) for n, o in enumerate(obs["observations"])}
    source_labels = {
        i["id"]: "фото " + str(n + 1) for n, i in enumerate(normalized["images"])
    }
    source_labels["client_text"] = "со слов клиента"
    observation_rows = [
        labels[o["id"]]
        + ". "
        + o["text"]
        + " ("
        + ", ".join(source_labels[r] for r in o["source_refs"])
        + ")"
        for o in obs["observations"]
    ]
    hypotheses = [
        str(n + 1)
        + ". "
        + h["label"]
        + " · "
        + {"low": "низкая", "medium": "средняя", "high": "высокая"}[h["confidence"]]
        + " уверенность; наблюдения: "
        + ", ".join(labels[r] for r in h["supporting_refs"])
        for n, h in enumerate(reason["hypotheses"])
    ]
    missing = list(
        dict.fromkeys(reason["missing_information"] or obs["missing_evidence"])
    )
    body = f"""<div class="brand">AGROSCAN <span>Дело {e(case)} · Редакция {revision}</span></div>
    <div class="photos">{photos}</div>
    <h1>Агрономическое заключение</h1>
    <div class="reporttext"><div class="crop">Культура по данным клиента: {e(CROPS[normalized["crop"]])}</div>
    <p>Определение по изображениям: {e("недостаточно данных" if obs["crop"] == "UNKNOWN" else obs["crop"])}.</p>
    <h2>Видимые наблюдения</h2>{rows(observation_rows or ["Недостаточно различимых признаков."])}
    <h2>Возможные причины</h2>{rows(hypotheses or ["Обоснованная диагностическая гипотеза пока отсутствует."])}
    <h2>Практические следующие шаги</h2>{rows([ACTION_TEXT[a["code"]] for a in reason["actions"]])}
    <h2>Неопределённость и недостающие сведения</h2><p>{e(reason["uncertainty"])}</p>{rows(missing)}
    </div><footer>Вывод ограничен представленными материалами. Перед выбором обработки необходимо подтвердить причину.<br>
    Источник: {e(hashlib.sha256(canonical(result).encode()).hexdigest()[:20])} · AGROSCAN 7.0</footer>"""
    css = f"""@font-face{{font-family:Plex;src:url('{(FONTS / "IBMPlexSans-Regular.woff").as_uri()}')}}
    @font-face{{font-family:Plex;src:url('{(FONTS / "IBMPlexSans-SemiBold.woff").as_uri()}');font-weight:600}}
    @page{{size:A4;margin:12mm}}*{{box-sizing:border-box}}body{{font:10pt Plex;color:#24382c;line-height:1.25;margin:0;overflow-wrap:anywhere}}
    .brand{{font-weight:600;border-bottom:2px solid #416a43;padding-bottom:5px;font-size:12pt}}.brand span{{float:right;font-size:7pt;font-weight:400}}
    .photos{{display:flex;gap:3mm;margin:4mm 0}}.photo{{width:43mm;text-align:center;font-size:8pt;color:#5c685e}}.photo img{{width:43mm;height:35mm;object-fit:contain;background:#edf1ea;display:block}}
    h1{{font-size:18pt;margin:3mm 0}}h2{{font-size:11pt;color:#365c3c;margin:3mm 0 1mm;font-weight:600}}.crop{{font-weight:600}}p{{margin:1mm 0}}ul{{margin:1mm 0;padding-left:5mm}}li{{margin:0 0 1mm}}footer{{border-top:1px solid #a3b2a5;margin-top:4mm;padding-top:2mm;font-size:8pt;color:#506052}}"""
    # Real four-photo responses can exceed the fixture-sized single column.
    # Preserve all text and references; use a compact two-column layout if needed.
    compact = """@page{margin:9mm}body{font-size:8pt;line-height:1.12}
    .reporttext{column-count:2;column-gap:6mm}.photo img{height:22mm}
    .photos{margin:2mm 0}h1{font-size:15pt;margin:2mm 0}
    h2{font-size:9.5pt;margin:2mm 0 1mm;break-after:avoid}
    li{margin-bottom:0.4mm}footer{margin-top:2mm;font-size:7pt}"""
    for extra in ("", compact):
        doc = HTML(
            string='<html lang="ru"><meta charset="utf-8"><style>'
            + css
            + extra
            + "</style>"
            + body
            + "</html>",
            url_fetcher=fetch,
        ).render()
        if len(doc.pages) == 1:
            break
    else:
        raise ReportError("report_overflow")
    pdf = doc.write_pdf(pdf_identifier=b"agroscan-v7-report", custom_metadata=False)
    reader = PdfReader(BytesIO(pdf))
    if (
        len(reader.pages) != 1
        or len(reader.pages[0].images) != len(normalized["images"])
        or "Агрономическое заключение" not in reader.pages[0].extract_text()
    ):
        raise ReportError("pdf_verification_failed")
    return pdf


def run_once(store, renderer=render, *, case_id=None):
    job = store.claim(stages=("RENDERING",), lease_seconds=120, case_id=case_id)
    if job is None:
        return False
    case = job["case_id"]
    try:
        normalized = store.checkpoint(case, "NORMALIZING")
        result = store.checkpoint(case, "VALIDATING")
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
    except Exception:
        store.block(job["lease"], "report_render_failed")
    return True
