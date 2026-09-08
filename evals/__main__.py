"""Command line interface for hermetic evaluation and run comparison."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .compare import compare_runs
from .contracts import EvalRun
from .evaluator import evaluate_suite


def _load_run(path: str) -> EvalRun:
    candidate = Path(path)
    if candidate.is_dir():
        candidate = candidate / "run.json"
    return EvalRun.model_validate_json(candidate.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Hermetic provider evaluation harness")
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run", help="replay and evaluate a fixture suite")
    run_parser.add_argument("suite", help="fixtures/eval directory or suite.json")
    run_parser.add_argument("--output-root", type=Path)
    run_parser.add_argument("--run-id")
    compare_parser = subparsers.add_parser("compare", help="compare two recorded runs")
    compare_parser.add_argument("run_a")
    compare_parser.add_argument("run_b")
    compare_parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    if args.command == "run":
        run, run_dir = evaluate_suite(
            args.suite,
            output_root=args.output_root,
            run_id=args.run_id,
        )
        print(json.dumps({
            "run_id": run.run_id,
            "output": str(run_dir),
            "hard_pass": all(result.hard_pass for result in run.results),
            "cases": len(run.results),
        }, ensure_ascii=False))
        return 0 if all(result.hard_pass for result in run.results) else 1

    comparison = compare_runs(_load_run(args.run_a), _load_run(args.run_b))
    text = json.dumps(comparison, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
