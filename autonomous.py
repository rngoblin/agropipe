"""V6.5 policy extensions to existing workflow, quality gate and notifications.

No queue, entitlement or financial ledger here. Disabled unless explicitly enabled.
"""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
from datetime import datetime, timezone

import httpx
from state_atomicity import atomic_write_json, atomic_update_json

POLICY = 'client-auto/v1'
BACKOFF = (5, 20, 80)
PROCESSING_NOTICE_SECONDS = 900


def enabled():
    return os.environ.get('AGROPIPE_V65_AUTONOMOUS') == '1'


def client(case):
    import client_access
    return enabled() and client_access.admitted(case)


def permitted(case, decision):
    return client(case) and decision.get('automation_policy') == POLICY


def strict_reasons(collected, *, bounded_beta=False):
    """Only bounded, no-intervention reports may leave without human review."""
    a,e,r,*_ = collected
    reasons = []
    if bounded_beta:
        from agronomy.standard import validate_publication, AssessmentStop
        try:validate_publication(a,e,r,case_id=a['case_id'],allow_unmapped=True)
        except (ValueError,KeyError,TypeError,AssessmentStop):return ['assessment_invalid_or_unsafe']
        if (a['condition']['overall']=='INSUFFICIENT_EVIDENCE' or not a['chains']
            or any(n['level']>2 or n['application_justified_now'] for n in a['nutrition'])):
            reasons.append('unsafe_intervention_or_insufficient_evidence')
        # Renderer uses the deterministic source-bound assessment, never raw
        # reasoning recommendations. Free-text observation headings still need
        # review if they contain treatment directives or dosage claims.
        import re
        text=a['stage']['label']+' '+' '.join(o['what']+' '+o['appearance'] for o in e['observations'])
        if re.search(r'(?i)внести|вносить|опрыск|обработать|применить|доз[аыу]|пестицид|гербицид|фунгицид|инсектицид|кг/га|л/га',text):
            reasons.append('unverified_treatment_in_observation')
        return reasons
    if (a['condition']['overall'] != 'FAVORABLE' or a['diagnostics']
            or a['stage']['value'] == 'unknown' or a['outlook']['category'] != 'FAVORABLE_INDICATORS'
            or any(n['level'] != 0 for n in a['nutrition'])):
        reasons.append('substantial_agronomic_uncertainty')
    if any(r.get(k) for k in ('objects','protection','nutrition','agronomy','plant_health')):
        reasons.append('diagnosis_or_intervention_requires_owner')
    if r.get('harvest_readiness') or r.get('yield_potential'):
        reasons.append('forecast_requires_owner')
    if not e.get('timing',{}).get('date_survey') or not e.get('observations'):
        reasons.append('critical_source_gap')
    return reasons


def jobs(case):
    from server_boundary.store import AJobStore
    store=AJobStore(case)
    return [(p.name, store.status(p.name).value) for p in sorted(store.root.glob('job_*')) if p.is_dir()]


def recovery_needed(case):
    return any(status in {'sent','accepted_by_b','running','unknown_ambiguous'} for _,status in jobs(case))


def remember_financial(status):
    import dashboard.config as config
    path=Path(os.environ.get('AGROPIPE_STATE_DIR',config.STATE_DIR))/'workflow_financial_observation.json'
    budget=status.get('pilot_budget',{})
    row={'observed_at':time.time(), 'spent_micro':budget.get('spent_micro'),
         'reserved_micro':budget.get('reserved_micro'), 'paid_ready':budget.get('beta_admission',{}).get('ready',budget.get('ready',False)), 'status':status.get('status'),'hold':budget.get('deployment_financial_hold') or (status.get('deployment') or {}).get('financial_hold')}
    atomic_write_json(path,row)


def on_failure(case, exc):
    """Retry reconciliation/pre-dispatch connectivity only, never a paid replay."""
    import owner_workflow_state as state
    try: ambiguous=recovery_needed(case)
    except Exception: ambiguous=False
    from server_boundary.errors import NetworkTransportError, NetworkAuthenticationError, MalformedNetworkResponse, CapacityError
    safe_network=(isinstance(exc,(httpx.TransportError,ConnectionError,TimeoutError,NetworkTransportError,CapacityError))
                  and not isinstance(exc,(NetworkAuthenticationError,MalformedNetworkResponse)))
    safe_db=isinstance(exc,sqlite3.OperationalError) and any(x in str(exc).lower() for x in ('locked','unable to open','disk i/o'))
    category=('inference_unknown' if ambiguous else 'database_unavailable' if safe_db
              else 'b_unreachable' if safe_network else 'needs_attention')
    text=str(exc).lower()
    if 'privacy' in text:category='privacy_failure'
    elif any(s in text for s in ('budget','financial','hold')):category='financial_stop'
    elif 'render' in text or 'pdf' in text:category='pdf_failure'
    import closed_beta
    waiting=closed_beta.enabled() and category=='financial_stop' and not jobs(case)
    def update(current):
        count=int(current.get('retry_count',0))
        if waiting:
            return {**current,'status':'WAIT_BUDGET','current_stage':'WAIT_BUDGET','blocker':{'category':'financial_stop','detail':'materials retained; waiting for financial admission'},'retry_at':None,'ambiguity':False,'updated_at':state.utc_now()}
        retry=(ambiguous or safe_network or safe_db) and count<len(BACKOFF)
        return {**current,'status':'RETRY_WAIT' if retry else 'BLOCKED',
            'current_stage':'RETRY_WAIT' if retry else 'NEEDS_ATTENTION',
            'blocker':{'category':category,'detail':'automatic processing paused'},
            'retry_count':count+1 if retry else count,
            'retry_at':time.time()+BACKOFF[count] if retry else None,
            'ambiguity':ambiguous,'updated_at':state.utc_now()}
    return atomic_update_json(state.path_for(case),update,default=None)


def due(state):
    if state.get('status')=='WAIT_BUDGET':
        import dashboard.config as config
        path=Path(os.environ.get('AGROPIPE_STATE_DIR',config.STATE_DIR))/'workflow_financial_observation.json'
        try:row=json.loads(path.read_bytes())
        except (OSError,ValueError):return False
        return row.get('paid_ready') is True and 0<=time.time()-row.get('observed_at',0)<120
    return state.get('status')!='RETRY_WAIT' or (state.get('retry_at') or 0)<=time.time()


def reference(case):
    return hashlib.sha256(Path(case).name.encode()).hexdigest()[:12]


MESSAGES={
    'sent':'Отчёт доставлен.', 'inference_unknown':'Исход анализа неизвестен. Повтор платного запроса запрещён; выполняется ограниченная сверка.',
    'b_unreachable':'Связь с обработчиком недоступна. Материалы сохранены; запланирована безопасная проверка связи.',
    'database_unavailable':'Хранилище недоступно. Обработка остановлена; материалы сохраняются.',
    'integrity':'Нарушена доступность или целостность хранилища. Требуется вмешательство.',
    'financial_stop':'Финансовый допуск закрыт. Платное исполнение остановлено.',
    'privacy_failure':'Privacy-проверка не пройдена. Автообработка остановлена.',
    'pdf_failure':'PDF не сформирован. Автоотправка остановлена.',
    'needs_attention':'Обращение требует проверки владельца. Автоотправка остановлена.',
    'delivery_unknown':'Доставка не подтверждена или остановлена проверкой. При неизвестном исходе возможна уже выполненная отправка; автоматический повтор запрещён.',
    'delivery_pending':'Доставка задерживается. Документ сохранён; выполняются ограниченные безопасные повторы.',
    'quota':'Клиент не может создать обращение: доступ отсутствует или квота исчерпана.',
    'slow':'Обработка превысила ожидаемое время. Проверьте состояние обращения.',
}


async def notice(api, root, kind, recipient, *, text=None):
    import owner_workflow
    root=Path(root);root.mkdir(parents=True,exist_ok=True,mode=0o700)
    return await owner_workflow._send_once(api,case_dir=root,
        marker_name='NOTIFIED_V65_'+kind, schema=owner_workflow.ALERT_NOTIFICATION_SCHEMA,
        recipient=int(recipient),text=text or f'AGROSCAN · {reference(root)}. {MESSAGES[kind]}',
        binding={'category':kind}, retry_safe=True)


async def maintain(api,policy,owner_user_id):
    """Called by the existing workflow loop, including when no candidate is due."""
    import owner_workflow_state as states
    import client_access
    if client_access.premium_enabled():await observe_service(api,policy,owner_user_id)
    attention=sent=received=0
    for case in sorted(policy.cases_root.iterdir()) if policy.cases_root.is_dir() else ():
        if (case / "V7_HANDOFF.json").exists():continue
        if case.name.startswith(('_','.')) or case.is_symlink() or not case.is_dir():continue
        if not client_access.is_client_case(case):continue
        received+=1
        state=states.load(case) or {}
        # Crash between durable approval and durable send request: revalidate the
        # original signed evidence; no analysis and no new paid job.
        if ((case/'APPROVED').is_file() and not any((case/n).exists() for n in ('SEND_REQUESTED','SENDING','SENT','STUCK'))
                and due(state) and state.get('status') not in {'BLOCKED','MANUAL_REVIEW','PRIVACY_REVIEW_REQUIRED'}):
            import case_state, owner_workflow
            approval=case_state.load_workflow_marker(case/'APPROVED','approved')
            if approval.get('approval_method')=='automatic-v63':
                try:owner_workflow.review_case_quality(case,policy=policy)
                except Exception as exc:on_failure(case,exc)
                state=states.load(case) or {}
        kind=None
        if (case/'SENT').is_file():
            import case_state
            receipt=case_state.load_workflow_marker(case/'SENT','sent')
            if not case_state.marker_matches_current(case,receipt):raise ValueError('invalid delivery receipt')
            client_access.settle_case(case);sent+=1;kind=None if client_access.premium_enabled() else 'sent'
        elif (case/'STUCK').is_file():attention+=1;kind='delivery_unknown'
        elif not client_access.admitted(case):attention+=1;kind='needs_attention'
        elif (case/'delivery_attempts.json').exists():attention+=1;kind='delivery_pending'
        elif state.get('status') in {'BLOCKED','MANUAL_REVIEW','PRIVACY_REVIEW_REQUIRED','RETRY_WAIT','WAIT_BUDGET'}:
            attention+=1;kind=(state.get('blocker') or {}).get('category','needs_attention')
            if kind not in MESSAGES:kind='needs_attention'
        elif state.get('status') in {'RUNNING','AUTO_APPROVED'} and state.get('started_at'):
            if time.time()-datetime.fromisoformat(state['started_at']).timestamp()>900:kind='slow'
        if not state and time.time()-(case/'assembly.json').stat().st_mtime>PROCESSING_NOTICE_SECONDS:
            kind='slow';attention+=1
        if kind:
            await notice(api,case,kind,owner_user_id)
            if kind!='sent':
                uid,_=client_access.case_identity(case)
                await notice(api,case,'client_status',uid,text='Обращение сохранено. Обработка или доставка задерживается; владелец уведомлён. Повторно отправлять материалы не нужно.')
        await retry_notices(api,case)
    global_root=policy.state_dir/'owner-notifications'
    financial_path=policy.state_dir/'workflow_financial_observation.json'
    cost='Расходы/резервы: нет свежих данных.'
    availability='Доступность B: нет свежих данных.'
    if financial_path.is_file():
        row=json.loads(financial_path.read_bytes())
        if time.time()-row['observed_at']<120:
            availability='A: работает; B: '+str(row.get('status','неизвестно'))+('. Финансовый HOLD.' if row.get('hold') else '.')
        if time.time()-row['observed_at']<3600 and all(type(row.get(k)) is int for k in ('spent_micro','reserved_micro')):
            cost=f"Известные расходы: {row['spent_micro']} microUSD; резерв: {row['reserved_micro']} microUSD."
    day=datetime.now(timezone.utc).strftime('%Y%m%d')
    await notice(api,global_root,'summary_'+day,owner_user_id,
        text=f'AGROSCAN · сводка. Принято: {received}; доставлено: {sent}; требует внимания/ожидает: {attention}. {cost} {availability}')
    await retry_notices(api,global_root)


async def observe_service(api,policy,owner):
    """A bounded read-only probe in the existing worker; no extra service."""
    import asyncio, owner_test_e2e, client_access
    p=policy.state_dir/'workflow_financial_observation.json'
    previous=json.loads(p.read_bytes()) if p.is_file() else {}
    if time.time()-previous.get('observed_at',0)<60:return
    def probe():
        config=owner_test_e2e.load_route_config(policy.route_config)
        transport=owner_test_e2e._transport(config)
        if hasattr(transport,'timeouts'):
            from server_boundary.network_client import NetworkTimeouts
            transport.timeouts=NetworkTimeouts(connect_seconds=3,response_seconds=10)
        from server_boundary.errors import CapacityError
        try:return transport.health_status('ready')
        except CapacityError:return transport.admission_status()
    try:status=await asyncio.to_thread(probe)
    except Exception:
        status={'status':'unreachable'}
    remember_financial(status)
    beta=status.get('pilot_budget',{}).get('beta_admission')
    if beta and beta.get('ready'):status={**status,'deployment':{},'pilot_budget':{**status['pilot_budget'],'deployment_financial_hold':None}}
    kind=('b_unreachable' if status.get('status')=='unreachable' else
          'financial_stop' if (status.get('deployment') or {}).get('financial_hold') or status.get('pilot_budget',{}).get('deployment_financial_hold') else None)
    incident=atomic_update_json(policy.state_dir/'workflow_service_incident.json',
        lambda old:dict(kind=kind,sequence=old.get('sequence',0)+(old.get('kind')!=kind)),default={})
    if kind:
        await notice(api,policy.state_dir/'owner-notifications',f"service_{kind}_{incident['sequence']}",owner,
                     text='AGROSCAN · '+MESSAGES[kind])
    with client_access.store().db() as db:
        oldest=db.execute("SELECT min(durable_accepted_at) FROM ingress_events WHERE state IN ('accepted','processing','failed_retryable')").fetchone()[0]
        failed=db.execute("SELECT count(*) FROM ingress_events WHERE state='failed_terminal'").fetchone()[0]
    if failed or (oldest and time.time()-datetime.fromisoformat(oldest).timestamp()>PROCESSING_NOTICE_SECONDS):
        await notice(api,policy.state_dir/'owner-notifications','slow',owner)


async def retry_notices(api,root):
    for marker in Path(root).glob('NOTIFIED_V65_*'):
        if marker.is_symlink():continue
        row=json.loads(marker.read_bytes())
        if row.get('state')=='RETRY_WAIT':
            await notice(api,root,row['category'],row['recipient'].split(':')[1],text=row['text'])


def notification_echo(body,cases_root,state_root):
    message=body.get('message') or {}
    if (message.get('sender') or {}).get('is_bot') is True:return True
    mid=(message.get('body') or {}).get('mid')
    if not mid:return False
    paths=list(Path(cases_root).glob('*/NOTIFIED_V65_*'))+list((Path(state_root)/'owner-notifications').glob('NOTIFIED_V65_*'))
    for path in paths:
        if path.is_symlink():continue
        if json.loads(path.read_bytes()).get('max_message_id')==str(mid):return True
    return False
