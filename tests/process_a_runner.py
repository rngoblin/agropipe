"""Separate Server A process used by the real network integration gate."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT))

from llm_execution import build_request
from server_boundary.network_client import HTTPSRemoteTransport
from server_boundary.server_a import ServerAClient


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"required environment value is missing: {name}")
    return value


def main() -> int:
    case_dir = Path(_required("AGROPIPE_A_CASE"))
    stage = _required("AGROPIPE_A_STAGE")
    client = ServerAClient(
        signing_key_id=_required("AGROPIPE_A_SIGNING_KEY_ID"),
        signing_secret=bytes.fromhex(_required("AGROPIPE_A_SIGNING_SECRET_HEX")),
        b_verification_keys={
            _required("AGROPIPE_B_VERIFY_KEY_ID"): bytes.fromhex(
                _required("AGROPIPE_B_VERIFY_SECRET_HEX")
            )
        },
    )
    transport = HTTPSRemoteTransport(
        host=_required("AGROPIPE_B_HOST"),
        port=int(_required("AGROPIPE_B_PORT")),
        ca_certificate=_required("AGROPIPE_A_TLS_CA"),
        client_certificate=_required("AGROPIPE_A_TLS_CERT"),
        client_private_key=_required("AGROPIPE_A_TLS_KEY"),
    )
    request = build_request(stage, case_dir)
    clearance_id = None
    if request.ordered_media:
        clearance_id = client.approve_privacy_clearance(
            request,
            case_dir,
            actor="hermetic-process-test-operator",
        ).clearance_id
    job = client.create_job(
        request,
        case_dir,
        privacy_clearance_id=clearance_id,
    )
    target = client.run_remote(job, case_dir, transport)
    print(json.dumps({
        "job_id": job.job_id,
        "published": target is not None and target.is_file(),
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
