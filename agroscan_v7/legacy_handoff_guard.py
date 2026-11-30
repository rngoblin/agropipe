"""Stage only ownership guards on the exact active v6.6 release."""

import hashlib
from pathlib import Path
import shutil
from .store import Conflict

BASELINE = "12b81869e832fc7e04408f7f6f72b7cae39ab59c"
EXPECTED = {
    "autonomous.py": "a2b0fc957dc2b6f04d8a2f62259cbe19ca3665948acabe1994c21e80ea0a4562",
    "intake.py": "6fe3bf031b247aca14252483bad00d155ae870ac3fcfa859f341c9a0586d0a61",
    "owner_workflow.py": "ce83ff9b6ac57a266ed137947895e549e34a2eba646f7350edaaeadaffe925ad",
    "server_boundary/intake_manifest.py": "061e564e10d0fd10eb62186bd14e64fd1bf302626b847e9f96fe3e41925edf05",
}
PATCHES = {
    "autonomous.py": (
        "    for case in sorted(policy.cases_root.iterdir()) if policy.cases_root.is_dir() else ():\n",
        '    for case in sorted(policy.cases_root.iterdir()) if policy.cases_root.is_dir() else ():\n        if (case / "V7_HANDOFF.json").exists():continue\n',
    ),
    "server_boundary/intake_manifest.py": (
        "    case_dir = Path(case_dir).resolve()\n    assembly = _load",
        '    case_dir = Path(case_dir).resolve()\n    if (case_dir / "V7_HANDOFF.json").exists() or (case_dir / "V7_HANDOFF.json").is_symlink():\n        raise OutboundMediaRejected("case inference is owned by v7")\n    assembly = _load',
    ),
    "owner_workflow.py": (
        "    for case_dir in policy.cases_root.iterdir():\n",
        '    for case_dir in policy.cases_root.iterdir():\n        if (case_dir / "V7_HANDOFF.json").exists():\n            continue  # Durable v7 ownership survives service rollback.\n',
    ),
    "intake.py": (
        '    case_dir = CASES_DIR / data["case_id"]\n    return case_dir if case_dir.is_dir() else None',
        '    case_dir = CASES_DIR / data["case_id"]\n    if (case_dir / "V7_HANDOFF.json").exists():\n        return None  # New material must not mutate the transferred snapshot.\n    return case_dir if case_dir.is_dir() else None',
    ),
}


def stage(source, destination, *, v7_release, v7_path):
    source = Path(source)
    destination = Path(destination)
    if source.name != BASELINE or source.is_symlink() or destination.exists():
        raise Conflict("legacy_stage_baseline")
    for rel, digest in EXPECTED.items():
        if hashlib.sha256((source / rel).read_bytes()).hexdigest() != digest:
            raise Conflict("legacy_source_changed")
    shutil.copytree(source, destination, symlinks=True)
    destination.chmod(0o700)
    files = {}
    for rel, (before, after) in PATCHES.items():
        p = destination / rel
        text = p.read_text()
        if text.count(before) != 1:
            raise Conflict("legacy_guard_patch_ambiguous")
        text = text.replace(before, after, 1)
        compile(text, str(p), "exec")
        p.write_text(text)
        files[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return {
        "release": str(destination),
        "baseline": BASELINE,
        "files": files,
        "v7_release": v7_release,
        "v7_path": str(v7_path),
    }
