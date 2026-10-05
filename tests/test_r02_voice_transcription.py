"""Voice completeness on synthetic, committed intake cases; no external APIs."""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

import intake
import media_retention
import owner_test_e2e
import owner_workflow_state
import transcribe
import voice_transcription as voice
from intake_case_builder import solid_jpeg
from llm_execution import LLMExecutor, MockLLMProvider
from llm_execution.contracts import ExecutionStatus
from llm_execution.stages import build_request, hydrate_request, assert_request_fresh, StaleCaseRevision
from state_atomicity import sha256_file, atomic_write_json
from test_owner_test_e2e import OPERATOR, OWNER, RELEASE, _configuration, _trust


pytestmark = pytest.mark.integration

FAKE_IDENTITY = {"engine": "synthetic-local", "engine_version": "1",
                 "model": "test-model", "adapter_version": "test/v1"}


@pytest.fixture(autouse=True)
def fake_engine_identity(monkeypatch):
    monkeypatch.setattr(transcribe, "transcriber_identity", lambda: dict(FAKE_IDENTITY))


@pytest.fixture(scope="module")
def audio_bytes(tmp_path_factory):
    target = tmp_path_factory.mktemp("r02-audio") / "synthetic.mp3"
    subprocess.run([
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=0.15",
        "-ac", "1", "-ar", "16000", "-codec:a", "libmp3lame", str(target),
    ], check=True, timeout=15)
    return target.read_bytes()


def _case(tmp_path, audio_bytes, count=2):
    root = tmp_path / "cases"
    root.mkdir(parents=True)
    with patch.object(intake, "CASES_DIR", root), patch.object(
        intake, "next_case_id", lambda: "2026-10-06_001"
    ), patch.object(intake, "_ensure_mp3", lambda src, dst: dst.write_bytes(src.read_bytes())):
        intake.ensure_intake_session(str(OWNER))
        intake.save_photo(str(OWNER), solid_jpeg((16, 16), (12, 34, 56)), "jpg")
        for i in range(count):
            intake.save_voice_raw(str(OWNER), audio_bytes + f"R02_RAW_{i + 1:02d}".encode(), "mp3")
        meta = intake.load_meta(str(OWNER))
        meta.update({"photos": 1, "voice": count})
        intake.save_meta(str(OWNER), meta)
        case_id, _ = asyncio.run(intake.assemble_case(str(OWNER), meta))
    case = root / case_id
    (case / "intake.md").write_text(
        f"max_user_id: {OWNER}\nкультура: кукуруза\nдата съёмки: 2026-10-06\n"
    )
    return case


def _workflow(tmp_path, monkeypatch, case):
    config, _ = _configuration(tmp_path)
    _trust(monkeypatch, case.parent)
    owner_workflow_state.initialize(case, policy_version="owner-bound-test-auto/v1.0", release=RELEASE)
    calls = []
    def run(case_id, operator, config_path):
        request = build_request("extraction", case)
        calls.append(hydrate_request(request, case))
        return {"case_id": case_id}
    monkeypatch.setattr(owner_test_e2e, "run", run)
    return config, calls


def _process(case, config):
    return owner_test_e2e.process_automated(
        case.name, OPERATOR, policy_version="owner-bound-test-auto/v1.0", config_path=config,
    )


def test_v1_no_voice_workflow_is_unchanged(tmp_path, monkeypatch, audio_bytes):
    case = _case(tmp_path, audio_bytes, 0)
    config, calls = _workflow(tmp_path, monkeypatch, case)
    monkeypatch.setattr(transcribe, "transcribe", lambda path: pytest.fail("no audio to transcribe"))
    _process(case, config)
    assert len(calls) == 1
    assert [a.role for a in calls[0].artifacts] == ["intake"]


@pytest.mark.parametrize("count", [1, 2])
def test_v2_v3_autonomous_workflow_transcribes_every_voice(tmp_path, monkeypatch, audio_bytes, count):
    case = _case(tmp_path, audio_bytes, count)
    config, calls = _workflow(tmp_path, monkeypatch, case)
    local_calls = []
    def local(path):
        local_calls.append(path.name)
        return ["Междурядья сухие.", "На нижних листьях пятна."][len(local_calls) - 1]
    monkeypatch.setattr(transcribe, "transcribe", local)
    _process(case, config)
    assert local_calls == ["voice.mp3", "voice_2.mp3"][:count]
    transcript = next(a.content.decode() for a in calls[0].artifacts if a.role == "transcript")
    assert "Междурядья сухие." in transcript
    if count == 2:
        assert transcript.index("Междурядья сухие.") < transcript.index("На нижних листьях пятна.")


def test_v4_partial_legacy_transcript_cannot_authorize_extraction(tmp_path, audio_bytes):
    case = _case(tmp_path, audio_bytes)
    (case / "voice.txt").write_text("Только первое сообщение.")
    with pytest.raises(Exception, match="(?i)voice|transcript"):
        build_request("extraction", case)


def test_v5_transcription_failure_blocks_before_extraction(tmp_path, monkeypatch, audio_bytes):
    case = _case(tmp_path, audio_bytes)
    config, calls = _workflow(tmp_path, monkeypatch, case)
    def fail(path):
        raise RuntimeError("synthetic transcription failure")
    monkeypatch.setattr(transcribe, "transcribe", fail)
    with pytest.raises(Exception, match="(?i)voice|transcript"):
        _process(case, config)
    assert calls == []
    assert owner_workflow_state.load(case)["status"] == "BLOCKED"


def test_authoritative_voice_positions_preserve_receive_order_above_nine(tmp_path, audio_bytes):
    case = _case(tmp_path, audio_bytes, 12)
    rows = sorted(
        (r for r in media_retention.load_media_provenance(case)["items"] if r["kind"] == "voice"),
        key=lambda r: r["position"],
    )
    for order, row in enumerate(rows, 1):
        assert (case / row["working_path"]).read_bytes().endswith(f"R02_RAW_{order:02d}".encode())


def _ensure(case, callback=lambda path: "Междурядья сухие.", identity=None):
    return voice.ensure_transcripts(case, transcriber=callback, identity=identity or FAKE_IDENTITY)


def _manifest(case):
    return json.loads((case / voice.DIRECTORY / "manifest.json").read_text())


@pytest.mark.parametrize("mode", ["failed", "no_speech", "corrupt_audio"])
def test_v4_v6_v7_second_voice_failure_never_publishes_partial_input(tmp_path, monkeypatch, audio_bytes, mode):
    case = _case(tmp_path, audio_bytes)
    config, calls = _workflow(tmp_path, monkeypatch, case)
    def local(path):
        if path.name == "voice.mp3":
            return "Междурядья сухие."
        if mode == "no_speech":
            return " \n "
        if mode == "corrupt_audio":
            from audio_safety import probe_audio
            corrupt = tmp_path / "corrupt.mp3"
            corrupt.write_bytes(b"not audio")
            probe_audio(corrupt)
        raise RuntimeError("sensitive decoder diagnostic must not be persisted")
    monkeypatch.setattr(transcribe, "transcribe", local)
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match="EXTRACTION blocked"):
        _process(case, config)
    assert calls == []
    manifest = _manifest(case)
    assert manifest["status"] == "BLOCKED"
    assert [row["status"] for row in manifest["entries"]] == [
        "SUCCESS", "NO_SPEECH" if mode == "no_speech" else "FAILED",
    ]
    assert owner_workflow_state.load(case)["status"] == "BLOCKED"
    assert "sensitive decoder" not in json.dumps(manifest)
    with pytest.raises(voice.VoiceTranscriptionError):
        build_request("extraction", case)


def test_v8_restart_reuses_completed_items_after_partial_crash(tmp_path, audio_bytes):
    case = _case(tmp_path, audio_bytes)
    calls = []
    def crash(path):
        calls.append(path.name)
        if path.name == "voice_2.mp3":
            raise KeyboardInterrupt("simulate process crash")
        return "Междурядья сухие."
    with pytest.raises(KeyboardInterrupt):
        _ensure(case, crash)
    first = _manifest(case)["entries"][0]
    record_path = case / voice.DIRECTORY / (first["key"] + ".json")
    original = record_path.read_bytes()
    with pytest.raises(voice.VoiceTranscriptionError):
        build_request("extraction", case)
    resumed = []
    _ensure(case, lambda path: resumed.append(path.name) or "На нижних листьях пятна.")
    assert resumed == ["voice_2.mp3"]
    before = _manifest(case)
    request = build_request("extraction", case)
    _ensure(case, lambda path: pytest.fail("unnecessary retranscription"))
    assert _manifest(case) == before
    assert record_path.read_bytes() == original
    assert build_request("extraction", case).idempotency_key == request.idempotency_key
    import sys
    subprocess.run([
        sys.executable, "-c",
        "import json,sys; from pathlib import Path; from voice_transcription import ensure_transcripts; "
        "fail=lambda p: (_ for _ in ()).throw(AssertionError('unexpected transcription')); "
        "ensure_transcripts(Path(sys.argv[1]),transcriber=fail,identity=json.loads(sys.argv[2]))",
        str(case), json.dumps(FAKE_IDENTITY),
    ], check=True, timeout=15)
    assert _manifest(case) == before
    assert record_path.read_bytes() == original


@pytest.mark.parametrize("damage", ["missing", "corrupt", "combined", "manifest"])
def test_missing_or_corrupted_transcript_blocks_read_then_repairs_locally(tmp_path, audio_bytes, damage):
    case = _case(tmp_path, audio_bytes)
    _ensure(case)
    request = build_request("extraction", case)
    manifest = _manifest(case)
    entry = case / voice.DIRECTORY / (manifest["entries"][1]["key"] + ".json")
    if damage == "missing":
        entry.unlink()
    elif damage == "corrupt":
        entry.write_text("broken record")
    else:
        target = "combined.txt" if damage == "combined" else "manifest.json"
        (case / voice.DIRECTORY / target).write_text("broken view")
    with pytest.raises(voice.VoiceTranscriptionError):
        hydrate_request(request, case)
    calls = []
    _ensure(case, lambda path: calls.append(path.name) or "Междурядья сухие.")
    assert calls == (["voice_2.mp3"] if damage in {"missing", "corrupt"} else [])
    assert build_request("extraction", case).case_revision == request.case_revision


def test_v9_second_working_audio_changed_invalidates_revision_even_if_text_unchanged(tmp_path, audio_bytes):
    case = _case(tmp_path, audio_bytes)
    _ensure(case)
    old = build_request("extraction", case)
    second = case / "voice_2.mp3"
    second.write_bytes(second.read_bytes() + b"changed second audio")
    with pytest.raises(voice.VoiceTranscriptionError):
        hydrate_request(old, case)
    # Synthetic legitimate new derivative, retaining its immutable original.
    provenance = media_retention.load_media_provenance(case)
    row = next(r for r in provenance["items"] if r["kind"] == "voice" and r["position"] == 2)
    row.update(working_sha256="sha256:" + sha256_file(second), working_size_bytes=second.stat().st_size)
    atomic_write_json(case / "media_provenance.json", provenance)
    intake.refresh_committed_media_invariants(case)
    calls = []
    _ensure(case, lambda path: calls.append(path.name) or "Междурядья сухие.")
    new = build_request("extraction", case)
    assert calls == ["voice_2.mp3"]
    assert new.case_revision != old.case_revision and new.request_id != old.request_id
    assert new.idempotency_key != old.idempotency_key
    with pytest.raises(StaleCaseRevision):
        assert_request_fresh(old, case)
    provider = MockLLMProvider()
    result = LLMExecutor(provider).execute(old, case)
    assert result.status == ExecutionStatus.CANCELLED and provider.calls == 0


def test_added_second_voice_changes_request_and_preserves_first_cache(tmp_path, audio_bytes):
    case = _case(tmp_path, audio_bytes, 1)
    _ensure(case)
    old = build_request("extraction", case)
    with patch.object(intake, "_ensure_mp3", lambda src, dst: dst.write_bytes(src.read_bytes())):
        intake.append_voice_to_case(case, audio_bytes + b"SECOND_ADDED", "mp3")
    intake.refresh_committed_media_invariants(case)
    with pytest.raises(voice.VoiceTranscriptionError):
        hydrate_request(old, case)
    calls = []
    _ensure(case, lambda path: calls.append(path.name) or "На нижних листьях пятна.")
    assert calls == ["voice_2.mp3"]
    assert build_request("extraction", case).case_revision != old.case_revision


def test_v10_transcriber_version_and_second_transcript_invalidate_request(tmp_path, audio_bytes):
    case = _case(tmp_path, audio_bytes)
    _ensure(case)
    old = build_request("extraction", case)
    _ensure(case, lambda path: "Новые пятна." if path.name == "voice_2.mp3" else "Междурядья сухие.",
            identity={**FAKE_IDENTITY, "adapter_version": "test/v2"})
    new = build_request("extraction", case)
    assert new.case_revision != old.case_revision
    assert new.idempotency_key != old.idempotency_key
    with pytest.raises(StaleCaseRevision):
        hydrate_request(old, case)


def test_v11_transcript_crosses_privacy_but_no_audio_or_local_provenance(tmp_path, audio_bytes):
    from server_boundary.server_a import ServerAClient
    from server_boundary.privacy import verify_remote_job_privacy
    from server_boundary.server_b import ServerBService
    case = _case(tmp_path, audio_bytes)
    _ensure(case)
    request = build_request("extraction", case)
    client = ServerAClient(signing_key_id="a-test", signing_secret=b"a" * 32,
                           b_verification_keys={"b-test": b"b" * 32})
    clearance = client.approve_privacy_clearance(request, case, actor="synthetic-operator")
    job = client.create_job(request, case, privacy_clearance_id=clearance.clearance_id)
    artifacts, media = verify_remote_job_privacy(job)
    content = next(data for item, data in zip(job.input_artifacts, artifacts) if item.role == "transcript")
    segments = json.loads(content)["voice_segments"]
    assert [row["order"] for row in segments] == [1, 2]
    assert len(job.ordered_media) == 1 and all(m.media_type == "image/jpeg" for m in job.ordered_media)
    assert all(a.role in {"intake", "transcript"} for a in job.input_artifacts)
    for raw in (case / "voice.mp3").read_bytes(), (case / "voice_2.mp3").read_bytes():
        assert all(raw not in item for item in artifacts + media)
    assert b"R02_RAW" not in content and b"voice_2.mp3" not in content
    assert b"transcriber" not in content and b"sha256" not in content
    b_case = tmp_path / "b-case"
    b_case.mkdir()
    ServerBService._materialize(job, artifacts, media, b_case)
    provider_input = hydrate_request(build_request("extraction", b_case), b_case)
    assert next(a.content for a in provider_input.artifacts if a.role == "transcript") == content
    assert not list(b_case.rglob("*.mp3"))


def test_v12_rebuild_is_deterministic_and_legacy_txt_is_not_overwritten(tmp_path, audio_bytes):
    case = _case(tmp_path, audio_bytes)
    (case / "voice.txt").write_text("Исторический ручной transcript.")
    (case / "voice_2.txt").write_text("Ещё один исторический transcript.")
    before = [(case / name).read_bytes() for name in ("voice.txt", "voice_2.txt")]
    _ensure(case)
    first = build_request("extraction", case)
    manifest = case / voice.DIRECTORY / "manifest.json"
    snapshot = manifest.read_bytes()
    for name in ("voice.mp3", "voice_2.mp3"):
        import os
        os.utime(case / name, (12345, 12345))
    _ensure(case, lambda path: pytest.fail("cache should be reusable"))
    second = build_request("extraction", case)
    assert first.case_revision == second.case_revision and first.idempotency_key == second.idempotency_key
    assert snapshot == manifest.read_bytes()
    assert before == [(case / name).read_bytes() for name in ("voice.txt", "voice_2.txt")]


def test_transcribed_pii_uses_existing_privacy_redaction(tmp_path, audio_bytes):
    import base64
    from server_boundary.server_a import ServerAClient
    case = _case(tmp_path, audio_bytes, 1)
    with (case / "intake.md").open("a") as stream:
        stream.write("отправитель: Иван Петров\n")
    _ensure(case, lambda path: "Иван Петров сообщил о сухих междурядьях.")
    client = ServerAClient(signing_key_id="a-test", signing_secret=b"a" * 32,
                           b_verification_keys={"b-test": b"b" * 32})
    _, bundle = client._bundle_for_request(build_request("extraction", case), case)
    transcript = next(a for a in bundle.input_artifacts if a.role == "transcript")
    text = base64.b64decode(transcript.content_base64).decode()
    assert "Иван Петров" not in text
    assert "сухих междурядьях" in text


def test_unregistered_audio_and_missing_committed_audio_fail_closed(tmp_path, audio_bytes):
    case = _case(tmp_path, audio_bytes)
    _ensure(case)
    (case / "voice_2.mp3").unlink()
    with pytest.raises(voice.VoiceTranscriptionError):
        build_request("extraction", case)
    other = _case(tmp_path / "other", audio_bytes, 0)
    (other / "private_voice.m4a").write_bytes(audio_bytes)
    with pytest.raises(voice.VoiceTranscriptionError):
        build_request("extraction", other)


def test_corrupt_committed_audio_fails_probe_without_calling_transcriber(tmp_path, audio_bytes):
    case = _case(tmp_path, audio_bytes, 1)
    target = case / "voice.mp3"
    target.write_bytes(b"not a decodable audio stream")
    provenance = media_retention.load_media_provenance(case)
    row = next(r for r in provenance["items"] if r["kind"] == "voice")
    row.update(working_sha256="sha256:" + sha256_file(target), working_size_bytes=target.stat().st_size)
    atomic_write_json(case / "media_provenance.json", provenance)
    intake.refresh_committed_media_invariants(case)
    with pytest.raises(voice.VoiceTranscriptionError, match="FAILED"):
        _ensure(case, lambda path: pytest.fail("decoder preflight must reject first"))
    assert _manifest(case)["status"] == "BLOCKED"
    with pytest.raises(voice.VoiceTranscriptionError):
        build_request("extraction", case)


def test_local_adapter_contract_is_offline_cpu_and_consumes_all_segments(tmp_path, monkeypatch, audio_bytes):
    import sys
    from types import SimpleNamespace
    target = tmp_path / "synthetic.mp3"
    target.write_bytes(audio_bytes)
    calls = []
    class Model:
        def __init__(self, model_path, **kwargs):
            calls.append((model_path, kwargs))
        def transcribe(self, path, **kwargs):
            calls.append((path, kwargs))
            return iter([SimpleNamespace(text=" Первая фраза. "), SimpleNamespace(text=" Вторая фраза. ")]), None
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=Model))
    monkeypatch.setattr(transcribe, "_local_model_path", lambda: tmp_path / "existing-weights")
    assert transcribe.transcribe(target) == "Первая фраза. Вторая фраза."
    assert calls[0][1]["local_files_only"] is True
    assert calls[0][1]["device"] == "cpu" and calls[0][1]["compute_type"] == "int8"
    assert calls[1][1] == {"language": "ru", "vad_filter": True}


def test_local_model_resolver_never_downloads(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    calls = []
    def resolve(name, **kwargs):
        calls.append((name, kwargs))
        return str(tmp_path)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", SimpleNamespace(download_model=resolve))
    assert transcribe._local_model_path() == tmp_path
    assert calls == [("medium", {"local_files_only": True})]


def test_no_audio_preserves_legacy_text_only_case(tmp_path, audio_bytes):
    case = _case(tmp_path, audio_bytes, 0)
    (case / "voice.txt").write_text("Исторический текст без аудио.")
    first = build_request("extraction", case)
    assert next(a.relative_path for a in first.input_artifacts if a.role == "transcript") == "voice.txt"
    assert _ensure(case, lambda path: pytest.fail("no audio")) is None
    assert build_request("extraction", case).idempotency_key == first.idempotency_key


def test_unavailable_engine_is_explicitly_blocked_without_download(tmp_path, monkeypatch, audio_bytes):
    case = _case(tmp_path, audio_bytes)
    def unavailable():
        raise RuntimeError("local weights absent")
    monkeypatch.setattr(transcribe, "transcriber_identity", unavailable)
    with pytest.raises(voice.VoiceTranscriptionError, match="no download attempted"):
        voice.ensure_transcripts(case, transcriber=lambda path: pytest.fail("no engine"))
    assert [r["status"] for r in _manifest(case)["entries"]] == ["TRANSCRIBER_UNAVAILABLE"] * 2
    with pytest.raises(voice.VoiceTranscriptionError):
        build_request("extraction", case)


def test_cache_directory_symlink_is_rejected(tmp_path, audio_bytes):
    case = _case(tmp_path, audio_bytes)
    other = tmp_path / "outside"
    other.mkdir()
    (case / voice.DIRECTORY).symlink_to(other, target_is_directory=True)
    with pytest.raises(voice.VoiceTranscriptionError, match="unsafe"):
        _ensure(case)
    assert list(other.iterdir()) == []


def test_crash_before_complete_manifest_reuses_all_successful_records(tmp_path, monkeypatch, audio_bytes):
    case = _case(tmp_path, audio_bytes)
    write = voice.atomic_write_json
    def crash(path, payload, **kwargs):
        if path.name == "manifest.json" and payload.get("status") == "COMPLETE":
            raise KeyboardInterrupt("crash before completeness commit")
        return write(path, payload, **kwargs)
    monkeypatch.setattr(voice, "atomic_write_json", crash)
    with pytest.raises(KeyboardInterrupt):
        _ensure(case)
    with pytest.raises(voice.VoiceTranscriptionError):
        build_request("extraction", case)
    monkeypatch.setattr(voice, "atomic_write_json", write)
    _ensure(case, lambda path: pytest.fail("completed per-audio records must survive"))
    assert _manifest(case)["status"] == "COMPLETE"
    build_request("extraction", case)


def test_policy_upgrade_invalidates_old_proof_before_new_execution(tmp_path, monkeypatch, audio_bytes):
    case = _case(tmp_path, audio_bytes)
    _ensure(case)
    old = build_request("extraction", case)
    monkeypatch.setattr(voice, "POLICY", "complete-local-voice/test-v2")
    with pytest.raises(voice.VoiceTranscriptionError):
        hydrate_request(old, case)
    calls = []
    _ensure(case, lambda path: calls.append(path.name) or "Междурядья сухие.")
    assert calls == ["voice.mp3", "voice_2.mp3"]
    assert build_request("extraction", case).idempotency_key != old.idempotency_key
