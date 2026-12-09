"""Bounded local audio preflight and canonicalization."""
from __future__ import annotations

import json
import math
import os
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AudioLimits:
    max_source_bytes: int = 20 * 1024 * 1024
    max_duration_seconds: float = 10 * 60
    max_channels: int = 2
    max_sample_rate: int = 48_000
    probe_timeout_seconds: float = 10.0
    transcode_timeout_seconds: float = 45.0
    max_diagnostic_bytes: int = 16 * 1024

    def __post_init__(self):
        if any(value <= 0 for value in (
            self.max_source_bytes,
            self.max_duration_seconds,
            self.max_channels,
            self.max_sample_rate,
            self.probe_timeout_seconds,
            self.transcode_timeout_seconds,
            self.max_diagnostic_bytes,
        )):
            raise ValueError("audio limits must be positive")


DEFAULT_AUDIO_LIMITS = AudioLimits()


class AudioSafetyError(RuntimeError):
    pass


def _bounded_process(
    command: list[str],
    *,
    timeout_seconds: float,
    max_output_bytes: int,
    env: dict[str, str] | None = None,
) -> tuple[bytes, bytes]:
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
            env=env,
        )
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                process.kill()
            process.wait()
            raise AudioSafetyError("audio subprocess exceeded its hard timeout") from exc
        stdout.seek(0)
        stderr.seek(0)
        output = stdout.read(max_output_bytes + 1)
        diagnostic = stderr.read(max_output_bytes + 1)
        if len(output) > max_output_bytes or len(diagnostic) > max_output_bytes:
            raise AudioSafetyError("audio subprocess diagnostic output exceeded its limit")
        if process.returncode != 0:
            raise AudioSafetyError("audio subprocess rejected malformed media")
        return output, diagnostic


def probe_audio(
    path: Path | str,
    limits: AudioLimits = DEFAULT_AUDIO_LIMITS,
) -> dict[str, float | int]:
    source = Path(path)
    if source.is_symlink() or not source.is_file():
        raise AudioSafetyError("audio source must be a regular non-symlink file")
    try:
        size = source.stat().st_size
    except OSError as exc:
        raise AudioSafetyError("audio source cannot be inspected") from exc
    if size <= 0 or size > limits.max_source_bytes:
        raise AudioSafetyError("audio source byte size is outside policy")
    output, _ = _bounded_process(
        [
            "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", "a:0",
            "-show_entries", "stream=channels,sample_rate:format=duration",
            "-of", "json", str(source),
        ],
        timeout_seconds=limits.probe_timeout_seconds,
        max_output_bytes=limits.max_diagnostic_bytes,
    )
    try:
        payload = json.loads(output.decode("utf-8"))
        stream = payload["streams"][0]
        duration = float(payload["format"]["duration"])
        channels = int(stream["channels"])
        sample_rate = int(stream["sample_rate"])
    except (UnicodeDecodeError, ValueError, TypeError, KeyError, IndexError, json.JSONDecodeError) as exc:
        raise AudioSafetyError("audio probe returned incomplete metadata") from exc
    if not math.isfinite(duration) or duration <= 0 or duration > limits.max_duration_seconds:
        raise AudioSafetyError("audio duration is outside policy")
    if channels <= 0 or channels > limits.max_channels:
        raise AudioSafetyError("audio channel count is outside policy")
    if sample_rate <= 0 or sample_rate > limits.max_sample_rate:
        raise AudioSafetyError("audio sample rate is outside policy")
    return {
        "source_bytes": size,
        "duration_seconds": duration,
        "channels": channels,
        "sample_rate": sample_rate,
    }


def canonicalize_audio(
    source: Path | str,
    target: Path | str,
    limits: AudioLimits = DEFAULT_AUDIO_LIMITS,
) -> None:
    source_path = Path(source)
    target_path = Path(target)
    probe_audio(source_path, limits)
    _bounded_process(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-protocol_whitelist", "file", "-i", str(source_path), "-map_metadata", "-1", "-vn",
            "-ac", "1", "-ar", "16000", "-codec:a", "libmp3lame",
            "-b:a", "64k", "-f", "mp3", str(target_path),
        ],
        timeout_seconds=limits.transcode_timeout_seconds,
        max_output_bytes=limits.max_diagnostic_bytes,
    )
    probe_audio(target_path, limits)
