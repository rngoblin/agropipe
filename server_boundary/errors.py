"""Normalized errors at the A and B application boundary."""


class BoundaryError(RuntimeError):
    """Base class for a fail closed protocol rejection."""


class ProtocolError(BoundaryError):
    """Wire shape, version, state or expiry is unsupported."""


class AuthenticationError(BoundaryError):
    """The sender cannot be authenticated."""


class IntegrityError(BoundaryError):
    """Authenticated content does not match its declared hashes."""


class PrivacyError(BoundaryError):
    """Content is not safe to cross from A to B."""


class CorrelationError(BoundaryError):
    """A result does not belong to the current local request revision."""


class CapacityError(BoundaryError):
    """The bounded Server B worker capacity is currently exhausted."""


class IdempotencyConflict(IntegrityError):
    """An idempotency identity was reused for different content."""


class ReplayRejected(IntegrityError):
    """A nonce was reused with different authenticated envelope bytes."""


class ReplayAmbiguous(ProtocolError):
    """A nonce was seen but no durable acceptance can be proven."""


class UnknownRemoteJob(ProtocolError):
    """Server B has no durable record for the requested opaque job."""


class RemoteJobPending(ProtocolError):
    """A durable job exists but has no result that is safe to return."""

    def __init__(self, state: str):
        super().__init__(f"remote job has no durable result in state {state}")
        self.state = state


class NetworkTransportError(BoundaryError):
    """Base class for bounded A to B network transport failures."""


class NetworkTimeoutError(NetworkTransportError):
    """Connect, response or B execution exceeded its configured deadline."""


class NetworkAuthenticationError(NetworkTransportError):
    """TLS peer or application authentication failed."""


class RemoteServiceError(NetworkTransportError):
    """Server B returned a normalized transport failure."""

    def __init__(self, status_code: int, category: str):
        super().__init__(f"Server B returned HTTP {status_code}: {category}")
        self.status_code = status_code
        self.category = category


class MalformedNetworkResponse(NetworkTransportError):
    """The HTTP response was incomplete or violated the transport contract."""
