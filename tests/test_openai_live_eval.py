from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.evaluator import _materialize, load_suite
from evals.live_openai import (
    DEFAULT_PRICING_PATH,
    EXACT_MODEL_ID,
    SMOKE_IMAGE_PATH,
    LiveEvaluationError,
    run_live_evaluation,
)
from llm_execution import build_request
from llm_execution.contracts import ExecutionDisposition, TokenUsage
from llm_execution.openai_provider import OpenAIProvider, OpenAIProviderConfig
from llm_execution.providers import ProviderResponse, ProviderStatus
from llm_execution.stages import hydrate_request
from server_boundary.release import PROTOCOL_VERSIONS


ROOT = Path(__file__).resolve().parent.parent
SUITE_PATH = ROOT / "fixtures" / "eval"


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
        model=EXACT_MODEL_ID,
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
    model_name = EXACT_MODEL_ID

    def __init__(self, scenarios=None):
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
                model=EXACT_MODEL_ID,
                execution_disposition=ExecutionDisposition.AMBIGUOUS,
                error_category="ambiguous_provider_timeout",
                error_message="sanitized timeout",
                sanitized_response={"api": "responses", "store": False},
            )
        if scenario == "rate_limit":
            return ProviderResponse(
                status=ProviderStatus.RATE_LIMITED,
                provider="openai",
                model=EXACT_MODEL_ID,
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
            payload["frames"] = []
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
        return ProviderResponse(
            status=ProviderStatus.SUCCESS,
            provider="openai",
            model=EXACT_MODEL_ID,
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
        pricing_path=DEFAULT_PRICING_PATH,
        release_manifest=_release_manifest(tmp_path, sha),
        expected_release_sha=sha,
        provider=provider,
    )

    assert provider.calls == 11
    assert metadata["calls"] == {
        "expected": 11,
        "actual": 11,
        "safe_retries": 0,
        "maximum": 13,
    }
    assert len(run.results) == 10
    assert all(result.hard_pass for result in run.results)
    assert {result.stage.value for result in run.results} == {"extraction", "reasoning"}
    assert all(result.usage_cost.estimated_cost is not None for result in run.results)
    assert (run_dir / "results.json").is_file()
    assert (run_dir / "summary.md").is_file()
    assert (run_dir / "human_review.md").is_file()
    assert (run_dir / "human_review.csv").is_file()
    assert (run_dir / "call_ledger.json").is_file()
    assert (run_dir / "metadata.json").is_file()
    assert all(row.factuality_1_5 is None for row in run.human_review)
    assert "reason-simple-grain" in (run_dir / "human_review.md").read_text(encoding="utf-8")


@pytest.mark.integration
def test_ambiguous_live_call_is_not_retried_and_remaining_cases_continue(tmp_path):
    sha = "d" * 40
    provider = FixtureOpenAIProvider({"ext-simple-grain": ("timeout",)})
    run, _, metadata = run_live_evaluation(
        SUITE_PATH,
        output_root=tmp_path / "evals",
        run_id="sol-live-20260909-000002-amb",
        pricing_path=DEFAULT_PRICING_PATH,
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
        pricing_path=DEFAULT_PRICING_PATH,
        release_manifest=_release_manifest(tmp_path, sha),
        expected_release_sha=sha,
        provider=provider,
    )

    third = next(result for result in run.results if result.case_id == "ext-conflicting-dates")
    assert not third.hard_pass
    assert third.timing.attempts == 1
    assert provider.calls == 13
    assert metadata["calls"]["safe_retries"] == 2
    assert metadata["calls"]["maximum"] == 13


@pytest.mark.integration
def test_failed_smoke_stops_before_golden_cases(tmp_path):
    sha = "f" * 40
    provider = FixtureOpenAIProvider({"connectivity-smoke": ("timeout",)})
    with pytest.raises(LiveEvaluationError, match="golden evaluation was not started"):
        run_live_evaluation(
            SUITE_PATH,
            output_root=tmp_path / "evals",
            run_id="sol-live-20260909-000004-smoke",
            pricing_path=DEFAULT_PRICING_PATH,
            release_manifest=_release_manifest(tmp_path, sha),
            expected_release_sha=sha,
            provider=provider,
        )
    assert provider.calls == 1


@pytest.mark.fast
def test_live_runner_rejects_model_substitution(tmp_path):
    sha = "1" * 40
    provider = FixtureOpenAIProvider()
    provider.model_name = "gpt-5.6-terra"
    with pytest.raises(LiveEvaluationError, match="not exact GPT-5.6 Sol"):
        run_live_evaluation(
            SUITE_PATH,
            output_root=tmp_path / "evals",
            run_id="sol-live-20260909-000005-model",
            pricing_path=DEFAULT_PRICING_PATH,
            release_manifest=_release_manifest(tmp_path, sha),
            expected_release_sha=sha,
            provider=provider,
        )
    assert provider.calls == 0
