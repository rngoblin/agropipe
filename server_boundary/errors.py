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
