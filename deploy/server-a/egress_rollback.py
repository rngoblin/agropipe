#!/usr/bin/env python3
"""Validate an owned egress backup before any live rollback mutation.

Legacy artifacts require independently verified executable SHA pins. New
artifacts carry a root-private full content manifest. Check/plan never writes.
"""
from __future__ import annotations
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess

SPEC = Path(__file__).with_name('egress_targets.json')
MANIFEST = 'manifest.json'
OWNER = 'agropipe-managed:a-egress/v1'
TABLE = 'agropipe_a_egress'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def inventory(directory, *, uid=0, gid=0):
    require(directory.is_dir(), 'backup directory missing')
    for parent in [directory, *directory.parents]:
        require(not parent.is_symlink(), 'symlink backup ancestor')
    rows = {}
    for path in [directory, *sorted(directory.rglob('*'))]:
        s = path.lstat()
        require(stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode), 'backup contains symlink/special file')
        require((s.st_uid, s.st_gid) == (uid, gid), 'backup ownership mismatch')
        require(stat.S_IMODE(s.st_mode) == (0o700 if path.is_dir() else 0o600), 'backup private mode mismatch')
        if path.is_file() and path != directory / MANIFEST:
            rows[str(path.relative_to(directory))] = digest(path.read_bytes())
    return rows


def owned_batch(text):
    require('comment "'+OWNER+'"' in text, 'backup table is not owned')
    plain = re.sub(r'"(?:\\.|[^"\\])*"|#[^\n]*', ' ', text)
    require(re.match(r'\s*table\s+inet\s+'+TABLE+r'\s*\{', plain), 'unexpected table')
    depth, end = 0, None
    for i, char in enumerate(plain):
        if char == '{': depth += 1
        elif char == '}':
            depth -= 1
            require(depth >= 0, 'unbalanced table')
            if depth == 0:
                end = i+1
                break
    require(end is not None and not plain[end:].strip(), 'extra nft commands')
    require(not re.search(r'\b(include|flush|destroy|delete|add|insert|replace)\b', plain), 'unexpected nft command')
    return 'destroy table inet '+TABLE+'\n\n'+text


def plan(directory, *, executable_pins=(), uid=0, gid=0, legacy_config=None):
    before = inventory(directory, uid=uid, gid=gid)
    specs = json.loads(SPEC.read_text())
    # The shipped policy config is the sole provider-host authority.
    allowed_hosts = {line.split('#',1)[0].strip() for line in
                     SPEC.with_name(specs[2]['source']).read_text().splitlines()
                     if line.split('#',1)[0].strip()}
    manifest = directory / MANIFEST
    if manifest.exists():
        require(json.loads(manifest.read_text()) == before, 'backup content manifest mismatch')
    else:
        require(len(executable_pins) == 2 and all(re.fullmatch('[0-9a-f]{64}', h) for h in executable_pins),
                'legacy backup requires independently verified executable SHA pins')
    def pair(name, absent):
        require((name in before) != (absent in before), 'missing/conflicting backup coverage: '+name)
        if absent in before:
            require((directory/absent).stat().st_size == 0, 'nonempty absent marker')
            return None
        return directory/name
    files = [pair('files/'+str(i), 'files/'+str(i)+'.absent') for i in range(len(specs))]
    if executable_pins:
        for i, expected in enumerate(executable_pins):
            require(files[i] is not None and digest(files[i].read_bytes()) == expected, 'executable provenance mismatch')
    rows = [dict(spec, action='remove' if file is None else 'install',
                 sha256=None if file is None else digest(file.read_bytes()))
            for spec, file in zip(specs, files)]
    config = None
    config_ref = None
    coverage = None
    hosts = None
    if files[4] is not None:
        config_refs = re.findall(r'--config\s+(\S+)', files[4].read_text())
        require(len(config_refs) == 1, 'ambiguous service config reference')
        config_ref = config_refs[0]
        if config_ref == specs[2]['target']:
            config = files[2]
            require(config is not None, 'restored neutral config missing')
            coverage = 'artifact'
        else:
            # This compatibility dependency survives neutral-config installation.
            old_name = Path(specs[2]['target']).with_name('openai-provider-hosts.conf')
            require(config_ref == str(old_name), 'unexpected service config dependency')
            config = legacy_config or old_name
            s = config.lstat()
            require(stat.S_ISREG(s.st_mode) and (s.st_uid,s.st_gid)==(uid,gid)
                    and not (s.st_mode & 0o022), 'unsafe legacy config dependency')
            coverage = 'external_dependency'
        hosts = [line.split('#',1)[0].strip() for line in config.read_text().splitlines() if line.split('#',1)[0].strip()]
        require(hosts and len(set(hosts)) == len(hosts) and set(hosts) <= allowed_hosts, 'invalid restored host list')
    cache = pair('last-known.json','last-known.absent')
    if cache:
        value = json.loads(cache.read_text())
        require(value.get('schema') == 'agropipe.a-egress-cache/v1' and (hosts is None or value.get('hosts') == hosts), 'cache schema/hosts mismatch')
        for family in (4,6):
            for prefix in ('current','applied'):
                addresses = value.get(prefix+'_ipv'+str(family))
                require(isinstance(addresses,list) and all(ipaddress.ip_address(a).version == family and ipaddress.ip_address(a).is_global for a in addresses), 'invalid cache addresses')
            require(set(value['current_ipv'+str(family)]) <= set(value['applied_ipv'+str(family)]), 'inconsistent cache addresses')
        require(value['current_ipv4'] or value['current_ipv6'], 'empty cache')
    state = directory/'systemd-state'
    require('systemd-state' in before, 'systemd-state missing')
    states = {}
    for line in state.read_text().splitlines():
        key, sep, raw = line.partition('=')
        require(sep and key not in states, 'invalid systemd-state')
        values = shlex.split(raw)
        require(len(values)==1, 'invalid systemd-state value')
        states[key] = values[0]
    require(set(states) == {'service_enabled','timer_enabled','timer_active'}, 'systemd-state coverage mismatch')
    for key in ('service_enabled','timer_enabled'):
        require(states[key] in {'enabled','disabled','not-found','static',''}, 'unsupported enablement state')
    require(states['timer_active'] in {'active','inactive','unknown',''}, 'unsupported timer state')
    table = pair('before-owned-table.nft','before-owned-table.absent')
    batch = owned_batch(table.read_text()) if table else None
    require(inventory(directory,uid=uid,gid=gid) == before, 'backup changed during preflight')
    return dict(files=rows, config=None if config is None else dict(path=config_ref,coverage=coverage,hosts=hosts,sha256=digest(config.read_bytes())),
                cache='restore' if cache else 'remove', systemd=states, batch=batch,
                artifact_sha256=digest(json.dumps(before,sort_keys=True).encode()))


def check_nft(value, nft):
    current = subprocess.run([nft,'list','table','inet',TABLE],capture_output=True,text=True,timeout=15)
    if current.returncode == 0:
        require(OWNER in current.stdout, 'current table is not owned')
    else:
        require('no such file' in current.stderr.lower(), 'cannot inspect current owned table')
    batch = value['batch']
    if batch is None and current.returncode == 0:
        batch = 'delete table inet '+TABLE+'\n'
    if batch is not None:
        p = subprocess.run([nft,'--check','--file','-'],input=batch,capture_output=True,text=True,timeout=15)
        require(p.returncode == 0, 'owned nft rollback preflight failed')
    return value


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['record','check'])
    parser.add_argument('directory',type=Path)
    parser.add_argument('--nft',default='/usr/sbin/nft')
    parser.add_argument('--expected-executables',nargs=2,default=[])
    args=parser.parse_args()
    if args.action == 'record':
        rows=inventory(args.directory,uid=os.geteuid(),gid=os.getegid())
        p=args.directory/MANIFEST
        with p.open('x') as f: json.dump(rows,f,sort_keys=True)
        p.chmod(0o600)
        return
    require(os.geteuid()==0,'root required for actual rollback preflight')
    value=plan(args.directory,executable_pins=args.expected_executables)
    check_nft(value,args.nft)
    value.pop('batch')
    print(json.dumps(dict(result='ROLLBACK_PREFLIGHT_PASS',mutated=False,**value),sort_keys=True))

if __name__ == '__main__':
    try: main()
    except Exception as error:
        raise SystemExit('rollback preflight refused: '+str(error))
