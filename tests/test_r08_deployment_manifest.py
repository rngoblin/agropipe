"""Authenticated deployment pins are external to the committed source."""
import json
from pathlib import Path

import pytest

from server_boundary import reasoning_only as ro
from test_r08_reasoning_only import env, no_network
from server_boundary.security import canonical_json_bytes

pytestmark = pytest.mark.integration


def test_manifest_required_before_any_case_mutation(env):
    kwargs = dict(env.kwargs)
    kwargs.pop('deployment_manifest', None)
    with pytest.raises((TypeError, ValueError)):
        ro.ReasoningOnlyDriver(**kwargs)
    assert not (env.case / 'r08_reasoning_only').exists()


@pytest.mark.parametrize('change', ['signature', 'release', 'stage', 'scope', 'route',
    'route_digest', 'profile', 'profile_digest', 'driver', 'source', 'signer', 'domain', 'version'])
def test_manifest_tamper_or_signed_wrong_scope_rejected(env, change):
    path = env.kwargs['deployment_manifest']
    record = json.loads(path.read_bytes())
    m = record['material']
    if change == 'signature': record['signature'] = '0' * 64
    else:
        if change == 'release': m['source_release'] = 'f' * 40
        if change == 'stage': m['stage'] = 'extraction'
        if change == 'scope': m['scope'] = 'customer'
        if change == 'route': m['route']['route_id'] = 'different-route'
        if change == 'route_digest': m['route_sha256'] = 'sha256:' + '0' * 64
        if change == 'profile': m['profile_id'] = 'different-profile'
        if change == 'profile_digest': m['reasoning_profile_sha256'] = 'sha256:' + '0' * 64
        if change == 'driver': m['driver_sha256'] = 'sha256:' + '0' * 64
        if change == 'source': m['source_files']['server_boundary/store.py'] = 'sha256:' + '0' * 64
        if change == 'signer': m['signer_key_id'] = 'untrusted'
        if change == 'domain': m['domain'] = 'other-purpose'
        if change == 'version': m['schema_id'] = 'agro.r08-deployment-acceptance/v2'
        record = ro._seal(m, env.kwargs['signing_secret'], domain=ro.DEPLOYMENT_DOMAIN)
    path.write_bytes(canonical_json_bytes(record))
    with pytest.raises(ValueError): env.driver()
    assert not (env.case / 'r08_reasoning_only').exists()


def test_source_bytes_and_stale_expected_release_rejected(env):
    with pytest.raises(ValueError):
        ro.ReasoningOnlyDriver(**{**env.kwargs, 'expected_release': 'c' * 40})
    root = ro._source_root()
    (root / 'server_boundary/store.py').write_bytes(b'changed')
    with pytest.raises(ValueError): env.driver()


def test_manifest_rechecked_before_authorization_job_or_dispatch(env):
    driver = env.driver()
    env.kwargs['deployment_manifest'].unlink()
    for call in [lambda: driver.inspect(at=env.now),
                 lambda: driver.authorize(operator='test', now=env.now, expires_at=env.now),
                 lambda: driver.prepare(now=env.now),
                 lambda: driver.dispatch(None, now=env.now)]:
        with pytest.raises((FileNotFoundError, ValueError)): call()
    assert not (env.case / 'r08_reasoning_only').exists()


def test_new_release_new_route_same_profile_supported(env):
    driver = env.driver()
    assert driver._route() == env.route.binding('reasoning')
    assert env.route.release != '8a9049390ff1482eb6bde2c58e574f458bc3b118'
    assert env.route.route_id != 'r08-cost-route-1'
    assert env.route.execution_profile_id == 'r08-cost-profile-1'
    assert env.route.for_stage('reasoning').execution_profile_sha256 == ro.PROFILE_SHA256


def test_unlisted_source_and_cross_domain_signature_rejected(env):
    path = env.kwargs['deployment_manifest']
    record = json.loads(path.read_bytes())
    path.write_bytes(canonical_json_bytes(ro._seal(record['material'], env.kwargs['signing_secret'])))
    with pytest.raises(ValueError): env.driver()
    path.write_bytes(canonical_json_bytes(record))
    (ro._source_root() / 'injected.py').write_text('raise RuntimeError()')
    with pytest.raises(ValueError): env.driver()
