#!/usr/bin/env python3
"""Read-only scanner for authoritative case state."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from case_state import scan_cases


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan cases without changing files")
    parser.add_argument("cases_root", nargs="?", default="cases")
    parser.add_argument("mode", nargs="?", choices=("full", "summary"), default="full")
    args = parser.parse_args()
    report = scan_cases(Path(args.cases_root))
    if args.mode == "summary":
        report = {key: value for key, value in report.items() if key != "issues"}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
