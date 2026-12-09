from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals import live_openai
from evals.evaluator import _materialize, load_suite
from evals.live_openai import (
    LiveCallBudget,
    SMOKE_IMAGE_PATH,
    LiveEvaluationError,
    _BudgetedProvider,
    run_live_evaluation,
)
from llm_execution import build_request
from llm_execution.contracts import ExecutionDisposition, TokenUsage
from llm_execution.openai_provider import OpenAIProvider, OpenAIProviderConfig
from llm_execution.providers import ProviderResponse, ProviderStatus
from llm_execution.stages import hydrate_request
from server_boundary.release import PROTOCOL_VERSIONS


ROOT = Path(__file__).resolve().parent.parent
# R09 replay suite: the historical fixtures/eval suite no longer hard-passes the
# tightened semantic admission, so the current suite lives in fixtures/eval/r09
# (same ten cases and ids). Pricing stays in the parent fixtures/eval directory.
SUITE_PATH = ROOT / "fixtures" / "eval" / "r09"
MODEL = "gpt-5.6-sol"
PRICING_PATH = ROOT / "fixtures" / "eval" / f"openai-{MODEL}-pricing.json"


def _release_manifest(tmp_path: Path, sha: str) -> Path:
    path = tmp_path / "release-manifest.json"
    path.write_text(json.dumps({
        "schema": "agro.server-b.release/v1.0",
        "release_id": "test-release",
        "commit_sha": sha,
        "built_at": "2026-09-09T00:00:00+00:00",
        "archive_sha256": "sha256:" + "a" * 64,
        "requirements_profile": "requirements-server-b.txt",
        "requirements_sha256": "sha256:" + "b" * 64,
        "python_version": "3.12",
        "protocols": PROTOCOL_VERSIONS,
    }), encoding="utf-8")
    return path


@pytest.mark.fast
def test_key_provisioning_is_interactive_b_only_and_fail_closed():
    script = (ROOT / "deploy/server-b/provision_openai_eval_key.sh").read_text(
        encoding="utf-8"
    )
    assert "read -r -s" in script
    assert "root:agropipe-b" in script
    assert "chmod 0640" in script
    assert "refusing to overwrite" in script
    assert "$1" not in script


@pytest.mark.fast
def test_live_suite_uses_real_sanitized_scenario_specific_jpegs(tmp_path):
    suite = load_suite(SUITE_PATH)
    provider = OpenAIProvider(OpenAIProviderConfig(
        api_key=None,
        model=MODEL,
        timeout_seconds=120,
        max_output_tokens=16_000,
        reasoning_effort="medium",
    ))
    image_sources = set()
    for case in suite.cases:
        case_dir = tmp_path / case.case_id
        _materialize(case, case_dir)
        request = build_request(case.stage, case_dir)
        provider.validate_inputs(request, hydrate_request(request, case_dir))
        for item in case.input_bundle:
            if item.target.endswith(".jpg"):
                source = ROOT / item.source
                payload = source.read_bytes()
                assert len(payload) > 10_000
                assert payload.startswith(b"\xff\xd8")
                assert payload.endswith(b"\xff\xd9")
                assert b"Exif\x00\x00" not in payload
                assert b"fixtures/eval/photos/" in item.source.encode()
                image_sources.add(item.source)
    assert any("/grain/" in source for source in image_sources)
    assert any("/silage/" in source for source in image_sources)
    silage_equivalents = {
        source.replace("/grain/", "/silage/")
        for source in image_sources
        if "/grain/" in source
    }
    assert silage_equivalents <= image_sources
    smoke = SMOKE_IMAGE_PATH.read_bytes()
    assert len(smoke) > 10_000
    assert smoke.startswith(b"\xff\xd8") and smoke.endswith(b"\xff\xd9")
    assert b"Exif\x00\x00" not in smoke


class FixtureOpenAIProvider:
    provider_name = "openai"

    def __init__(self, scenarios=None, *, model=MODEL):
        self.model_name = model
        suite = load_suite(SUITE_PATH)
        self.sources = {
            case.case_id: ROOT / case.recorded_response.source for case in suite.cases
        }
        self.scenarios = scenarios or {}
        self.case_calls = {}
        self.calls = 0
        self.provider_durations_ms = []

    def execute(self, request, inputs):
        self.calls += 1
        self.provider_durations_ms.append(10.0)
        count = self.case_calls.get(request.case_id, 0)
        self.case_calls[request.case_id] = count + 1
        scenario = self.scenarios.get(request.case_id, ("success",))[min(
            count, len(self.scenarios.get(request.case_id, ("success",))) - 1
        )]
        if scenario == "timeout":
            return ProviderResponse(
                status=ProviderStatus.TIMEOUT,
                provider="openai",
                model=self.model_name,
                execution_disposition=ExecutionDisposition.AMBIGUOUS,
                error_category="ambiguous_provider_timeout",
                error_message="sanitized timeout",
                sanitized_response={"api": "responses", "store": False},
            )
        if scenario == "terminal":
            return ProviderResponse(
                status=ProviderStatus.PROVIDER_ERROR,
                provider="openai",
                model=self.model_name,
                execution_disposition=ExecutionDisposition.TERMINAL,
                error_category="synthetic_terminal",
                error_message="sanitized terminal failure",
                sanitized_response={"api": "responses", "store": False},
            )
        if scenario == "rate_limit":
            return ProviderResponse(
                status=ProviderStatus.RATE_LIMITED,
                provider="openai",
                model=self.model_name,
                execution_disposition=ExecutionDisposition.SAFE_RETRYABLE,
                error_category="rate_limit_before_inference",
                error_message="sanitized rate limit",
                sanitized_response={"api": "responses", "store": False},
            )
        source = self.sources.get(
            request.case_id,
            ROOT / "fixtures" / "extraction_kukuruza_zerno.json",
        )
        payload = json.loads(source.read_text(encoding="utf-8"))
        if request.case_id == "connectivity-smoke":
            payload["timing"]["date_survey"] = {
                "value": "2026-09-09", "confidence": 1.0, "source": "text"
            }
            payload["timing"]["date_intake"] = {
                "value": "2026-09-09", "confidence": 1.0, "source": "text"
            }
            payload["identification"]["crop"] = {
                "value": "кукуруза", "latin": "Zea mays", "confidence": 1.0,
                "source": "text", "basis": "культура прямо указана в synthetic fixture",
            }
            for name in ("phase", "cultivar", "stand_state"):
                payload["identification"][name].update({
                    "value": None, "confidence": 0.0, "source": None
                })
            payload["identification"]["phase"].update({
                "bbch": None, "memory": False, "basis": ""
            })
            payload["identification"]["stand_state"]["basis"] = ""
            payload["field_context"]["harvest_target"] = {
                "value": "зерно", "confidence": 1.0, "source": "text"
            }
            payload["frames"] = [{
                "slot": "БУМАЖКА",
                "file": "paper.jpg",
                "usable": True,
                "quality_note": "synthetic connectivity card is readable",
                "scale_reference": None,
                "persons_in_frame": False,
                "contains": [],
            }]
            payload["observations"] = []
            payload["counts"] = []
            payload["raw_tensions"] = []
            payload["checked_absent"] = []
            payload["not_checked"] = []
            payload["evidence_flags"].update({
                "photos_present": True,
                "angles_count": 1,
                "closeup_of_affected_organ": False,
                "overview_for_distribution": "none",
                "comment_present": "full",
                "crop_identified": True,
                "phase_identified": False,
                "geo_present": False,
                "farm_field_identified": False,
                "survey_date_known": True,
                "counts_provided": False,
                "field_history_provided": False,
                "underside_examined": False,
                "lab_confirmation": False,
            })
            payload["followup_question"] = "Укажите дату сева?"
            if scenario == "structural":
                payload = {}
            elif scenario == "semantic":
                payload["followup_question"] = "Уточните " + "данные " * 40 + "?"
        return ProviderResponse(
            status=ProviderStatus.SUCCESS,
            provider="openai",
            model=self.model_name,
            execution_disposition=ExecutionDisposition.SUCCESS,
            output_text=json.dumps(payload, ensure_ascii=False),
            usage=TokenUsage(
                input_tokens=1_000,
                output_tokens=500,
                total_tokens=1_500,
                cached_input_tokens=100,
            ),
            sanitized_response={"api": "responses", "store": False},
        )


@pytest.mark.integration
def test_live_sol_runner_is_sequential_bounded_and_writes_required_evidence(tmp_path):
    sha = "c" * 40
    provider = FixtureOpenAIProvider()
    run, run_dir, metadata = run_live_evaluation(
        SUITE_PATH,
        output_root=tmp_path / "evals",
        run_id="sol-live-20260909-000001-test",
        pricing_path=PRICING_PATH,
        model=MODEL,
        release_manifest=_release_manifest(tmp_path, sha),
        expected_release_sha=sha,
        provider=provider,
    )

    assert provider.calls == 11
    assert metadata["calls"] == {
        "expected": 11,
        "actual": 11,
        "safe_retries": 0,
        "maximum": 11,
        "smoke_actual": 1,
        "smoke_maximum": 1,
        "golden_actual": 10,
        "golden_maximum": 10,
        "allow_safe_retry": False,
    }
    assert len(run.results) == 10
    assert all(result.hard_pass for result in run.results)
    assert {result.stage.value for result in run.results} == {"extraction", "reasoning"}
    # This archived fixture supplies ambiguous v1 usage and legacy tariffs.
    # M2 must not present its old cache subtraction as verified accounting.
    assert all(result.usage_cost.estimated_cost is None for result in run.results)
    assert all(result.usage_cost.cost_completeness == 'UNKNOWN' for result in run.results)
    assert (run_dir / "results.json").is_file()
    assert (run_dir / "summary.md").is_file()
    assert (run_dir / "human_review.md").is_file()
    assert (run_dir / "human_review.csv").is_file()
    assert (run_dir / "call_ledger.json").is_file()
    assert (run_dir / "metadata.json").is_file()
    assert json.loads((run_dir / "key_leak_scan.json").read_text())["status"] == "pass"
    assert all(row.factuality_1_5 is None for row in run.human_review)
    assert "reason-simple-grain" in (run_dir / "human_review.md").read_text(encoding="utf-8")


@pytest.mark.integration
def test_ambiguous_live_call_is_not_retried_and_remaining_cases_continue(tmp_path):
    sha = "d" * 40
    provider = FixtureOpenAIProvider({"ext-simple-grain": ("timeout",)})
    run, run_dir, metadata = run_live_evaluation(
        SUITE_PATH,
        output_root=tmp_path / "evals",
        run_id="sol-live-20260909-000002-amb",
        pricing_path=PRICING_PATH,
        model=MODEL,
        release_manifest=_release_manifest(tmp_path, sha),
        expected_release_sha=sha,
        provider=provider,
    )

    row = next(result for result in run.results if result.case_id == "ext-simple-grain")
    assert row.timing.ambiguous
    assert row.timing.attempts == 1
    assert not row.hard_pass
    assert provider.calls == 11
    assert metadata["calls"]["safe_retries"] == 0
    assert len(run.results) == 10
    assert json.loads((run_dir / "key_leak_scan.json").read_text())["status"] == "pass"


@pytest.mark.integration
def test_safe_retry_budget_is_global_and_bounded(tmp_path):
    sha = "e" * 40
    provider = FixtureOpenAIProvider({
        "ext-simple-grain": ("rate_limit", "success"),
        "ext-incomplete-silage": ("rate_limit", "success"),
        "ext-conflicting-dates": ("rate_limit", "success"),
    })
    run, _, metadata = run_live_evaluation(
        SUITE_PATH,
        output_root=tmp_path / "evals",
        run_id="sol-live-20260909-000003-retry",
        pricing_path=PRICING_PATH,
        model=MODEL,
        release_manifest=_release_manifest(tmp_path, sha),
        expected_release_sha=sha,
        provider=provider,
        call_budget=LiveCallBudget(
            max_provider_calls=13,
            max_smoke_attempts=1,
            max_golden_calls=12,
            allow_safe_retry=True,
        ),
    )

    third = next(result for result in run.results if result.case_id == "ext-conflicting-dates")
    assert not third.hard_pass
    assert third.timing.attempts == 1
    assert provider.calls == 13
    assert metadata["calls"]["safe_retries"] == 2
    assert metadata["calls"]["maximum"] == 13
    assert metadata["calls"]["golden_maximum"] == 12
    assert metadata["calls"]["allow_safe_retry"] is True


@pytest.mark.integration
def test_default_live_budget_forbids_even_safe_retry(tmp_path):
    sha = "2" * 40
    provider = FixtureOpenAIProvider({"ext-simple-grain": ("rate_limit", "success")})

    run, _, metadata = run_live_evaluation(
        SUITE_PATH,
        output_root=tmp_path / "evals",
        run_id="sol-live-20260909-000006-noretry",
        pricing_path=PRICING_PATH,
        model=MODEL,
        release_manifest=_release_manifest(tmp_path, sha),
        expected_release_sha=sha,
        provider=provider,
    )

    row = next(result for result in run.results if result.case_id == "ext-simple-grain")
    assert row.timing.attempts == 1
    assert not row.hard_pass
    assert provider.calls == 11
    assert metadata["calls"]["safe_retries"] == 0
    assert metadata["calls"]["allow_safe_retry"] is False


@pytest.mark.integration
@pytest.mark.parametrize(
    ("scenario", "error_category"),
    (
        ("timeout", "ambiguous_provider_timeout"),
        ("terminal", "synthetic_terminal"),
        ("structural", "structural_validation"),
        ("semantic", "semantic_validation"),
    ),
)
def test_failed_smoke_stops_before_golden_cases(tmp_path, scenario, error_category):
    sha = "f" * 40
    provider = FixtureOpenAIProvider({"connectivity-smoke": (scenario,)})
    with pytest.raises(LiveEvaluationError, match="golden evaluation was not started"):
        run_live_evaluation(
            SUITE_PATH,
            output_root=tmp_path / "evals",
            run_id="sol-live-20260909-000004-smoke",
            pricing_path=PRICING_PATH,
            model=MODEL,
            release_manifest=_release_manifest(tmp_path, sha),
            expected_release_sha=sha,
            provider=provider,
        )
    assert provider.calls == 1
    status = tmp_path / "evals" / "sol-live-20260909-000004-smoke" / "key_leak_scan.json"
    assert json.loads(status.read_text())["status"] == "pass"
    failure = json.loads(status.with_name("failure.json").read_text())
    assert failure["error_category"] == error_category


@pytest.mark.fast
def test_live_call_budget_defaults_and_pre_dispatch_denial():
    budget = LiveCallBudget()
    assert budget == LiveCallBudget(
        max_provider_calls=11,
        max_smoke_attempts=1,
        max_golden_calls=10,
        allow_safe_retry=False,
    )
    delegate = FixtureOpenAIProvider()
    guarded = _BudgetedProvider(delegate, budget)
    guarded.calls = budget.max_provider_calls
    guarded.golden_calls = budget.max_golden_calls
    denied = guarded.execute(
        type("Request", (), {"case_id": "golden-case", "attempt_number": 1})(),
        None,
    )
    assert denied.error_category == "CALL_BUDGET_EXHAUSTED"
    assert denied.sanitized_response["provider_dispatched"] is False
    assert delegate.calls == 0


@pytest.mark.integration
def test_failed_exit_records_leak_scan_failure_after_actual_scan(tmp_path):
    sha = "3" * 40
    secret = "sk-synthetic-never-a-real-key-1234567890"

    class LeakingProvider(FixtureOpenAIProvider):
        def execute(self, request, inputs):
            response = super().execute(request, inputs)
            return response.model_copy(update={
                "sanitized_response": {"leaked_for_test": secret},
            })

    provider = LeakingProvider({"connectivity-smoke": ("timeout",)})
    with pytest.raises(LiveEvaluationError, match="failed key leak scan"):
        run_live_evaluation(
            SUITE_PATH,
            output_root=tmp_path / "evals",
            run_id="sol-live-20260909-000007-leak",
            pricing_path=PRICING_PATH,
            model=MODEL,
            release_manifest=_release_manifest(tmp_path, sha),
            expected_release_sha=sha,
            provider=provider,
            api_key=secret,
        )
    status = tmp_path / "evals" / "sol-live-20260909-000007-leak" / "key_leak_scan.json"
    assert json.loads(status.read_text())["status"] == "fail"


@pytest.mark.integration
def test_duplicate_run_id_never_scans_or_mutates_preexisting_evidence(tmp_path):
    sha = "4" * 40
    run_id = "sol-live-20260909-000008-existing"
    run_dir = tmp_path / "evals" / run_id
    run_dir.mkdir(parents=True)
    sentinel = run_dir / "immutable.txt"
    secret = "sk-synthetic-preexisting-evidence-1234567890"
    sentinel.write_text(secret, encoding="utf-8")
    provider = FixtureOpenAIProvider()

    with pytest.raises(FileExistsError):
        run_live_evaluation(
            SUITE_PATH,
            output_root=tmp_path / "evals",
            run_id=run_id,
            pricing_path=PRICING_PATH,
            model=MODEL,
            release_manifest=_release_manifest(tmp_path, sha),
            expected_release_sha=sha,
            provider=provider,
            api_key=secret,
        )

    assert list(run_dir.iterdir()) == [sentinel]
    assert sentinel.read_text(encoding="utf-8") == secret
    assert provider.calls == 0


@pytest.mark.fast
def test_live_runner_rejects_model_substitution(tmp_path):
    sha = "1" * 40
    provider = FixtureOpenAIProvider()
    provider.model_name = "gpt-5.6-terra"
    with pytest.raises(LiveEvaluationError, match="does not match the requested model"):
        run_live_evaluation(
            SUITE_PATH,
            output_root=tmp_path / "evals",
            run_id="sol-live-20260909-000005-model",
            pricing_path=PRICING_PATH,
            model=MODEL,
            release_manifest=_release_manifest(tmp_path, sha),
            expected_release_sha=sha,
            provider=provider,
        )
    assert provider.calls == 0


def _cli_argv(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "--run-id", "sol-live-20260909-000006-cli",
        "--output-root", str(tmp_path / "evals"),
        "--release-manifest", str(tmp_path / "release-manifest.json"),
        "--expected-release-sha", "1" * 40,
        "--confirm", live_openai.CONFIRMATION,
        *extra,
    ]


def _capture_cli(monkeypatch) -> dict:
    captured = {}

    def fake_run(suite_path, **kwargs):
        captured.update(kwargs)
        raise LiveEvaluationError("stopped after capture")

    monkeypatch.setattr(live_openai, "_physical_b_preflight", lambda *args: None)
    monkeypatch.setattr(live_openai, "_safe_output_root", lambda path: path)
    monkeypatch.setattr(live_openai, "run_live_evaluation", fake_run)
    return captured


@pytest.mark.fast
@pytest.mark.parametrize(
    ("flag_model", "expected"),
    [(None, "reserve-model-from-env"), ("reserve-model-from-flag", "reserve-model-from-flag")],
)
def test_live_runner_cli_takes_model_from_config(tmp_path, monkeypatch, flag_model, expected):
    captured = _capture_cli(monkeypatch)
    monkeypatch.setenv("AGROPIPE_B_OPENAI_MODEL", "reserve-model-from-env")
    extra = ("--model", flag_model) if flag_model else ()

    assert live_openai.main(_cli_argv(tmp_path, *extra)) == 1

    assert captured["model"] == expected
    assert captured["pricing_path"] == (
        live_openai.FIXTURES_ROOT / "eval" / f"openai-{expected}-pricing.json"
    )


@pytest.mark.fast
def test_live_runner_cli_has_no_default_model(tmp_path, monkeypatch, capsys):
    captured = _capture_cli(monkeypatch)
    monkeypatch.delenv("AGROPIPE_B_OPENAI_MODEL", raising=False)

    assert live_openai.main(_cli_argv(tmp_path)) == 1

    assert captured == {}
    assert "AGROPIPE_B_OPENAI_MODEL" in capsys.readouterr().err


@pytest.mark.integration
def test_live_runner_uses_configured_model_for_guard_pricing_and_evidence(tmp_path, monkeypatch):
    model = "reserve-model-from-config"
    fixtures = tmp_path / "fixtures"
    (fixtures / "eval").mkdir(parents=True)
    pricing = json.loads(
        PRICING_PATH.read_text(encoding="utf-8")
    )
    pricing.update({
        "snapshot_id": "openai-reserve-price-20260915",
        "model": model,
        "source_url": f"https://developers.openai.com/api/docs/models/{model}",
    })
    pricing_path = fixtures / "eval" / f"openai-{model}-pricing.json"
    pricing_path.write_text(json.dumps(pricing), encoding="utf-8")
    monkeypatch.setattr(live_openai, "FIXTURES_ROOT", fixtures)
    sha = "2" * 40

    run, run_dir, metadata = run_live_evaluation(
        SUITE_PATH,
        output_root=tmp_path / "evals",
        run_id="sol-live-20260915-000007-reserve",
        pricing_path=pricing_path,
        model=model,
        release_manifest=_release_manifest(tmp_path, sha),
        expected_release_sha=sha,
        provider=FixtureOpenAIProvider(model=model),
    )

    assert metadata["model_id"] == model
    assert metadata["pricing_snapshot"]["model"] == model
    assert f"`{model}`" in (run_dir / "summary.md").read_text(encoding="utf-8")
    assert model in (run_dir / "human_review.md").read_text(encoding="utf-8")

    with pytest.raises(LiveEvaluationError, match="pricing snapshot model"):
        run_live_evaluation(
            SUITE_PATH,
            output_root=tmp_path / "evals",
            run_id="sol-live-20260915-000008-mismatch",
            pricing_path=pricing_path,
            model="another-model",
            release_manifest=_release_manifest(tmp_path, sha),
            expected_release_sha=sha,
            provider=FixtureOpenAIProvider(model="another-model"),
        )
