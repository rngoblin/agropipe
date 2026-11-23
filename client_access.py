"""V6.4 client entitlements in the existing ingress SQLite database.

Explicit additive migration only. No provider, MAX, key or financial operations.
A case consumes one unit after durable SENT; unknown work retains its reservation.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
import uuid


class AccessDenied(ValueError):
    pass


def open_beta():
    mode = os.environ.get('AGROSCAN_ACCESS_MODE', 'invite_only')
    if mode not in {'invite_only', 'open_beta'}:
        raise AccessDenied('invalid_access_configuration')
    return mode == 'open_beta'


def enabled():
    if open_beta(): return True
    return os.environ.get('AGROPIPE_CLIENT_ACCESS_ENABLED') == '1'


def premium_enabled():
    return os.environ.get('AGROPIPE_V66_PREMIUM') == '1'


def access_mode(row):
    return row['mode'] if 'mode' in row.keys() else 'quota'


def user_id(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise AccessDenied('invalid_identity')
    value = str(value)
    if not re.fullmatch(r'[1-9][0-9]{0,19}', value):
        raise AccessDenied('invalid_identity')
    return value


def store():
    if not enabled():
        raise AccessDenied('client_access_disabled')
    import dashboard.config as config
    return AccessStore(Path(os.environ.get('AGROPIPE_INGRESS_DB', config.INGRESS_DB_PATH)))


def case_identity(case):
    case = Path(case)
    import dashboard.config as config
    root = Path(os.environ.get('AGROPIPE_CASES_DIR', config.CASES_DIR))
    if case.is_symlink() or not case.is_dir() or case.parent.resolve() != root.resolve():
        raise AccessDenied('invalid_case_path')
    a, i = case/'assembly.json', case/'intake.md'
    if a.is_symlink() or i.is_symlink():
        raise AccessDenied('invalid_case_binding')
    raw = a.read_bytes(); v = json.loads(raw)
    uid = user_id(v.get('user_id'))
    identities = [s.partition(':')[2].strip() for s in i.read_text().splitlines()
                  if s.partition(':')[0].strip() == 'max_user_id']
    if (v.get('schema') != 'agro.case-assembly/v1.0' or v.get('status') != 'committed'
            or v.get('case_id') != case.name or identities != [uid]):
        raise AccessDenied('invalid_case_binding')
    return uid, hashlib.sha256(raw).hexdigest()


def admitted(case):
    if not enabled(): return False
    uid, digest = case_identity(case)
    return store().check_case(Path(case).name, uid, digest)


def is_client_case(case):
    """Cancellation/feature disable cannot turn an admitted client into a pilot."""
    marker = Path(case)/'owner_test_openai_authorization.json'
    if marker.is_file() and json.loads(marker.read_bytes()).get('classification') == 'client':
        return True
    import dashboard.config as config
    path = Path(os.environ.get('AGROPIPE_INGRESS_DB', config.INGRESS_DB_PATH))
    if not enabled() and not path.is_file(): return False
    access = AccessStore(path)
    with access.db(require_schema=enabled()) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='access_admissions'").fetchone():
            return False
        row = db.execute('SELECT 1 FROM access_admissions WHERE case_id=?',(Path(case).name,)).fetchone()
        return row is not None


def can_resume_intake(uid):
    """A committed reservation may finish intake after a crash at full quota."""
    import intake
    uid = user_id(uid)
    path = intake._assembly_user_path(uid)
    if not path.is_file() or path.is_symlink(): return False
    payload = json.loads(path.read_bytes())
    case = intake.CASES_DIR / payload['case_id']
    bound_uid, digest = case_identity(case)
    return bound_uid == uid and store().check_case(case.name, uid, digest)


def reserve_case(case):
    uid, digest = case_identity(case)
    return store().reserve(Path(case).name, uid, digest)


def begin_execution(case):
    uid, digest = case_identity(case)
    return store().begin_execution(Path(case).name, uid, digest)


def settle_case(case):
    if not enabled() or not is_client_case(case): return
    import case_state
    # Validate the existing delivery receipt, never infer delivery from a filename.
    sent = case_state.load_workflow_marker(Path(case)/'SENT', 'sent')
    uid, digest = case_identity(case)
    if sent.get('recipient_reference') != 'max_user_id:'+uid:
        raise AccessDenied('delivery_recipient_mismatch')
    store().consume(Path(case).name, uid, digest)


SCHEMA = [
    "CREATE TABLE access_schema(version INTEGER PRIMARY KEY CHECK(version=1))",
    "INSERT INTO access_schema VALUES(1)",
    '''CREATE TABLE access_invites(id TEXT PRIMARY KEY, action_id TEXT NOT NULL UNIQUE,
       code_hash TEXT NOT NULL UNIQUE, target_id TEXT NOT NULL, quota INTEGER NOT NULL CHECK(quota>0),
       activate_before INTEGER NOT NULL, expires INTEGER NOT NULL, issued_by TEXT NOT NULL,
       issued_at INTEGER NOT NULL, redeemed_at INTEGER, revoked_at INTEGER)''',
    '''CREATE TABLE access_entitlements(id TEXT PRIMARY KEY, invite_id TEXT NOT NULL UNIQUE REFERENCES access_invites(id),
       user_id TEXT NOT NULL, quota INTEGER NOT NULL CHECK(quota>0), expires INTEGER NOT NULL, revoked_at INTEGER)''',
    '''CREATE TABLE access_admissions(case_id TEXT PRIMARY KEY, entitlement_id TEXT NOT NULL REFERENCES access_entitlements(id),
       user_id TEXT NOT NULL, assembly_hash TEXT NOT NULL, state TEXT NOT NULL
       CHECK(state IN ('RESERVED','EXECUTING','CONSUMED','RELEASED')), created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)''',
    '''CREATE TABLE access_activations(event_key TEXT PRIMARY KEY, user_id TEXT NOT NULL,
       code_hash TEXT NOT NULL, result TEXT NOT NULL, created_at INTEGER NOT NULL)''',
    '''CREATE TABLE access_audit(seq INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL,
       event TEXT NOT NULL, reference TEXT NOT NULL, created_at INTEGER NOT NULL)''',
    "CREATE INDEX access_activation_rate ON access_activations(created_at,user_id)",
    "CREATE INDEX access_user ON access_entitlements(user_id)",
    "CREATE INDEX access_quota ON access_admissions(entitlement_id,state)",
    "CREATE TRIGGER access_audit_no_update BEFORE UPDATE ON access_audit BEGIN SELECT RAISE(ABORT,'immutable audit'); END",
    "CREATE TRIGGER access_audit_no_delete BEFORE DELETE ON access_audit BEGIN SELECT RAISE(ABORT,'immutable audit'); END",
]


class AccessStore:
    def __init__(self, path, *, now=time.time):
        self.path = Path(path)
        self.now = now

    @contextmanager
    def db(self, *, write=False, require_schema=True):
        if not self.path.is_absolute() or self.path.is_symlink() or not self.path.is_file():
            raise AccessDenied('access_database_unavailable')
        db = sqlite3.connect(self.path.as_uri()+'?mode=rw', uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys=ON'); db.execute('PRAGMA synchronous=FULL')
            if write: db.execute('BEGIN IMMEDIATE')
            if require_schema:
                try:
                    if [r[0] for r in db.execute('SELECT version FROM access_schema')] not in ([1],[2]):
                        raise AccessDenied('explicit_access_migration_required')
                except sqlite3.Error:
                    raise AccessDenied('explicit_access_migration_required') from None
            yield db
            if write: db.commit()
        finally:
            db.close()

    def migrate(self):
        with self.db(write=True, require_schema=False) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ingress_events'").fetchone():
                raise AccessDenied('existing_ingress_database_required')
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='access_schema'").fetchone():
                if [r[0] for r in db.execute('SELECT version FROM access_schema')] not in ([1],[2]):
                    raise AccessDenied('unsupported_access_schema')
                return
            for sql in SCHEMA: db.execute(sql)

    def migrate_premium(self):
        """Explicit transactional additive extension; preserve all existing rows."""
        self.migrate()
        with self.db(write=True) as db:
            if db.execute('SELECT version FROM access_schema').fetchone()[0]==2:return
            for table in ('access_invites','access_entitlements'):
                db.execute(f"ALTER TABLE {table} ADD COLUMN mode TEXT NOT NULL DEFAULT 'quota' CHECK(mode IN ('quota','premium_unlimited'))")
            db.execute('DROP TABLE access_schema')
            db.execute('CREATE TABLE access_schema(version INTEGER PRIMARY KEY CHECK(version IN (1,2)))')
            db.execute('INSERT INTO access_schema VALUES(2)')

    def _premium_allowed(self,db,row):
        grant=db.execute('SELECT * FROM access_entitlements WHERE id=?',(row['entitlement_id'],)).fetchone()
        if open_beta(): return bool(grant)
        if grant and grant['id'].startswith('open_beta_access_'): return False
        return bool(grant and (access_mode(grant)!='premium_unlimited' or
            (premium_enabled() and grant['revoked_at'] is None and grant['expires']>int(self.now()))))

    def audit(self, db, actor, event, reference):
        db.execute('INSERT INTO access_audit(actor,event,reference,created_at) VALUES(?,?,?,?)',
                   (str(actor), event, reference, int(self.now())))

    def issue(self, *, actor, action_id, target_id, quota, activate_before, expires, mode="quota"):
        if mode not in {"quota","premium_unlimited"}:raise AccessDenied("invalid_access_mode")
        if mode=="premium_unlimited":
            if not premium_enabled():raise AccessDenied("premium_disabled")
            quota=1 # Legacy non-null column; mode is authoritative, never a quota for premium.
        uid = user_id(target_id); now = int(self.now())
        if (not actor or not re.fullmatch(r'[a-zA-Z0-9_-]{8,80}', action_id)
                or type(quota) is not int or not 1 <= quota <= 10000
                or type(expires) is not int or type(activate_before) is not int
                or not now < activate_before <= expires):
            raise AccessDenied('invalid_invitation')
        with self.db(write=True) as db:
            version=db.execute('SELECT version FROM access_schema').fetchone()[0]
            if mode=='premium_unlimited' and version!=2:raise AccessDenied('premium_migration_required')
            old = db.execute('SELECT * FROM access_invites WHERE action_id=?',(action_id,)).fetchone()
            if old:
                if (old['target_id'],old['quota'],old['activate_before'],old['expires'],old['issued_by'],access_mode(old)) != (uid,quota,activate_before,expires,actor,mode):
                    raise AccessDenied('invitation_action_conflict')
                return {'id':old['id'],'code':None}
            code = secrets.token_urlsafe(24); ident = 'invite_'+uuid.uuid4().hex
            db.execute('INSERT INTO access_invites(id,action_id,code_hash,target_id,quota,activate_before,expires,issued_by,issued_at,redeemed_at,revoked_at) VALUES(?,?,?,?,?,?,?,?,?,NULL,NULL)',
                       (ident, action_id, hashlib.sha256(code.encode()).hexdigest(), uid, quota, activate_before, expires, actor, now))
            if version==2:db.execute('UPDATE access_invites SET mode=? WHERE id=?',(mode,ident))
            self.audit(db,actor,'ISSUED_PREMIUM' if mode=='premium_unlimited' else 'ISSUED',ident)
            return {'id':ident,'code':code}

    def activate(self, *, event_key, uid, code_hash):
        uid=user_id(uid);now=int(self.now())
        if open_beta():
            self.can_start(uid)
            return 'activated'
        if not re.fullmatch(r'max:[0-9a-f]{64}',event_key) or not re.fullmatch(r'[0-9a-f]{64}',code_hash):
            raise AccessDenied('invalid_activation')
        with self.db(write=True) as db:
            old=db.execute('SELECT * FROM access_activations WHERE event_key=?',(event_key,)).fetchone()
            if old:
                if (old['user_id'],old['code_hash']) != (uid,code_hash): raise AccessDenied('activation_event_conflict')
                return old['result']
            # Count all attempts, including valid/limited ones: durable global+identity limit.
            count=db.execute('SELECT count(*),sum(user_id=?) FROM access_activations WHERE created_at>?',(uid,now-900)).fetchone()
            limited=count[0]>=100 or (count[1] or 0)>=5
            invite=db.execute('SELECT * FROM access_invites WHERE code_hash=?',(code_hash,)).fetchone()
            valid=(not limited and invite is not None and invite['target_id']==uid and invite['revoked_at'] is None
                   and invite['redeemed_at'] is None and now<invite['activate_before'] and now<invite['expires']
                   and (access_mode(invite)!='premium_unlimited' or premium_enabled()))
            if valid and premium_enabled():
                # Same BEGIN IMMEDIATE as redemption: concurrent activations cannot
                # exceed ten distinct, live client identities. Owner access is separate.
                active = db.execute('SELECT DISTINCT user_id FROM access_entitlements WHERE revoked_at IS NULL AND expires>?', (now,)).fetchall()
                valid = uid in {row[0] for row in active} or len(active) < 10
            result='activated' if valid else 'activation_denied'
            if valid:
                db.execute('UPDATE access_invites SET redeemed_at=? WHERE id=? AND redeemed_at IS NULL',(now,invite['id']))
                db.execute('INSERT INTO access_entitlements(id,invite_id,user_id,quota,expires,revoked_at) VALUES(?,?,?,?,?,NULL)',
                           ('access_'+uuid.uuid4().hex,invite['id'],uid,invite['quota'],invite['expires']))
                if 'mode' in invite.keys():db.execute('UPDATE access_entitlements SET mode=? WHERE invite_id=?',(invite['mode'],invite['id']))
                self.audit(db,uid,'ACTIVATED',invite['id'])
            else: self.audit(db,uid,'ACTIVATION_DENIED',event_key)
            db.execute('INSERT INTO access_activations VALUES(?,?,?,?,?)',(event_key,uid,code_hash,result,now))
            return result

    def _beta_grant(self, db, uid):
        # Reuse admission FKs; these expired internal records cannot activate a
        # user in invite_only. The positive quota is a legacy schema placeholder.
        ident = 'open_beta_access_' + uid
        row = db.execute('SELECT * FROM access_entitlements WHERE id=?', (ident,)).fetchone()
        if row is None:
            invite = 'open_beta_invite_' + uid
            now = int(self.now())
            db.execute('INSERT INTO access_invites(id,action_id,code_hash,target_id,quota,activate_before,expires,issued_by,issued_at,redeemed_at) VALUES(?,?,?,?,1,0,0,?,?,?)',
                       (invite, invite, secrets.token_hex(32), uid, 'open_beta', now, now))
            db.execute('INSERT INTO access_entitlements(id,invite_id,user_id,quota,expires) VALUES(?,?,?,1,0)',
                       (ident, invite, uid))
            self.audit(db, uid, 'OPEN_BETA_REGISTERED', ident)
            row = db.execute('SELECT * FROM access_entitlements WHERE id=?', (ident,)).fetchone()
        return row

    def _grant(self,db,uid):
        if open_beta(): return self._beta_grant(db, uid)
        for row in db.execute('SELECT * FROM access_entitlements WHERE user_id=? AND revoked_at IS NULL AND expires>? ORDER BY expires,id',(uid,int(self.now()))):
            if access_mode(row)=='premium_unlimited':
                if premium_enabled():return row
            elif row['quota']>db.execute("SELECT count(*) FROM access_admissions WHERE entitlement_id=? AND state!='RELEASED'",(row['id'],)).fetchone()[0]:return row
        return None

    def can_start(self,uid):
        with self.db(write=open_beta()) as db: return self._grant(db,user_id(uid)) is not None

    def _case(self, db, case_id, uid, digest):
        row=db.execute('SELECT * FROM access_admissions WHERE case_id=?',(case_id,)).fetchone()
        if row and (row['user_id']!=user_id(uid) or row['assembly_hash']!=digest):
            raise AccessDenied('admission_binding_conflict')
        return row

    def check_case(self,case_id,uid,digest):
        with self.db() as db:
            row=self._case(db,case_id,uid,digest)
            return bool(row and row['state']!='RELEASED' and self._premium_allowed(db,row))

    def reserve(self,case_id,uid,digest):
        uid=user_id(uid)
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',case_id) or not re.fullmatch(r'[0-9a-f]{64}',digest):
            raise AccessDenied('invalid_admission')
        with self.db(write=True) as db:
            old=self._case(db,case_id,uid,digest)
            if old:
                if old['state']=='RELEASED': raise AccessDenied('case_admission_released')
                if not self._premium_allowed(db,old):raise AccessDenied('premium_access_revoked_or_expired')
                return dict(old)
            grant=self._grant(db,uid)
            if grant is None: raise AccessDenied('access_unavailable_or_quota_exhausted')
            now=int(self.now())
            db.execute('INSERT INTO access_admissions VALUES(?,?,?,?,?,?,?)',(case_id,grant['id'],uid,digest,'RESERVED',now,now))
            self.audit(db,uid,'RESERVED',case_id)
            return dict(self._case(db,case_id,uid,digest))

    def _transition(self,case_id,uid,digest,target):
        with self.db(write=True) as db:
            row=self._case(db,case_id,uid,digest)
            if row is None or row['state']=='RELEASED': raise AccessDenied('case_not_admitted')
            if target=='EXECUTING' and not self._premium_allowed(db,row):raise AccessDenied('premium_access_revoked_or_expired')
            if row['state']==target or row['state']=='CONSUMED': return
            if target=='CONSUMED' and row['state']!='EXECUTING': raise AccessDenied('case_not_executed')
            db.execute('UPDATE access_admissions SET state=?,updated_at=? WHERE case_id=?',(target,int(self.now()),case_id))
            self.audit(db,uid,target,case_id)

    def begin_execution(self,case_id,uid,digest): self._transition(case_id,uid,digest,'EXECUTING')
    def consume(self,case_id,uid,digest): self._transition(case_id,uid,digest,'CONSUMED')

    def release(self,case_id,*,actor):
        # EXECUTING is committed BEFORE job creation, closing the refund/dispatch race.
        with self.db(write=True) as db:
            row=db.execute('SELECT state FROM access_admissions WHERE case_id=?',(case_id,)).fetchone()
            if row is None or row['state'] not in {'RESERVED','RELEASED'}: raise AccessDenied('cannot_release_started_case')
            if row['state']=='RELEASED':return
            db.execute("UPDATE access_admissions SET state='RELEASED',updated_at=? WHERE case_id=?",(int(self.now()),case_id))
            self.audit(db,actor,'RELEASED',case_id)

    def revoke(self,ident,*,actor,kind):
        table={'invitation':'access_invites','entitlement':'access_entitlements'}.get(kind)
        if table is None: raise AccessDenied('invalid_revocation')
        with self.db(write=True) as db:
            row=db.execute(f'SELECT * FROM {table} WHERE id=?',(ident,)).fetchone()
            if row is None:raise AccessDenied('access_record_missing')
            if row['revoked_at'] is not None:return
            db.execute(f'UPDATE {table} SET revoked_at=? WHERE id=?',(int(self.now()),ident))
            self.audit(db,actor,'REVOKED_'+kind.upper(),ident)

    def overview(self):
        with self.db() as db:
            invites=[dict(r) for r in db.execute('SELECT * FROM access_invites ORDER BY issued_at DESC')]
            grants=[dict(r) for r in db.execute('''SELECT e.*, (SELECT count(*) FROM access_admissions a WHERE a.entitlement_id=e.id AND state='CONSUMED') AS used,
                (SELECT count(*) FROM access_admissions a WHERE a.entitlement_id=e.id AND state IN ('RESERVED','EXECUTING')) AS reserved
                FROM access_entitlements e ORDER BY expires,id''')]
            for row in invites:
                row.pop('code_hash',None);row['mode']=access_mode(row)
            for g in grants:
                g['mode']='open_beta' if g['id'].startswith('open_beta_access_') else access_mode(g)
                g['remaining']=None if g['mode'] in {'premium_unlimited','open_beta'} else g['quota']-g['used']-g['reserved']
            return dict(invitations=invites,entitlements=grants,
                        admissions=[dict(r) for r in db.execute('SELECT case_id,entitlement_id,state,created_at FROM access_admissions ORDER BY created_at DESC')],
                        history=[dict(r) for r in db.execute('SELECT * FROM access_audit ORDER BY seq DESC LIMIT 500')])


def sanitize_activation(body):
    """Called only after webhook authentication/validation, before durable acceptance."""
    if '_agroscan_access' in body: raise AccessDenied('untrusted_internal_field')
    if body.get('update_type')!='message_created':return body
    message=body['message']; text=message['body'].get('text')
    if not isinstance(text,str) or not text.lstrip().casefold().startswith('/activate'):return body
    parts=text.strip().split()
    code=parts[1] if len(parts)==2 and parts[0].casefold()=='/activate' and re.fullmatch(r'[A-Za-z0-9_-]{32}',parts[1]) else 'invalid'
    return {'update_type':'message_created','timestamp':body['timestamp'],
            'message':{'sender':{'user_id':user_id(message['sender']['user_id'])},
                       'body':{'mid':message['body']['mid'],'text':'[activation]','attachments':[]}},
            '_agroscan_access':hashlib.sha256(code.encode()).hexdigest()}


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description='Explicit additive access migration of an existing ingress DB')
    p.add_argument('database',type=Path);p.add_argument('--migrate',action='store_true',required=True)
    p.add_argument('--premium',action='store_true')
    a=p.parse_args()
    if a.premium:AccessStore(a.database).migrate_premium()
    else:AccessStore(a.database).migrate()


def requires_client_admission(uid):
    """An explicitly enrolled owner can exercise the same beta client path."""
    if not enabled():return False
    if open_beta(): return True
    import intake,closed_beta
    return not intake.is_owner(uid) or (closed_beta.enabled() and store().can_start(uid))
