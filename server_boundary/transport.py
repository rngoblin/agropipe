"""Hermetic transport that preserves a real serialized byte boundary."""
from __future__ import annotations

from typing import Protocol


class ByteService(Protocol):
    def handle(self, serialized: bytes) -> bytes: ...


class SerializedInProcessTransport:
    def __init__(self, service: ByteService):
        self.service = service
        self.last_request: bytes | None = None
        self.last_response: bytes | None = None

    def send(self, serialized: bytes) -> bytes:
        if not isinstance(serialized, bytes):
            raise TypeError("transport accepts serialized bytes only")
        self.last_request = bytes(serialized)
        response = self.service.handle(bytes(serialized))
        if not isinstance(response, bytes):
            raise TypeError("service must return serialized bytes")
        self.last_response = bytes(response)
        return bytes(response)
