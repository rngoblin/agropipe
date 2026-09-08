import hashlib
import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_canonical_report_template_has_one_runtime_path():
    manifest = json.loads(
        (REPO_ROOT / "template" / "canonical_template.json").read_text(encoding="utf-8")
    )
    runtime_path = REPO_ROOT / manifest["runtime_path"]

    assert runtime_path.is_file()
    assert hashlib.sha256(runtime_path.read_bytes()).hexdigest() == manifest["runtime_sha256"]
    assert not (REPO_ROOT / "experiments" / "reference-pdf" / "template.html.j2").exists()
    assert not (REPO_ROOT / "experiments" / "reference-pdf" / "render.py").exists()


def test_legacy_layout_sample_pdfs_are_not_active_templates():
    assert not (REPO_ROOT / "template" / "TEMPLATE_MAX.pdf").exists()
    assert not (REPO_ROOT / "template" / "TEMPLATE_MIN.pdf").exists()
