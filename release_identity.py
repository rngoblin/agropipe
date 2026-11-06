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
