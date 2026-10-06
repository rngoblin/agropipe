"""D2 deployment regressions: no inference, disposable files, no live services."""
from pathlib import Path
import os
import shlex
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / 'deploy/server-a/install_egress_policy.sh'


def shell_functions():
    return INSTALLER.read_text().split('case "${1:-}" in')[0].replace(
        'source_dir="$(cd "$(dirname "$0")" && pwd -P)"',
        'source_dir=' + shlex.quote(str(INSTALLER.parent)))


@pytest.mark.fast
def test_routed_cold_start_does_not_run_validation_in_two_python_processes():
    unit = (ROOT / 'deploy/server-b/agropipe-server-b-routes.service').read_text()
    assert not any(line.startswith('ExecStartPre=') for line in unit.splitlines())
    assert '-m server_boundary.b_service serve' in unit
    assert 'AGROPIPE_B_IDLE_SHUTDOWN_SECONDS=120' in unit
    assert 'Restart=no' in unit
    assert 'RestrictAddressFamilies=AF_UNIX AF_INET' in unit


@pytest.mark.fast
@pytest.mark.parametrize('bad_phase', ['_runtime_config', '_validate_runtime_paths'])
def test_serve_fails_before_tls_or_provider_creation(monkeypatch, bad_phase):
    from server_boundary import b_service as b
    events = []
    monkeypatch.setattr(b, '_runtime_config', lambda: object())
    def fail(*args):
        raise RuntimeError('invalid deployment')
    monkeypatch.setattr(b, bad_phase, fail)
    monkeypatch.setattr(b, 'create_mtls_server', lambda **kwargs: events.append('listen'))
    monkeypatch.setattr(b, '_build_provider', lambda *args: events.append('provider'))
    with pytest.raises(RuntimeError, match='invalid deployment'):
        b.main(['serve'])
    assert events == []


@pytest.mark.fast
def test_backup_privacy_does_not_change_restored_destination_metadata(tmp_path):
    targets = [tmp_path / ('target-' + str(i)) for i in range(8)]
    contents = [b'public accepted deployment bytes\n' + str(i).encode() for i in range(8)]
    for i, path in enumerate(targets):
        path.write_bytes(contents[i]); path.chmod(0o755 if i < 2 else 0o644)
    backup = tmp_path / 'backup'
    # macOS install lacks GNU -D. The shim checks the ownership contract and
    # delegates copying/modes to native install; it never touches a live path.
    install = '''install() {
      [[ "$1" == "-D" && "$2" == "-o" && "$3" == root && "$4" == "-g" && "$5" == root && "$6" == "-m" ]] || return 90
      mkdir -p "$(dirname "$9")"
      /usr/bin/install -m "$7" "$8" "$9"
    }
'''
    code = shell_functions() + '\n' + install + '\n'
    code += 'targets=(' + ' '.join(shlex.quote(str(p)) for p in targets) + ')\n'
    code += 'state_dir=' + shlex.quote(str(tmp_path / 'state')) + '\n'
    code += 'nft_bin=/usr/bin/false\nsystemctl() { printf "disabled\\n"; }\n'
    code += 'backup_targets ' + shlex.quote(str(backup)) + '\n'
    code += 'for file in "${targets[@]}"; do printf changed > "$file"; chmod 0600 "$file"; done\n'
    code += 'restore_target_files ' + shlex.quote(str(backup)) + '\n'
    subprocess.run(['bash', '-c', code], check=True, capture_output=True)
    assert [p.read_bytes() for p in targets] == contents
    assert [p.stat().st_mode & 0o777 for p in targets] == [0o755] * 2 + [0o644] * 6
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in (backup / 'files').iterdir())


@pytest.mark.fast
def test_failed_rollback_preflight_has_no_systemd_or_restore_mutation(tmp_path):
    backup = tmp_path / 'backups' / 'point'
    (backup / 'files').mkdir(parents=True)
    log = tmp_path / 'mutations'
    code = shell_functions() + '\n'
    code += 'backup_root=' + shlex.quote(str(backup.parent)) + '\nrequire_root() { :; }\n'
    code += 'rollback_preflight() { return 1; }\n'
    code += 'systemctl() { echo systemctl >> '+shlex.quote(str(log))+'; }\n'
    code += 'restore_table() { echo table >> '+shlex.quote(str(log))+'; }\n'
    code += 'restore_target_files() { echo files >> '+shlex.quote(str(log))+'; }\n'
    code += 'restore_systemd_state() { echo state >> '+shlex.quote(str(log))+'; }\n'
    code += 'rollback '+shlex.quote(str(backup))+'\n'
    p = subprocess.run(['bash', '-c', code], capture_output=True)
    assert p.returncode != 0
    assert not log.exists()


def rollback_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location('r08_rollback', ROOT/'deploy/server-a/egress_rollback.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def rollback_artifact(tmp_path):
    import hashlib
    import json
    m = rollback_module()
    directory = tmp_path/'backup'
    (directory/'files').mkdir(parents=True)
    specs = json.loads(m.SPEC.read_text())
    for i, spec in enumerate(specs):
        (directory/'files'/str(i)).write_bytes((ROOT/'deploy/server-a'/spec['source']).read_bytes())
    (directory/'last-known.absent').touch()
    (directory/'before-owned-table.nft').write_text('table inet agropipe_a_egress { comment "agropipe-managed:a-egress/v1" }\n')
    (directory/'systemd-state').write_text('service_enabled=enabled\ntimer_enabled=enabled\ntimer_active=inactive\n')
    for p in [directory,*directory.rglob('*')]: p.chmod(0o700 if p.is_dir() else 0o600)
    pins = [hashlib.sha256((directory/'files'/str(i)).read_bytes()).hexdigest() for i in (0,1)]
    def plan(**kwargs):
        return m.plan(directory,executable_pins=pins,uid=os.getuid(),gid=os.getgid(),**kwargs)
    return m,directory,pins,plan


@pytest.mark.fast
def test_neutral_rollback_plan_preserves_bytes_modes_cache_and_timer_state(rollback_artifact):
    m,d,pins,plan = rollback_artifact
    before=m.inventory(d,uid=os.getuid(),gid=os.getgid())
    result=plan()
    assert [x['mode'] for x in result['files']] == ['0755']*2+['0644']*6
    assert all(x['owner']==x['group']=='root' for x in result['files'])
    assert [x['sha256'] for x in result['files'][:2]]==pins
    assert result['systemd']['timer_active']=='inactive'
    assert result['cache']=='remove' and result['config']['coverage']=='artifact'
    assert m.inventory(d,uid=os.getuid(),gid=os.getgid())==before


@pytest.mark.fast
def test_openai_only_rollback_keeps_external_config_and_absent_neutral_marker(rollback_artifact,tmp_path):
    m,d,pins,plan=rollback_artifact
    (d/'files/2').unlink();(d/'files/2.absent').touch();(d/'files/2.absent').chmod(0o600)
    unit=d/'files/4';unit.write_text(unit.read_text().replace('/provider-hosts.conf','/openai-provider-hosts.conf'))
    legacy=tmp_path/'legacy.conf';legacy.write_text('api.openai.com\n');legacy.chmod(0o644)
    result=plan(legacy_config=legacy)
    assert result['files'][2]['action']=='remove'
    assert result['config']['hosts']==['api.openai.com']
    assert result['config']['coverage']=='external_dependency'


@pytest.mark.fast
@pytest.mark.parametrize('kind',['corrupt_exec','bad_mode','missing_file','conflicting_marker','bad_cache','bad_state','symlink','extra_nft'])
def test_rollback_preflight_rejects_unsafe_artifact_without_mutation(rollback_artifact,kind):
    m,d,pins,plan=rollback_artifact
    if kind=='corrupt_exec': (d/'files/1').write_bytes(b'corrupted')
    elif kind=='bad_mode': (d/'files/0').chmod(0o755)
    elif kind=='missing_file': (d/'files/3').unlink()
    elif kind=='conflicting_marker': (d/'files/0.absent').touch();(d/'files/0.absent').chmod(0o600)
    elif kind=='bad_cache': (d/'last-known.absent').unlink();(d/'last-known.json').write_text('{}');(d/'last-known.json').chmod(0o600)
    elif kind=='bad_state': (d/'systemd-state').write_text('timer_active=$(touch PWNED)\n')
    elif kind=='symlink': (d/'files/3').unlink();(d/'files/3').symlink_to(d/'files/4')
    else: (d/'before-owned-table.nft').write_text((d/'before-owned-table.nft').read_text()+'flush ruleset\n')
    with pytest.raises((RuntimeError,ValueError)):
        plan()
    assert not (ROOT/'PWNED').exists()


@pytest.mark.fast
def test_new_backup_full_manifest_detects_non_executable_corruption(rollback_artifact):
    import json
    m,d,pins,plan=rollback_artifact
    manifest=d/m.MANIFEST
    manifest.write_text(json.dumps(m.inventory(d,uid=os.getuid(),gid=os.getgid())))
    manifest.chmod(0o600)
    assert plan()['files'][3]['action']=='install'
    (d/'files/3').write_text('corrupt README')
    with pytest.raises(RuntimeError,match='manifest mismatch'):plan()


@pytest.mark.fast
def test_nft_preflight_is_check_only_and_refuses_unowned_current(rollback_artifact,monkeypatch):
    from types import SimpleNamespace
    m,d,pins,plan=rollback_artifact
    calls=[]
    def run(args,**kwargs):
        calls.append((args,kwargs.get('input')))
        return SimpleNamespace(returncode=0,stdout='table inet agropipe_a_egress { comment "agropipe-managed:a-egress/v1" }',stderr='')
    monkeypatch.setattr(m.subprocess,'run',run)
    m.check_nft(plan(),'nft')
    assert calls[0][0]==['nft','list','table','inet','agropipe_a_egress']
    assert calls[1][0]==['nft','--check','--file','-']
    assert calls[1][1].startswith('destroy table inet agropipe_a_egress\n')
    monkeypatch.setattr(m.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=0,stdout='unowned',stderr=''))
    with pytest.raises(RuntimeError,match='not owned'):m.check_nft(plan(),'nft')


@pytest.mark.fast
def test_first_install_absent_state_is_a_valid_rollback_plan(rollback_artifact):
    import json
    m,d,pins,plan=rollback_artifact
    for p in (d/'files').iterdir():p.unlink()
    for i in range(8):
        p=d/'files'/f'{i}.absent';p.touch();p.chmod(0o600)
    (d/'before-owned-table.nft').unlink()
    p=d/'before-owned-table.absent';p.touch();p.chmod(0o600)
    manifest=d/m.MANIFEST
    manifest.write_text(json.dumps(m.inventory(d,uid=os.getuid(),gid=os.getgid())))
    manifest.chmod(0o600)
    value=m.plan(d,uid=os.getuid(),gid=os.getgid())
    assert all(row['action']=='remove' for row in value['files'])
    assert value['batch'] is None and value['config'] is None


@pytest.mark.fast
def test_owned_restore_streams_only_verified_table_and_does_not_modify_backup(rollback_artifact,tmp_path):
    m,d,pins,plan=rollback_artifact
    output=tmp_path/'batch'
    stub=tmp_path/'nft'
    stub.write_text('#!/bin/bash\n[[ "$*" == "--file -" ]] || exit 9\ncat > '+shlex.quote(str(output))+'\n')
    stub.chmod(0o755)
    before=m.inventory(d,uid=os.getuid(),gid=os.getgid())
    code=shell_functions()+'\nnft_bin='+shlex.quote(str(stub))+'\nrestore_table '+shlex.quote(str(d))+'\n'
    subprocess.run(['bash','-c',code],check=True,capture_output=True)
    assert output.read_text()==plan()['batch']
    assert m.inventory(d,uid=os.getuid(),gid=os.getgid())==before


@pytest.mark.fast
def test_restore_file_failure_cannot_be_hidden_by_conditional_cleanup(tmp_path):
    d=tmp_path/'backup';(d/'files').mkdir(parents=True)
    log=tmp_path/'calls'
    code=shell_functions()+'\ninstall_target() { echo "$1" >> '+shlex.quote(str(log))+'; return 1; }\n'
    code+='if restore_target_files '+shlex.quote(str(d))+'; then exit 99; else exit 0; fi\n'
    subprocess.run(['bash','-c',code],check=True,capture_output=True)
    assert log.read_text().splitlines()==['0']
