"""Completed v6 assemblies are the durable outbox; v7 acceptance is transactional.

No webhook, source SQLite writes or new worker. Source bytes stay in v6 and the
validated photo bytes are copied into the v7 case. Ownership is never undone by
rollback: a claimed case remains v7-owned even if acceptance must be recovered.
"""

import base64
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from state_atomicity import (
    atomic_write_json,
    ingress_user_lock,
    case_operation_lock,
    case_tree_lock,
)
from . import access
from .images import normalize_images
from .store import Conflict, canonical

MARKER = "V7_HANDOFF.json"


def read(path, limit):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise Conflict("handoff_invalid_source")
    with path.open("rb") as f:
        raw = f.read(limit + 1)
    if len(raw) > limit:
        raise Conflict("handoff_source_too_large")
    return raw


def setup(store):
    with store.db(write=True) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS completed_handoff_config(id INTEGER PRIMARY KEY CHECK(id=1),enabled INTEGER NOT NULL,root TEXT NOT NULL,ingress_db TEXT NOT NULL,excluded TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS completed_handoffs(source_id TEXT PRIMARY KEY,digest TEXT NOT NULL,case_id TEXT NOT NULL UNIQUE REFERENCES cases(id),document TEXT NOT NULL,created REAL NOT NULL)"
        )
        for verb in ("UPDATE", "DELETE"):
            db.execute(
                f"CREATE TRIGGER IF NOT EXISTS completed_handoffs_no_{verb.lower()} BEFORE {verb} ON completed_handoffs BEGIN SELECT RAISE(ABORT,'immutable handoff'); END"
            )


def prepare(store, root, ingress_db):
    setup(store)
    root = Path(root)
    source = Path(ingress_db)
    if (
        not root.is_absolute()
        or root.is_symlink()
        or not root.is_dir()
        or not source.is_absolute()
        or source.is_symlink()
        or not source.is_file()
    ):
        raise Conflict("handoff_source_path")
    with store.db(write=True) as db:
        db.execute(
            "INSERT OR IGNORE INTO completed_handoff_config VALUES(1,0,?,?,?)",
            (str(root.resolve()), str(source.resolve()), "[]"),
        )
        row = db.execute(
            "SELECT root,ingress_db FROM completed_handoff_config"
        ).fetchone()
        if tuple(row) != (str(root.resolve()), str(source.resolve())):
            raise Conflict("handoff_source_changed")


def activate(store, *, guard_verified):
    """Called only by the separately approved cutover command; never by startup."""
    from .budget import policy_for, _public_gate

    if not guard_verified:
        raise Conflict("legacy_ownership_guard_missing")
    with store.db() as db:
        cfg = db.execute("SELECT * FROM completed_handoff_config").fetchone()
    if not cfg:
        raise Conflict("handoff_not_prepared")
    with case_tree_lock(Path(cfg["root"])):
        with store.db(write=True) as db:
            policy = policy_for(db)
            if policy.scope != "public_beta":
                raise Conflict("public_authority_required")
            _public_gate(store, db, policy)
            if policy.expires <= store.now():
                raise Conflict("financial_authority_expired")
            current = db.execute(
                "SELECT enabled FROM completed_handoff_config WHERE id=1"
            ).fetchone()
            if current[0]:
                return
            # Snapshot every existing completed/partially committed case. Drafts
            # stay untouched; a draft completed after this boundary is eligible.
            excluded = [
                p.name
                for p in Path(cfg["root"]).iterdir()
                if p.is_dir()
                and not p.name.startswith(("_", "."))
                and not (p / MARKER).exists()
            ]
            db.execute(
                "UPDATE completed_handoff_config SET enabled=1,excluded=? WHERE id=1",
                (canonical(excluded),),
            )


def stop(store):
    with store.db(write=True) as db:
        db.execute("UPDATE completed_handoff_config SET enabled=0 WHERE id=1")
        db.execute("UPDATE controls SET inference_hold=1,delivery_hold=1 WHERE id=1")


def envelope(case, ingress_db):
    assembly = json.loads(read(case / "assembly.json", 100000))
    if (
        assembly.get("status") != "committed"
        or assembly.get("case_id") != case.name
        or not re.fullmatch(r"assembly_[0-9a-f]{64}", assembly.get("assembly_id", ""))
    ):
        raise Conflict("handoff_uncommitted")
    index = (
        case.parent.parent
        / ".state"
        / "case-assembly"
        / (assembly["assembly_id"] + ".json")
    )
    indexed = json.loads(read(index, 100000))
    if any(
        indexed.get(k) != assembly.get(k)
        for k in (
            "schema",
            "assembly_id",
            "case_id",
            "status",
            "user_id",
            "photos",
            "voice",
            "media_slots",
        )
    ):
        raise Conflict("handoff_assembly_index_mismatch")
    user = access.identity(str(assembly["user_id"]))
    if assembly.get("voice", 0) or assembly.get("media_slots"):
        raise Conflict("handoff_unsupported_media_requires_review")
    provenance = json.loads(read(case / "media_provenance.json", 150000))
    items = [r for r in provenance["items"] if r.get("kind") == "photo"]
    if not 1 <= len(items) <= 4 or len(items) != assembly["photos"]:
        raise Conflict("handoff_photo_count")
    text = read(case / "intake.md", 16000).decode("utf-8")
    text = "\n".join(
        line
        for line in text.splitlines()
        if not line.strip().startswith("max_user_id:")
    )
    if len(text) > 8000:
        raise Conflict("handoff_text_limit")
    photos = []
    refs = []
    with sqlite3.connect(Path(ingress_db).as_uri() + "?mode=ro", uri=True) as source:
        for n, item in enumerate(sorted(items, key=lambda x: x["position"]), 1):
            rel = Path(item["working_path"])
            if (
                rel.is_absolute()
                or ".." in rel.parts
                or any(
                    (case / Path(*rel.parts[:i])).is_symlink()
                    for i in range(1, len(rel.parts) + 1)
                )
            ):
                raise Conflict("handoff_media_path")
            raw = read(case / rel, 2000000)
            digest = hashlib.sha256(raw).hexdigest()
            if item["working_sha256"] != "sha256:" + digest:
                raise Conflict("handoff_photo_hash")
            original = item["original_sha256"].removeprefix("sha256:")
            if not re.fullmatch("[0-9a-f]{64}", original):
                raise Conflict("handoff_original_hash")
            rows = source.execute(
                "SELECT DISTINCT e.source_event_id FROM ingress_attachment_items a JOIN ingress_events e ON e.event_key=a.event_key WHERE a.content_sha256=? AND e.serialization_key=? AND e.event_type=?",
                (original, user, "message_created"),
            ).fetchall()
            mids = sorted(r[0] for r in rows if isinstance(r[0], str) and r[0])
            if not mids:
                raise Conflict("handoff_source_messages_missing")
            media = (
                "image/jpeg"
                if raw.startswith(b"\xff\xd8\xff")
                else "image/png"
                if raw.startswith(b"\x89PNG")
                else "image/webp"
            )
            photos.append(
                {
                    "id": f"photo-{n}",
                    "media_type": media,
                    "base64": base64.b64encode(raw).decode(),
                }
            )
            refs.append(
                {
                    "photo_id": f"photo-{n}",
                    "path": str(rel),
                    "working_sha256": digest,
                    "original_sha256": original,
                    "matching_source_message_ids": mids,
                }
            )
    normalize_images(photos)
    return {
        "schema": "agro.v7.completed-handoff/v1",
        "source_id": assembly["assembly_id"],
        "original_case_id": case.name,
        "max_user_id": user,
        "assembly_sha256": hashlib.sha256(canonical(assembly).encode()).hexdigest(),
        "source_photos": refs,
        "payload": {"crop": "UNKNOWN", "text": text, "photos": photos, "context": {}},
    }


def accept(store, doc):
    """The only handoff acknowledgement is this committed transaction."""
    raw = canonical(doc)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    with store.db(write=True) as db:
        old = db.execute(
            "SELECT digest,case_id FROM completed_handoffs WHERE source_id=?",
            (doc["source_id"],),
        ).fetchone()
        if old:
            if old["digest"] != digest:
                raise Conflict("handoff_content_changed")
            return old["case_id"]
        grant = access.grant_for(store, db, doc["max_user_id"])
        payload = canonical(doc["payload"])
        key = hashlib.sha256(("completed-v66:" + doc["source_id"]).encode()).hexdigest()
        case = store._accept(
            db, key, hashlib.sha256(payload.encode()).hexdigest(), payload
        )
        db.execute(
            "INSERT INTO admissions VALUES(?,?,?)", (case, grant, doc["max_user_id"])
        )
        db.execute(
            "INSERT INTO completed_handoffs VALUES(?,?,?,?,?)",
            (doc["source_id"], digest, case, raw, store.now()),
        )
        store._audit(db, case, "COMPLETED_CASE_ACCEPTED", doc["original_case_id"])
        return case


class Bridge:
    def __init__(self, store, *, guard_verified=lambda: False, acceptor=None):
        self.store = store
        self.guard_verified = guard_verified
        self.acceptor = acceptor or (lambda doc: accept(store, doc))
        self.rejected = 0
        setup(store)

    def enabled(self):
        with self.store.db() as db:
            row = db.execute("SELECT enabled FROM completed_handoff_config").fetchone()
        return bool(row and row[0])

    def run_once(self):
        self.rejected = 0
        with self.store.db() as db:
            cfg = db.execute("SELECT * FROM completed_handoff_config").fetchone()
        if not cfg or not cfg["enabled"]:
            return False
        if not self.guard_verified():
            raise Conflict("legacy_ownership_guard_missing")
        excluded = set(json.loads(cfg["excluded"]))
        root = Path(cfg["root"])
        for case in sorted(root.iterdir()):
            if (
                case.name in excluded
                or case.name.startswith(("_", "."))
                or not case.is_dir()
                or case.is_symlink()
            ):
                continue
            manifest = case / "assembly.json"
            if not manifest.is_file():
                continue
            try:
                a = json.loads(read(manifest, 100000))
                if not isinstance(a, dict):
                    raise ValueError("handoff_manifest")
                if a.get("status") != "committed":
                    continue
                user = access.identity(str(a["user_id"]))
            except (OSError, ValueError, KeyError, RecursionError):
                self.rejected += 1
                continue
            with ingress_user_lock(root, user), case_operation_lock(case):
                with self.store.db() as db:
                    try:
                        access.require_active(db, user)
                    except Conflict:
                        self.rejected += 1
                        continue
                try:
                    doc, digest = self._claim_snapshot(case, a, user, cfg["ingress_db"])
                except (OSError, ValueError, LookupError, TypeError, AttributeError, RecursionError):
                    self.rejected += 1
                    continue
                with self.store.db() as db:
                    old = db.execute(
                        "SELECT digest FROM completed_handoffs WHERE source_id=?",
                        (doc["source_id"],),
                    ).fetchone()
                if old:
                    if old["digest"] != digest:
                        self.rejected += 1
                    continue
                try:
                    self.acceptor(doc)
                except Conflict as exc:
                    if str(exc) not in ("client_blocked", "access_denied_or_exhausted"):
                        raise
                    self.rejected += 1
                    continue
                return True
        return False

    def _claim_snapshot(self, case, assembly, user, ingress_db):
        if (case / MARKER).exists():
            doc = json.loads(read(case / "V7_HANDOFF_ENVELOPE.json", 12_000_000))
            if (
                doc["source_id"] != assembly["assembly_id"]
                or doc["original_case_id"] != case.name
                or doc["max_user_id"] != user
            ):
                raise Conflict("handoff_snapshot_identity")
        else:
            doc = envelope(case, ingress_db)
            # Freeze source IDs before claiming ownership. On an outage, retries
            # reuse the same snapshot and leave the legacy ownership fence intact.
            atomic_write_json(case / "V7_HANDOFF_ENVELOPE.json", doc)
        digest = hashlib.sha256(canonical(doc).encode()).hexdigest()
        marker = {
            "schema": "agro.v7.handoff-owner/v1",
            "owner": "v7",
            "source_id": doc["source_id"],
            "digest": digest,
        }
        if (case / MARKER).exists():
            if json.loads(read(case / MARKER, 2000)) != marker:
                raise Conflict("handoff_ownership_conflict")
        else:
            atomic_write_json(case / MARKER, marker, expected_sha256=None)
        return doc, digest


def guard_ready(manifest):
    """Verify staged guard hashes AND that the running legacy bot loaded them.

    The deployment manifest contains only paths, digests and a unit name. No
    environment values are emitted. Legacy financial HOLD remains mandatory.
    """
    import subprocess

    try:
        doc = json.loads(read(Path(manifest), 10000))
        release = Path(doc["release"]).resolve(strict=True)
        for rel, digest in doc["files"].items():
            if hashlib.sha256(read(release / rel, 2000000)).hexdigest() != digest:
                return False
        pid = subprocess.check_output(
            ["systemctl", "show", "agropipe-bot.service", "-p", "MainPID", "--value"],
            text=True,
        ).strip()
        if not pid.isdigit() or int(pid) < 1:
            return False
        if Path("/proc/" + pid + "/cwd").resolve() != release:
            return False
        env = Path("/proc/" + pid + "/environ").read_bytes().split(b"\0")
        required = {
            b"AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD=1",
            b"AGROSCAN_ACCESS_MODE=open_beta",
            b"AGROPIPE_CASES_DIR=/home/nikita/agropipe/cases",
            b"AGROPIPE_STATE_DIR=/home/nikita/agropipe/.state",
            b"AGROPIPE_INGRESS_DB=/home/nikita/agropipe/.state/webhook_ingress.sqlite3",
        }
        return required.issubset(set(env))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        Conflict,
    ):
        return False
