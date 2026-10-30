"""AES-256-GCM envelopes; key bytes come only from protected credential files."""
import base64
import json
import os
import re
import stat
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

    def read(self, key_id):
        try:
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', key_id):
                raise ValueError()
            directory = self.directory
            if directory.is_symlink() or not directory.is_absolute():raise ValueError()
            ds = directory.stat()
            if ds.st_uid not in (0, os.geteuid()) or stat.S_IMODE(ds.st_mode) not in (0o700, 0o500):raise ValueError()
            fd = os.open(directory / ('reasoning-' + key_id), os.O_RDONLY | os.O_NOFOLLOW)
            try:
                info = os.fstat(fd)
                # systemd credentials are read-only 0400 in a private 0500 directory.
                if not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid()) or stat.S_IMODE(info.st_mode) not in (0o600, 0o400) or info.st_nlink != 1:raise ValueError()
                key = os.read(fd, 33)
                if len(key) != 32:raise ValueError()
                return key
            finally:os.close(fd)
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
