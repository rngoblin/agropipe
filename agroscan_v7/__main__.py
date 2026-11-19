"""Synthetic inference demo; only in-memory mocked HTTP, always live HOLD."""

import argparse
import json
from pathlib import Path
import tempfile
from .store import Store
from .budget import OfflinePolicy, authorize_offline, summary
from .fixtures import synthetic_case, transport
from .pipeline import Pipeline
from .provider import QwenConfig, QwenProvider


def run(directory):
    config = QwenConfig()
    store = Store.create(directory / "v7.sqlite")
    authorize_offline(
        store, OfflinePolicy(config.digest, expires=int(store.now()) + 3600)
    )
    case = store.accept(
        source="synthetic-fixture", message_id="demo-v2", payload=synthetic_case()
    )
    provider = QwenProvider(config, transport=transport())
    pipeline = Pipeline(store, provider)
    pipeline.run_once()
    pipeline.run_once()
    # Reopen the database between stages; nothing is held in worker memory.
    restarted = Store(store.path)
    pipeline = Pipeline(restarted, provider)
    pipeline.run_once()
    pipeline.run_once()
    restored = restarted.backup(directory / "restore.sqlite")
    result = restored.checkpoint(case, "VALIDATING")
    if result is None or pipeline.run_once():
        raise RuntimeError("offline_demo_failed")
    print(
        json.dumps(
            {
                "version": "7.0.0.dev2",
                "mode": "offline_synthetic",
                "case_id": case,
                "state": restored.inspect(case)["state"],
                "network_calls": 0,
                "accounting": summary(restored),
                "validated_result": result,
                "note": "Synthetic illustrations and answers, not expert labels. Rendering and delivery are not run.",
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Create a NEW private directory to retain demo databases",
    )
    args = parser.parse_args()
    if args.output_dir:
        # Exclusive directory creation: never overwrite an existing DB/environment.
        args.output_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
        run(args.output_dir.resolve())
    else:
        with tempfile.TemporaryDirectory(prefix="agroscan-v7-offline-") as directory:
            run(Path(directory).resolve())


if __name__ == "__main__":
    main()
