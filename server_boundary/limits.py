"""Fail closed transport and execution limits derived from current inputs."""
from __future__ import annotations

from dataclasses import dataclass

from .contracts import RemoteLLMJobV1
from .errors import ProtocolError


KIB = 1024
MIB = 1024 * KIB


@dataclass(frozen=True)
class BoundaryLimits:
    max_request_bytes: int = 12 * MIB
    max_response_bytes: int = 4 * MIB
    max_images: int = 12
    max_single_image_bytes: int = 512 * KIB
    max_image_width: int = 4096
    max_image_height: int = 4096
    max_image_pixels: int = 16_000_000
    max_image_decoded_bytes: int = 64 * MIB
    max_text_artifact_bytes: int = 256 * KIB
    max_provider_timeout_seconds: float = 120.0
    execution_timeout_seconds: float = 135.0
    max_concurrent_jobs: int = 2
    max_pending_jobs: int = 4

    def __post_init__(self):
        values = (
            self.max_request_bytes,
            self.max_response_bytes,
            self.max_images,
            self.max_single_image_bytes,
            self.max_image_width,
            self.max_image_height,
            self.max_image_pixels,
            self.max_image_decoded_bytes,
            self.max_text_artifact_bytes,
            self.max_provider_timeout_seconds,
            self.execution_timeout_seconds,
            self.max_concurrent_jobs,
        )
        if any(value <= 0 for value in values) or self.max_pending_jobs < 0:
            raise ValueError("boundary limits must be positive")
        if self.execution_timeout_seconds <= self.max_provider_timeout_seconds:
            raise ValueError("execution timeout must exceed provider timeout")

    def validate_request_bytes(self, serialized: bytes) -> None:
        if len(serialized) > self.max_request_bytes:
            raise ProtocolError("serialized request exceeds the configured limit")

    def validate_response_bytes(self, serialized: bytes) -> None:
        if len(serialized) > self.max_response_bytes:
            raise ProtocolError("serialized response exceeds the configured limit")

    def validate_job(self, job: RemoteLLMJobV1) -> None:
        if len(job.ordered_media) > self.max_images:
            raise ProtocolError("remote job contains too many images")
        for media in job.ordered_media:
            if media.size_bytes > self.max_single_image_bytes:
                raise ProtocolError("remote job image exceeds the configured limit")
            maximum_encoded = ((self.max_single_image_bytes + 2) // 3) * 4
            if len(media.content_base64) > maximum_encoded:
                raise ProtocolError("encoded image exceeds the configured limit")
            if media.width > self.max_image_width or media.height > self.max_image_height:
                raise ProtocolError("remote job image dimensions exceed the configured limit")
            if media.decoded_pixels > self.max_image_pixels:
                raise ProtocolError("remote job image pixel count exceeds the configured limit")
            if media.decoded_memory_bytes > self.max_image_decoded_bytes:
                raise ProtocolError("remote job image decode estimate exceeds the configured limit")
        for artifact in job.input_artifacts:
            if artifact.size_bytes > self.max_text_artifact_bytes:
                raise ProtocolError("remote text artifact exceeds the configured limit")
            maximum_encoded = ((self.max_text_artifact_bytes + 2) // 3) * 4
            if len(artifact.content_base64) > maximum_encoded:
                raise ProtocolError("encoded text artifact exceeds the configured limit")
        if job.generation.timeout_seconds > self.max_provider_timeout_seconds:
            raise ProtocolError("provider timeout exceeds Server B policy")
