"""AES-256-GCM envelopes; key bytes come only from protected credential files."""
import base64
import json
import os
import re
import stat
import struct
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from .security import canonical_json_bytes

VERSION = 'agro.reasoning-ciphertext/v1'

class EncryptionError(ValueError):
    """Sanitized failure: never attach plaintext, key bytes or parser errors."""

class ReasoningKeys:
    def __init__(self, directory=None, active=None):
        self.directory = Path(directory or os.environ.get('CREDENTIALS_DIRECTORY', '/run/credentials/agropipe-server-b-anthropic-test.service'))
        self.active = active or os.environ.get('AGROPIPE_REASONING_KEY_ID', '')

    @staticmethod
    def _systemd_context(directory, ds, *, expected_unit='agropipe-server-b-anthropic-test.service'):
        # Extended modes are accepted only at this root-managed service mount,
        # never for arbitrary explicit key directories or an env-only claim.
        # Trusted Python test code may supply an identity; read() never does.
        # No constructor, environment or configuration override exists.
        unit = expected_unit
        if (str(directory) != '/run/credentials/' + unit or
                os.environ.get('CREDENTIALS_DIRECTORY') != str(directory)):
            raise ValueError()
        groups = Path('/proc/self/cgroup').read_text().splitlines()
        if not any(line.split(':', 2)[-1].rstrip('/').split('/')[-1] == unit for line in groups):
            raise ValueError()
        matches = []
        for line in Path('/proc/self/mountinfo').read_text().splitlines():
            fields = line.split(); sep = fields.index('-')
            if fields[4] == str(directory):
                matches.append((fields, sep))
        if len(matches) != 1:raise ValueError()
        fields, sep = matches[0]
        if (fields[sep + 1] not in ('tmpfs', 'ramfs') or
                not {'ro', 'nosuid', 'nodev', 'noexec'} <= set(fields[5].split(',')) or
                fields[2] != f'{os.major(ds.st_dev)}:{os.minor(ds.st_dev)}'):
            raise ValueError()

    @staticmethod
    def _systemd_acl(fd, info, permission):
        # Linux mode group bits reflect ACL_MASK, not ACL_GROUP_OBJ.
        # Accept exactly root + current service UID; no group/other access.
        if info.st_uid != 0 or info.st_gid != 0 or os.geteuid() == 0:
            raise ValueError()
        raw = os.getxattr(fd, 'system.posix_acl_access')
        if len(raw) != 44 or struct.unpack_from('<I', raw)[0] != 2:
            raise ValueError()
        entries = [struct.unpack_from('<HHI', raw, i) for i in range(4, len(raw), 8)]
        undefined = 0xffffffff
        expected = [(1, permission, undefined), (2, permission, os.geteuid()),
                    (4, 0, undefined), (16, permission, undefined), (32, 0, undefined)]
        if sorted(entries) != sorted(expected):raise ValueError()

    def read(self, key_id):
        try:
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', key_id):raise ValueError()
            directory = self.directory
            if not directory.is_absolute() or directory.resolve() != directory:raise ValueError()
            dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                ds = os.fstat(dfd); mode = stat.S_IMODE(ds.st_mode)
                if mode == 0o550:
                    self._systemd_context(directory, ds)
                    self._systemd_acl(dfd, ds, 5)
                elif ds.st_uid not in (0, os.geteuid()) or mode not in (0o700, 0o500):
                    raise ValueError()
                fd = os.open('reasoning-' + key_id, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
                try:
                    info = os.fstat(fd); mode = stat.S_IMODE(info.st_mode)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:raise ValueError()
                    if mode == 0o440:
                        self._systemd_context(directory, ds)
                        self._systemd_acl(fd, info, 4)
                    elif info.st_uid not in (0, os.geteuid()) or mode not in (0o600, 0o400):
                        raise ValueError()
                    key = os.read(fd, 33)
                    if len(key) != 32:raise ValueError()
                    return key
                finally:os.close(fd)
            finally:os.close(dfd)
        except Exception:
            raise EncryptionError('reasoning_key_unavailable') from None

    def check(self):
        self.read(self.active)
        return {'ready': True, 'key_id': self.active, 'envelope': VERSION}

    def encrypt(self, plaintext, aad):
        try:
            nonce = os.urandom(12)
            context = {**aad, 'envelope_version': VERSION, 'key_id': self.active}
            ciphertext = AESGCM(self.read(self.active)).encrypt(nonce, plaintext, canonical_json_bytes(context))
            return canonical_json_bytes({'version': VERSION, 'key_id': self.active,
                'aad': context, 'nonce': base64.b64encode(nonce).decode(),
                'ciphertext': base64.b64encode(ciphertext).decode()})
        except Exception:
            raise EncryptionError('reasoning_encryption_failed') from None

    def decrypt(self, serialized, aad):
        try:
            envelope = json.loads(serialized)
            if envelope['version'] != VERSION:raise ValueError()
            context = {**aad, 'envelope_version': VERSION, 'key_id': envelope['key_id']}
            if envelope['aad'] != context:raise ValueError()
            nonce = base64.b64decode(envelope['nonce'], validate=True)
            if len(nonce) != 12:raise ValueError()
            return AESGCM(self.read(envelope['key_id'])).decrypt(nonce,
                base64.b64decode(envelope['ciphertext'], validate=True), canonical_json_bytes(context))
        except Exception:
            raise EncryptionError('reasoning_authentication_failed') from None
