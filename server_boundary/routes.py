"""Provider-blind, durable route selection. No credentials or SDK imports."""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator
from llm_execution.contracts import GenerationRequirements, StageName
from .contracts import FrozenModel, HashValue
from .security import canonical_json_bytes, sha256_bytes

from .route_contracts import Compatibility, StageRoute, RouteBinding, ExecutionRoute


def verify_readiness(route, value, release):
    if route.release != release or not route.enabled or value != route.readiness():
        raise ValueError('route preflight rejected')


class RouteStore:
    """One transaction orders switches and bindings; bound rows never update.

    This is an A control-plane database, independent of the B jobs schema.
    Capacity exhaustion fails closed; no historical binding is garbage-collected.
    """
    MAX_BINDINGS = 1000000
    MAX_AUDIT = 100000

    def __init__(self, path, *, fault_hook=None):
        self.path = Path(path).absolute()
        self.fault_hook = fault_hook
        if self.path.is_symlink():
            raise ValueError('route store symlink rejected')
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with self.connect() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0,1):
                raise ValueError('route store schema incompatible')
            if version == 1:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {'routes','active','bindings','audit'} <= tables:
                    raise ValueError('route store incomplete')
                return
            db.executescript('''
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS routes(id TEXT PRIMARY KEY, body BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS active(id INTEGER PRIMARY KEY CHECK(id=1), route TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS bindings(job TEXT PRIMARY KEY, body BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS audit(seq INTEGER PRIMARY KEY, body BLOB NOT NULL);
                PRAGMA user_version=1;
                COMMIT;
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db
        finally:
            db.close()

    def checkpoint(self, name):
        if self.fault_hook:
            self.fault_hook(name)

    def install(self, route):
        route = ExecutionRoute.model_validate(route.model_dump())
        body = canonical_json_bytes(route.model_dump(mode='json'))
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT body FROM routes WHERE id=?',(route.route_id,)).fetchone()
            if old:
                if bytes(old[0]) != body:
                    raise ValueError('immutable route definition conflict')
                return
            if db.execute('SELECT count(*) FROM routes').fetchone()[0] >= 64:
                raise ValueError('route catalog full')
            db.execute('INSERT INTO routes VALUES (?,?)',(route.route_id,body))

    def _route(self, db, route_id=None):
        if route_id is None:
            row = db.execute('SELECT route FROM active WHERE id=1').fetchone()
            if not row:
                raise ValueError('default route not configured')
            route_id = row[0]
        row = db.execute('SELECT body FROM routes WHERE id=?',(route_id,)).fetchone()
        if not row:
            raise ValueError('route not configured')
        return ExecutionRoute.model_validate_json(bytes(row[0]))

    def route(self, route_id=None):
        with self.connect() as db:
            return self._route(db, route_id)

    def switch(self, route_id, *, readiness, release, reason='operator-switch', post_verify=None, deployment=None):
        if reason not in {'operator-switch','operator-rollback'}:
            raise ValueError('unsupported route action')
        target = self.route(route_id)
        verify_readiness(target, readiness(target), release)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._route(db,route_id) != target:
                raise ValueError('route preflight changed')
            row = db.execute('SELECT route FROM active WHERE id=1').fetchone()
            old = self._route(db,row[0]) if row else None
            if old == target:
                if post_verify is not None:
                    post_verify()
                return self._status(db)
            if db.execute('SELECT count(*) FROM audit').fetchone()[0] >= self.MAX_AUDIT:
                raise ValueError('route audit full')
            event = dict(schema='agro.route-switch/v1.0', event_id='switch_'+uuid.uuid4().hex,
                occurred_at=datetime.now(timezone.utc).isoformat(),
                old_route_id=old.route_id if old else None, old_route_sha256=old.sha256 if old else None,
                new_route_id=target.route_id,new_route_sha256=target.sha256,
                release=release, compatibility=target.compatibility.model_dump(),
                outcome='activated',action=reason)
            if deployment is not None:
                event['deployment'] = deployment
            db.execute('INSERT OR REPLACE INTO active VALUES (1,?)',(route_id,))
            self.checkpoint('after_update')
            db.execute('INSERT INTO audit(body) VALUES (?)',(canonical_json_bytes(event),))
            self.checkpoint('after_audit')
            if self._route(db) != target:
                raise ValueError('route activation verification failed')
            result = self._status(db)
            if post_verify is not None:
                post_verify()  # Failure rolls back active pointer and audit in this transaction.
        return result

    def bind(self, job_id, stage, *, authorized_route=None, allowed_routes=None):
        import re
        if not re.fullmatch(r'job_[0-9a-f]{32}',job_id):
            raise ValueError('invalid opaque job identity')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT body FROM bindings WHERE job=?',(job_id,)).fetchone()
            if row:
                binding = RouteBinding.model_validate_json(bytes(row[0]))
                if binding.stage != StageName(stage) or (authorized_route and binding != authorized_route.binding(stage)):
                    raise ValueError('immutable job route conflict')
                if allowed_routes is not None and not any(binding == r.binding(stage) for r in allowed_routes):
                    raise ValueError('job route outside case authorization')
                return binding
            route = self._route(db, authorized_route.route_id if authorized_route else None)
            if allowed_routes is not None and route not in allowed_routes:
                raise ValueError('default route outside case authorization')
            if not route.enabled or (authorized_route and route != authorized_route):
                raise ValueError('route authorization mismatch')
            if db.execute('SELECT count(*) FROM bindings').fetchone()[0] >= self.MAX_BINDINGS:
                raise ValueError('route binding store full')
            binding = route.binding(stage)
            db.execute('INSERT INTO bindings VALUES (?,?)',(job_id,canonical_json_bytes(binding.model_dump(mode='json'))))
            self.checkpoint('after_bind')
            return binding

    def binding(self, job_id):
        with self.connect() as db:
            row = db.execute('SELECT body FROM bindings WHERE job=?',(job_id,)).fetchone()
            return RouteBinding.model_validate_json(bytes(row[0])) if row else None

    def _status(self, db):
        rows = db.execute('SELECT body FROM audit ORDER BY seq DESC LIMIT 1').fetchall()
        return dict(current=self._route(db).model_dump(mode='json'),
                    last_activation=json.loads(bytes(rows[0][0])) if rows else None)

    def status(self):
        with self.connect() as db:
            return self._status(db)

    def audit(self):
        with self.connect() as db:
            return [json.loads(bytes(row[0])) for row in db.execute('SELECT body FROM audit ORDER BY seq')]

    def list(self):
        with self.connect() as db:
            return [ExecutionRoute.model_validate_json(bytes(row[0])) for row in db.execute('SELECT body FROM routes ORDER BY id')]
