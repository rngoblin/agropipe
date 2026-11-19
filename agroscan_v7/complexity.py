"""Reproducible static inventory. Reads tracked source, never imports v6 runtime."""

import argparse
import ast
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess

BASELINE = "1464c6c41cf5f3d59a03164ae2320263962eba87"
ROOT = Path(__file__).resolve().parents[1]


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True)


def inventory(ref=None):
    files = (
        git("ls-tree", "-r", "--name-only", ref).splitlines()
        if ref
        else git("ls-files", "--cached", "--others", "--exclude-standard").splitlines()
    )
    groups = defaultdict(lambda: {"files": 0, "lines": 0, "nonblank_lines": 0})
    edges = set()
    for name in sorted(set(files)):
        if not name.endswith(".py") or (
            ref is None and not name.startswith("agroscan_v7/")
        ):
            continue
        raw = git("show", ref + ":" + name) if ref else (ROOT / name).read_text()
        group = name.split("/")[0] if "/" in name else "root_modules"
        if ref is None:
            group = Path(name).stem
        stat = groups[group]
        stat["files"] += 1
        stat["lines"] += len(raw.splitlines())
        stat["nonblank_lines"] += sum(bool(line.strip()) for line in raw.splitlines())
        if ref is None:
            tree = ast.parse(raw)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 1:
                    names = (
                        [node.module.split(".")[0]]
                        if node.module
                        else [a.name for a in node.names]
                    )
                    for target in names:
                        if (ROOT / "agroscan_v7" / (target + ".py")).exists():
                            edges.add((group, target))
    return {
        "groups": dict(sorted(groups.items())),
        "files": sum(g["files"] for g in groups.values()),
        "lines": sum(g["lines"] for g in groups.values()),
        "import_edges": sorted(edges),
    }


def measure():
    old = inventory(BASELINE)
    current = inventory()
    legacy_requirements = git("show", BASELINE + ":requirements.txt")
    pins = lambda text: sorted(set(re.findall(r"^([A-Za-z0-9_.-]+)==", text, re.M)))
    return {
        "schema": "agro.v7.complexity/v1",
        "legacy_ref": BASELINE,
        "method": "Physical Python lines including comments/docstrings; tracked v6 all subsystems vs v7 package; tests/tools classified separately in v6 groups. Not a quality score.",
        "v6": old,
        "v7": current,
        "legacy_root_pins": pins(legacy_requirements),
        "v7_direct_pins": pins((ROOT / "requirements-v7.txt").read_text()),
        "legacy_service_manifests": [
            p
            for p in git("ls-tree", "-r", "--name-only", BASELINE).splitlines()
            if p.endswith(".service")
        ],
        "v7_service_manifests": [],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(json.dumps(measure(), ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
