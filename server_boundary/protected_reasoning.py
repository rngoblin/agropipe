"""Private, bounded, atomic 24h store. Not a job, result or public artifact store.

Only structurally valid AND privacy-cleared output is encrypted before semantics.
Valid output is removed immediately; only failures remain for the 24h window.
No raw content enters logs or the ordinary result contract. Files are 0600 in
an owner-only directory, consistent with the existing sanitized-evidence policy.
"""
import json,os,sqlite3,time,logging
from contextlib import contextmanager
from .reasoning_crypto import ReasoningKeys
from pathlib import Path
from types import SimpleNamespace
from llm_execution.contracts import StageName
from llm_execution.stages import validate_structure,validate_semantics
from llm_execution.reasoning_repair import repair
from server_boundary.privacy import assert_result_privacy
from server_boundary.security import canonical_json_bytes,sha256_bytes

TTL=24*3600
MAX_RECORD=2*1024*1024
MAX_TOTAL=32*1024*1024

class ProtectedReasoning:
    def __init__(self, root, keys=None):
        self.root=Path(root)
        self.keys=keys or ReasoningKeys()

    @staticmethod
    def aad(job, raw_sha, expires, artifact):
        return dict(job_id=job.job_id, request_checksum=job.request_checksum,
                    raw_sha256=raw_sha, schema="agro.protected-reasoning/v1",
                    artifact_identity=artifact, expires=expires)
    @contextmanager
    def db(self):
        if self.root.is_symlink():raise ValueError('unsafe protected store')
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        if self.root.stat().st_mode&0o077 or self.root.stat().st_uid!=os.geteuid():raise ValueError('protected directory permissions')
        p=self.root/'evidence.sqlite3'
        if p.is_symlink():raise ValueError('unsafe protected database')
        try:os.close(os.open(p,os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_WRONLY,0o600))
        except FileExistsError:pass
        if p.stat().st_mode&0o077 or p.stat().st_uid!=os.geteuid():raise ValueError('protected database permissions')
        db=sqlite3.connect(p,timeout=10);db.execute('PRAGMA synchronous=FULL');db.execute('PRAGMA secure_delete=ON');db.execute('PRAGMA foreign_keys=ON')
        db.execute('CREATE TABLE IF NOT EXISTS evidence(job TEXT PRIMARY KEY, expires REAL NOT NULL, content BLOB NOT NULL, sha TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS decisions(job TEXT PRIMARY KEY REFERENCES evidence(job) ON DELETE CASCADE, content BLOB NOT NULL, sha TEXT NOT NULL)')
        try:
            with db:yield db
        finally:db.close()
    def preserve(self,job,release,raw,normalized,errors,response,inputs):
        from llm_execution.normalization import strip_code_fence
        original=json.loads(strip_code_fence(raw))
        validate_structure(StageName.REASONING,original,'protected original')
        assert_result_privacy(StageName.REASONING,original)
        assert_result_privacy(StageName.REASONING,normalized)
        value={'schema':'agro.protected-reasoning/v1','job_id':job.job_id,'request_checksum':job.request_checksum,
               'release':release,'route_sha256':job.route.route_sha256,'raw_output':raw,'original':normalized,
               'raw_sha256':sha256_bytes(raw.encode()),'original_sha256':sha256_bytes(canonical_json_bytes(normalized)),
               'provider_request_id':(response.sanitized_response or {}).get('provider_request_id'),
               'validation_errors':list(errors or []),'privacy':'PASS'}
        data=canonical_json_bytes(value)
        if len(data)>MAX_RECORD:raise ValueError('protected record size limit')
        self.purge()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT content,expires FROM evidence WHERE job=?',(job.job_id,)).fetchone()
            if old:
                old_aad=self.aad(job,value['raw_sha256'],old[1],'original')
                if self.keys.decrypt(old[0],old_aad)!=data:raise ValueError('protected evidence conflict')
                return self.load(job)['validation_errors'] or ['local_validation_incomplete']
            total=sum(db.execute('SELECT coalesce(sum(length(content)),0) FROM '+t).fetchone()[0] for t in ['evidence','decisions'])
            if total+len(data)>MAX_TOTAL:raise ValueError('protected storage full')
            expires=time.time()+TTL
            encrypted=self.keys.encrypt(data,self.aad(job,value['raw_sha256'],expires,'original'))
            if len(encrypted)>MAX_RECORD:raise ValueError('encrypted record size limit')
            if total+len(encrypted)>MAX_TOTAL:raise ValueError('protected storage full')
            db.execute('INSERT INTO evidence VALUES(?,?,?,?)',(job.job_id,expires,encrypted,sha256_bytes(encrypted)))
        # The paid original is now committed. A local validator/repair crash
        # cannot discard it; absent decision means explicit MANUAL_REVIEW.
        # Read and authenticate the committed artifact before deriving a decision.
        normalized=self.load(job)['original']
        if errors is None:
            try:errors=list(validate_semantics(StageName.REASONING,normalized,inputs))
            except Exception:errors=['semantic_checker_failed']
            if not errors:
                # Valid output uses the existing signed success path; do not retain raw.
                with self.db() as db:db.execute('DELETE FROM evidence WHERE job=?',(job.job_id,))
                return []
        candidate=None;changes=[];reason='no_provable_ref_repair';repair_errors=[]
        try:
            extraction=json.loads(next(a.content for a in inputs.artifacts if a.role=='extraction'))
            candidate,changes=repair(normalized,extraction)
            if candidate is not None:
                candidate=validate_structure(StageName.REASONING,candidate,'local ref repair')
                assert_result_privacy(StageName.REASONING,candidate)
                repair_errors=list(validate_semantics(StageName.REASONING,candidate,inputs))
                if repair_errors:candidate=None;changes=[]
        except Exception:
            candidate=None;changes=[];reason='local_revalidation_failed'
        decision={'validation_errors':list(errors),'state':'REPAIRED' if candidate else 'MANUAL_REVIEW','candidate':candidate,
                  'changes':changes,'repair_reason':None if candidate else reason,'repair_validation_errors':repair_errors,
                  'candidate_sha256':sha256_bytes(canonical_json_bytes(candidate)) if candidate else None}
        data=canonical_json_bytes(decision)
        if len(data)>MAX_RECORD:return list(errors)
        data=self.keys.encrypt(data,self.aad(job,value['raw_sha256'],expires,'decision'))
        if len(data)>MAX_RECORD:return list(errors)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            total=sum(db.execute('SELECT coalesce(sum(length(content)),0) FROM '+t).fetchone()[0] for t in ['evidence','decisions'])
            if total+len(data)>MAX_TOTAL:return list(errors)
            db.execute('INSERT INTO decisions VALUES(?,?,?)',(job.job_id,data,sha256_bytes(data)))
        return list(errors)
    def purge(self,now=None):
        if not self.root.exists():return 0
        try:
            with self.db() as db:
                cutoff=time.time() if now is None else now
                db.execute('BEGIN IMMEDIATE')
                expired=db.execute('SELECT job,content,sha,expires FROM evidence WHERE expires<=?',(cutoff,)).fetchall()
                for job_id,content,checksum,expires in expired:
                    if sha256_bytes(content)!=checksum:raise ValueError()
                    context=json.loads(content)['aad']
                    job=SimpleNamespace(job_id=job_id,request_checksum=context['request_checksum'])
                    # Authenticate expiry before deleting: corrupted metadata must
                    # never turn an unexpired artifact into an expired one.
                    self.keys.decrypt(content,self.aad(job,context['raw_sha256'],expires,'original'))
                    db.execute('DELETE FROM evidence WHERE job=?',(job_id,))
                return len(expired)
        except Exception:
            logging.getLogger(__name__).warning('protected_reasoning_cleanup_failed')
            raise ValueError('protected_reasoning_cleanup_failed') from None
    def load(self,job):
        with self.db() as db:
            row=db.execute('SELECT content,sha,expires FROM evidence WHERE job=?',(job.job_id,)).fetchone()
            decision=db.execute('SELECT content,sha FROM decisions WHERE job=?',(job.job_id,)).fetchone()
        if not row or row[2]<=time.time():raise ValueError('protected evidence unavailable or expired')
        if sha256_bytes(row[0])!=row[1]:raise ValueError('protected evidence integrity')
        try:raw_sha=json.loads(row[0])['aad']['raw_sha256']
        except Exception:raise ValueError('encrypted evidence required') from None
        value=json.loads(self.keys.decrypt(row[0],self.aad(job,raw_sha,row[2],'original')))
        if sha256_bytes(value['raw_output'].encode())!=raw_sha or sha256_bytes(canonical_json_bytes(value['original']))!=value['original_sha256']:
            raise ValueError('protected output integrity')
        if value['request_checksum']!=job.request_checksum:raise ValueError('protected job identity')
        if decision:
            if sha256_bytes(decision[0])!=decision[1]:raise ValueError('decision integrity')
            value.update(json.loads(self.keys.decrypt(decision[0],self.aad(job,raw_sha,row[2],'decision'))))
        else:value.update(state='MANUAL_REVIEW',candidate=None,candidate_sha256=None,changes=[],repair_reason='local_validation_incomplete')
        return value
