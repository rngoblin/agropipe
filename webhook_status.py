#!/usr/bin/env python3
"""Print ingress queue counts without payloads or event identifiers."""

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from webhook_ingress import IngressStorageError, IngressStore


HERE = Path(__file__).parent
load_dotenv(HERE / ".env")


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
        os.environ.get("AGROPIPE_INGRESS_DB", HERE / ".state" / "webhook_ingress.sqlite3")
    )
    if not path.is_file():
        print(json.dumps({"ok": False, "error": "database_not_found"}))
        return 2
    try:
        status = IngressStore(path).status()
    except IngressStorageError as exc:
        print(json.dumps({"ok": False, "error": exc.category}))
        return 1
    print(json.dumps({"ok": True, **status}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
