import hashlib,json,subprocess
from types import SimpleNamespace
import pytest
from release_identity import startup_release_sha
COMMIT='a'*40
@pytest.fixture
def release(tmp_path):
    p=tmp_path/COMMIT;p.mkdir();req=p/'requirements-server-b.txt';req.write_text('synthetic requirement')
    v={'schema':'agro.server-b.release/v1.0','commit_sha':COMMIT,'release_id':'git-'+COMMIT[:12],
       'archive_sha256':'sha256:'+'b'*64,'requirements_profile':req.name,
       'requirements_sha256':'sha256:'+hashlib.sha256(req.read_bytes()).hexdigest()}
    (p/'release-manifest.json').write_text(json.dumps(v));return p

def test_archive_manifest_without_git(release,monkeypatch):
    monkeypatch.setattr(subprocess,'run',lambda *a,**k:pytest.fail('must not call git'))
    before={p.name:p.read_bytes() for p in release.iterdir()}
    assert startup_release_sha(release)==COMMIT
    assert before=={p.name:p.read_bytes() for p in release.iterdir()}

@pytest.mark.parametrize('field,value',[('commit_sha','c'*40),('commit_sha',123),('schema','wrong'),('release_id','wrong'),('archive_sha256','unverified'),('requirements_sha256','sha256:'+'c'*64),('requirements_profile','../../secret')])
def test_malformed_identity_fails_closed(release,field,value):
    p=release/'release-manifest.json';v=json.loads(p.read_bytes());v[field]=value;p.write_text(json.dumps(v))
    assert startup_release_sha(release)=='unknown'

@pytest.mark.parametrize('failure',['symlink','invalid_json','oversize','missing_requirements','changed_requirements'])
def test_missing_or_invalid_evidence(release,tmp_path,failure):
    p=release/'release-manifest.json'
    if failure=='symlink':
        other=tmp_path/'metadata';p.rename(other);p.symlink_to(other)
    elif failure=='invalid_json':p.write_text('[]')
    elif failure=='oversize':p.write_text(' '*65537)
    elif failure=='missing_requirements':(release/'requirements-server-b.txt').unlink()
    else:(release/'requirements-server-b.txt').write_text('changed')
    assert startup_release_sha(release)=='unknown'

def test_git_checkout_retained(tmp_path,monkeypatch):
    def run(args,**kw):return SimpleNamespace(stdout=str(tmp_path) if '--show-toplevel' in args else COMMIT)
    monkeypatch.setattr(subprocess,'run',run)
    assert startup_release_sha(tmp_path)==COMMIT

def test_parent_git_identity_rejected(tmp_path,monkeypatch):
    monkeypatch.setattr(subprocess,'run',lambda *a,**k:SimpleNamespace(stdout=str(tmp_path.parent)))
    assert startup_release_sha(tmp_path)=='unknown'

def test_missing_git_remains_unknown(tmp_path,monkeypatch):
    def missing(*a,**k):raise FileNotFoundError()
    monkeypatch.setattr(subprocess,'run',missing)
    assert startup_release_sha(tmp_path)=='unknown'

@pytest.fixture
def installed_archive(release,tmp_path):
    import tarfile
    (release/'bot.py').write_text('synthetic bot')
    (release/'owner_test_e2e.py').write_text('synthetic workflow')
    archive=tmp_path/'release.tar.gz'
    with tarfile.open(archive,'w:gz') as tf:
        for name in ['requirements-server-b.txt','bot.py','owner_test_e2e.py']:
            tf.add(release/name,arcname='agropipe-server-b/'+name)
    p=release/'release-manifest.json';v=json.loads(p.read_bytes())
    v['archive_sha256']='sha256:'+hashlib.sha256(archive.read_bytes()).hexdigest()
    p.write_text(json.dumps(v));return release,archive


def test_workflow_archive_identity_no_git(installed_archive,monkeypatch):
    import owner_test_e2e as e
    root,archive=installed_archive
    monkeypatch.setattr(e,'REPOSITORY_ROOT',root)
    monkeypatch.setenv('AGROPIPE_A_RELEASE_ARCHIVE',str(archive))
    monkeypatch.setattr(subprocess,'run',lambda *a,**kw:pytest.fail('archive release must not invoke git'))
    assert e._release_head()==COMMIT


@pytest.mark.parametrize('damage',['source','archive','missing_archive','symlink_source'])
def test_workflow_archive_integrity_fails_closed(installed_archive,monkeypatch,damage):
    import owner_test_e2e as e
    root,archive=installed_archive
    monkeypatch.setattr(e,'REPOSITORY_ROOT',root)
    monkeypatch.setenv('AGROPIPE_A_RELEASE_ARCHIVE',str(archive))
    if damage=='source':(root/'bot.py').write_text('changed')
    elif damage=='archive':archive.write_bytes(b'changed')
    elif damage=='missing_archive':monkeypatch.delenv('AGROPIPE_A_RELEASE_ARCHIVE')
    else:
        p=root/'bot.py';p.unlink();p.symlink_to(root/'owner_test_e2e.py')
    with pytest.raises(e.OwnerTestE2EError,match='verification failed'):e._release_head()
