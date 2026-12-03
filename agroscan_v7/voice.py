"""Use the existing faster-whisper runner with verified local files and bounded audio."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from audio_safety import AudioLimits, AudioSafetyError, _bounded_process, canonicalize_audio

from .privacy import minimize_text
from .store import Conflict


FILES = frozenset(("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"))
MAX_BYTES = 5_000_000
LIMITS = AudioLimits(max_source_bytes=MAX_BYTES, max_duration_seconds=90)
ROOT = Path(__file__).resolve().parents[1]


class LocalVoice:
    def __init__(self, model_dir, files):
        self.model = Path(model_dir)
        try:
            if (not self.model.is_absolute() or not self.model.is_dir()
                    or any(p.is_symlink() for p in (self.model, *self.model.parents))
                    or self.model.stat().st_mode & 0o022 or not isinstance(files, dict)
                    or set(files) != FILES):
                raise ValueError()
            for name in sorted(FILES):
                path = self.model / name
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as file:
                    info = os.fstat(file.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
                        raise ValueError()
                    if hashlib.file_digest(file, "sha256").hexdigest() != files[name]:
                        raise ValueError()
        except (OSError, ValueError, TypeError):
            raise Conflict("voice_model_artifact_mismatch") from None

    @classmethod
    def from_file(cls, path):
        from .private_files import private_read
        from .provider import strict_json

        try:
            config = strict_json(private_read(path, 4096))
            if set(config) != {"schema", "model_dir", "sha256"} or config["schema"] != "agro.v7.voice/v1":
                raise ValueError()
            return cls(config["model_dir"], config["sha256"])
        except (OSError, ValueError, TypeError, KeyError):
            raise Conflict("voice_configuration_invalid") from None

    def __call__(self, audio, mime):
        try:
            suffix, formats = next(
                (ext, mimes) for ext, mimes, matches in (
                    (".ogg", ("audio/ogg", "audio/opus", "application/ogg"), audio.startswith(b"OggS")),
                    (".mp3", ("audio/mpeg",), audio.startswith(b"ID3") or
                     (len(audio) >= 2 and audio[0] == 255 and audio[1] & 224 == 224)),
                    (".m4a", ("audio/mp4", "audio/x-m4a"), audio[4:8] == b"ftyp"),
                    (".wav", ("audio/wav", "audio/x-wav"), audio.startswith(b"RIFF") and audio[8:12] == b"WAVE"),
                ) if matches
            )
            if mime not in formats or not 1 <= len(audio) <= MAX_BYTES:
                raise ValueError()
            with tempfile.TemporaryDirectory(prefix="agroscan-voice-") as directory:
                source = Path(directory) / ("source" + suffix)
                source.write_bytes(audio)
                canonical = Path(directory) / "speech.mp3"
                canonicalize_audio(source, canonical, LIMITS)
                output, _ = _bounded_process(
                    [sys.executable, "-m", "agroscan_v7.voice", str(canonical), str(self.model)],
                    timeout_seconds=90, max_output_bytes=24_000, env={
                        "PATH": os.environ.get("PATH", os.defpath), "PYTHONPATH": str(ROOT),
                        "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1", "OMP_NUM_THREADS": "2",
                    },
                )
                text = json.loads(output)
            if not isinstance(text, str) or not text.strip() or len(text) > 4000:
                raise ValueError()
            return minimize_text(re.sub(r"\s+", " ", text)).strip()
        except (AudioSafetyError, OSError, StopIteration, ValueError, TypeError, AttributeError):
            raise Conflict("voice_unusable") from None


if __name__ == "__main__":
    from transcribe import transcribe

    print(json.dumps(transcribe(Path(sys.argv[1]), model_path=Path(sys.argv[2]), cpu_threads=2)))
