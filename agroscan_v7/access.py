"""Independent verifier-only client access; plaintext is returned once only."""

import hashlib
import os
import re
import secrets
from .store import Conflict
from .lifecycle import audit


WELCOME = (
    "AGROSCAN — открытая бета.\n\n"
    "Укажите культуру, фазу и распределение симптомов по полю. "
    "Приложите от двух до четырёх фотографий: целое растение и крупный план симптома.\n\n"
    "Система проанализирует материалы и подготовит предварительное агрономическое заключение.\n\n"
    "Для участия не нужны приглашение или код доступа."
)


def mode():
    value = os.environ.get("AGROSCAN_ACCESS_MODE", "invite_only")
    if value not in ("invite_only", "open_beta"):
        raise Conflict("invalid_access_mode")
    return value


def register_beta(store, db, client):
    client = require_active(db, client)
    ident = "open-beta:" + client
    # Zero quota/expiry are sentinels, not limits. Invite-only excludes these rows.
    changed = db.execute(
        "INSERT OR IGNORE INTO grants(id,verifier,identity,expires,quota,activated,revoked) VALUES(?,?,?,0,0,1,0)",
        (ident, "open-beta:" + secrets.token_hex(32), client),
    ).rowcount
    if changed:
        db.execute(
            "INSERT INTO admin_audit(actor,action,reference,occurred) VALUES(?,?,?,?)",
            ("client:" + client, "OPEN_BETA_REGISTERED", ident, store.now()),
        )
    return ident


def identity(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise Conflict("invalid_client_identity")
    return value


def require_active(db, client):
    """A revoked grant blocks its MAX identity, across modes and invitations."""
    client = identity(client)
    if db.execute(
        "SELECT 1 FROM grants WHERE identity=? AND revoked=1 LIMIT 1", (client,)
    ).fetchone():
        raise Conflict("client_blocked")
    return client


def verifier(token):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise Conflict("access_denied")
    return hashlib.sha256(token.encode()).hexdigest()


def issue(store, actor, client, *, quota, expires):
    actor.require("admin")
    identity(client)
    if (
        type(quota) is not int
        or not 1 <= quota <= 10000
        or type(expires) not in (int, float)
        or not store.now() < expires < store.now() + 366 * 86400
    ):
        raise Conflict("invalid_access_policy")
    token = secrets.token_urlsafe(32)
    ident = secrets.token_hex(16)
    with store.db(write=True) as db:
        require_active(db, client)
        db.execute(
            "INSERT INTO grants(id,verifier,identity,expires,quota) VALUES(?,?,?,?,?)",
            (ident, verifier(token), client, expires, quota),
        )
        audit(store, db, actor, "ACCESS_ISSUED", ident)
    return {"id": ident, "token": token}


def activate(store, token, client):
    if mode() == "open_beta":
        with store.db(write=True) as db:
            return register_beta(store, db, client)
    digest = verifier(token)
    identity(client)
    with store.db(write=True) as db:
        require_active(db, client)
        row = db.execute("SELECT * FROM grants WHERE verifier=?", (digest,)).fetchone()
        if (
            not row
            or row["identity"] != client
            or row["revoked"]
            or row["expires"] <= store.now()
        ):
            raise Conflict("access_denied")
        if not row["activated"]:
            db.execute("UPDATE grants SET activated=1 WHERE id=?", (row["id"],))
            # Client activation is an auditable non-administrative event.
            db.execute(
                "INSERT INTO admin_audit(actor,action,reference,occurred) VALUES(?,?,?,?)",
                ("client:" + client, "ACCESS_ACTIVATED", row["id"], store.now()),
            )
        return row["id"]


def validate(store, token, client):
    if mode() == "open_beta":
        with store.db(write=True) as db:
            return register_beta(store, db, client)
    with store.db() as db:
        require_active(db, client)
        row = db.execute(
            "SELECT * FROM grants WHERE verifier=?", (verifier(token),)
        ).fetchone()
        if (
            not row
            or row["identity"] != identity(client)
            or not row["activated"]
            or row["revoked"]
            or row["expires"] <= store.now()
        ):
            raise Conflict("access_denied")
        return row["id"]


def grant_for(store, db, client):
    if mode() == "open_beta":
        return register_beta(store, db, client)
    rows = db.execute(
        "SELECT * FROM grants WHERE identity=? AND activated=1 AND revoked=0 AND expires>? ORDER BY expires,id",
        (require_active(db, client), store.now()),
    ).fetchall()
    for row in rows:
        used = db.execute(
            "SELECT count(*) FROM admissions WHERE grant_id=?", (row["id"],)
        ).fetchone()[0]
        if used < row["quota"]:
            return row["id"]
    raise Conflict("access_denied_or_exhausted")


def revoke(store, actor, grant):
    actor.require("admin")
    with store.db(write=True) as db:
        if db.execute("UPDATE grants SET revoked=1 WHERE id=?", (grant,)).rowcount != 1:
            raise Conflict("grant_missing")
        audit(store, db, actor, "ACCESS_REVOKED", grant)


def listing(store):
    with store.db() as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT id,identity,expires,quota,activated,revoked FROM grants ORDER BY rowid"
            )
        ]
