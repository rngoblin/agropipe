"""Synthetic inference demo; only in-memory mocked HTTP, always live HOLD."""

import argparse
import json
from pathlib import Path
import tempfile


def run(directory):
    from .demo import run as full_demo

    print(json.dumps(full_demo(directory), ensure_ascii=False, indent=2))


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
