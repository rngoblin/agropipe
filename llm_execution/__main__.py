"""Safe positional CLI for the provider-neutral execution layer."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .contracts import ExecutionStatus, RetryPolicy, StageName, model_payload
from .executor import LLMExecutor
from .providers import MockLLMProvider, MockScenario
from .stages import REPOSITORY_ROOT, build_request


def _case_dir(reference: str) -> Path:
    direct = Path(reference)
    if direct.is_dir():
        return direct.resolve()
    return (REPOSITORY_ROOT / "cases" / reference).resolve()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m llm_execution",
        description="Execute extraction or reasoning through an application-owned provider boundary.",
    )
    parser.add_argument("stage", choices=[item.value for item in StageName])
    parser.add_argument("case")
    parser.add_argument("provider", nargs="?", default="mock", choices=["mock"])
    parser.add_argument(
        "scenario",
        nargs="?",
        default=MockScenario.SUCCESS.value,
        choices=[item.value for item in MockScenario],
    )
    parser.add_argument("max_attempts", nargs="?", default=1, type=int)
    args = parser.parse_args(argv)

    try:
        request = build_request(args.stage, _case_dir(args.case))
        provider = MockLLMProvider(MockScenario(args.scenario))
        executor = LLMExecutor(provider, RetryPolicy(max_attempts=args.max_attempts))
        result = executor.execute(request, _case_dir(args.case))
    except Exception as exc:
        print(f"execution setup failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(model_payload(result), ensure_ascii=False, indent=2))
    return 0 if result.status == ExecutionStatus.SUCCESS else 1


if __name__ == "__main__":
    raise SystemExit(main())
