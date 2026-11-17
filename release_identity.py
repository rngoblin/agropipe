"""Read startup identity from existing release metadata; no writes or overrides."""
import hashlib
import json
from pathlib import Path
import re
import subprocess


def startup_release_sha(root):
    root = Path(root).resolve()
    manifest = root / 'release-manifest.json'
    if manifest.exists() or manifest.is_symlink():
        try:
            if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 65536:
                return 'unknown'
            value = json.loads(manifest.read_bytes())
            commit = value['commit_sha']
            requirements = root / 'requirements-server-b.txt'
            if (value.get('schema') != 'agro.server-b.release/v1.0'
                    or not isinstance(commit, str) or not re.fullmatch(r'[0-9a-f]{40}', commit)
                    or root.name != commit or value.get('release_id') != 'git-' + commit[:12]
                    or not re.fullmatch(r'sha256:[0-9a-f]{64}', value.get('archive_sha256', ''))
                    or value.get('requirements_profile') != requirements.name
                    or requirements.is_symlink()
                    or value.get('requirements_sha256') != 'sha256:' + hashlib.sha256(requirements.read_bytes()).hexdigest()):
                return 'unknown'
            # This is the installer's existing metadata, not a new approval or signature.
            return commit
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return 'unknown'
    try:
        def git(*args):
            return subprocess.run(['git', *args], cwd=root, text=True, capture_output=True,
                                  check=True, timeout=5).stdout.strip()
        # Never inherit an unrelated parent checkout's identity for an unpacked archive.
        if Path(git('rev-parse', '--show-toplevel')).resolve() != root:
            return 'unknown'
        value = git('rev-parse', 'HEAD')
        return value if re.fullmatch(r'[0-9a-f]{40}', value) else 'unknown'
    except (OSError, subprocess.SubprocessError):
        return 'unknown'


def verified_archive_release(root, archive_path):
    """Verify tracked archive members before accepting a no-Git workflow release.

    Native installer manifest pins archive SHA; no generated Git metadata or
    caller-provided commit override. Mutable geo_cache matches the Git exception.
    """
    import tarfile
    root = Path(root).resolve()
    commit = startup_release_sha(root)
    if commit == 'unknown':
        raise ValueError('installed release identity is invalid')
    archive = Path(archive_path)
    if not archive.is_absolute() or archive.is_symlink() or not archive.is_file():
        raise ValueError('verified release archive is required')
    manifest = json.loads((root / 'release-manifest.json').read_bytes())
    if 'sha256:' + hashlib.sha256(archive.read_bytes()).hexdigest() != manifest['archive_sha256']:
        raise ValueError('release archive hash mismatch')
    seen = set()
    with tarfile.open(archive, 'r:gz') as source:
        for member in source.getmembers():
            parts = Path(member.name).parts
            if not parts or parts[0] != 'agropipe-server-b' or '..' in parts or member.name.startswith('/'):
                raise ValueError('unsafe release archive member')
            if member.isdir():
                continue
            if not member.isfile() or len(parts)<2 or member.name in seen:
                raise ValueError('unsupported release archive member')
            seen.add(member.name)
            relative = Path(*parts[1:])
            installed = root / relative
            if any(p.is_symlink() for p in [installed, *installed.parents] if p != root.parent):
                raise ValueError('release source symlink')
            if relative.as_posix() == 'geo_cache.json':
                continue
            raw = source.extractfile(member)
            if raw is None or not installed.is_file() or hashlib.sha256(raw.read()).digest() != hashlib.sha256(installed.read_bytes()).digest():
                raise ValueError('installed application source differs from release archive')
    if 'agropipe-server-b/owner_test_e2e.py' not in seen or 'agropipe-server-b/bot.py' not in seen:
        raise ValueError('release archive missing application entrypoints')
    return commit
