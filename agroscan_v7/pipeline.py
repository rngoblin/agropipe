"""Restartable two-stage inference; no delivery/rendering or live authorization."""

from dataclasses import replace
import hashlib
from . import agronomic_context, lifecycle_knowledge, max_measurements, morphology, v31_adapter
from pathlib import Path
from . import budget, knowledge_cards, phenology, quality, __version__
from .contracts import observations, reasoning_v2, ACTION_TEXT, InvalidEvidence
from .images import normalize_images, InvalidImage
from .intake import REGION, usable_photo
from .provider import build_request, strict_json, ProviderContractError
from .store import canonical, Conflict, SCHEMA_VERSION
from .privacy import minimize_observations, minimize_text

ROOT = Path(__file__).parent
PIPELINE_STAGES = ("NORMALIZING", "OBSERVING", "REASONING", "VALIDATING")


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def normalize(payload):
    required = {"crop", "text", "photos", "context"}
    if (not isinstance(payload, dict) or not required <= payload.keys()
            or payload.keys() - required - {"unavailable", "voice_notes", "alternate", "finalize", "measurements"}
            or ("finalize" in payload and payload["finalize"] is not True)):
        raise InvalidEvidence("intake_fields")
    if payload["crop"] not in ("sunflower", "corn", "winter_wheat", "UNKNOWN"):
        raise InvalidEvidence("unsupported_crop")
    if not isinstance(payload["text"], str) or len(payload["text"]) > 8000:
        raise InvalidEvidence("intake_text")
    context = payload["context"]
    if not isinstance(context, dict) or not set(context) <= {
        "growth_stage",
        "weather",
        "management_history",
        "field_distribution",
        "region",
        *agronomic_context.LABELS,
    }:
        raise InvalidEvidence("context_fields")
    if any(not isinstance(v, str) or len(v) > 1000 for v in context.values()):
        raise InvalidEvidence("context_value")
    return {
        "schema": "agro.v7.normalized/v2",
        "crop": payload["crop"],
        "client_text": payload["text"],
        "context": {
            **{k: context.get(k, "UNKNOWN")
               for k in ("growth_stage", "weather", "management_history", "field_distribution")},
            **{k: fact["value"] for k, fact in agronomic_context.structured(context).items()},
            **({"region": context["region"]} if REGION.fullmatch(context.get("region", "")) else {}),
        },
        "images": normalize_images(payload["photos"]),
    }


def knowledge(crop, *, observed_crop=None, visual=False, extended=False):
    raw = (ROOT / "knowledge/context-v2.json").read_bytes()
    card_documents = knowledge_cards.documents()
    book = strict_json(raw)
    catalog = quality.load_catalog()
    rules = (
        quality.approved_rules(catalog, crop)
        if observed_crop is None or crop == observed_crop else {}
    )
    selected = {
        "schema": book["schema"],
        "review_status": book["review_status"],
        "entry": book["crops"][crop],
        "version_sha256": digest({
            "context": hashlib.sha256(raw).hexdigest(),
            "reviewed_catalog": quality.digest(catalog),
            "candidate_cards": {key: hashlib.sha256(raw).hexdigest() for key, raw in card_documents.items()},
            **({"phenology": hashlib.sha256((phenology.REFERENCE if extended else phenology.BASE_REFERENCE).read_bytes()).hexdigest()} if visual else {}),
        }),
        "diagnostic_rules": {
            code: {
                "label": rule["label"],
                "required_signs": [catalog["signs"][key] for key in rule["required_signs"]],
                "excluding_signs": [catalog["signs"][key] for key in rule["excluding_signs"]],
            }
            for code, rule in rules.items()
        },
    }
    if observed_crop == crop and crop != "UNKNOWN":
        candidates, _ = knowledge_cards.catalog(crop, raw=card_documents[crop])
        selected["research_candidates"] = knowledge_cards.research_projection(candidates)
    return selected


def inference_request(config, normalized, *, accepted=None, history=()):
    visual_first = normalized.get("visual_first", False)
    prompt_path = ROOT / "prompts" / (
        ("observations-v2.txt" if visual_first else "observations-v1.txt")
        if accepted is None else "reasoning-v3.txt"
    )
    prompt = prompt_path.read_text()
    if visual_first and accepted is None:
        prompt = prompt.replace("{{missing_view_codes}}", canonical(phenology.VIEWS))
    crop = normalized["crop"] if accepted is None else phenology.effective_crop(normalized, accepted)
    selected = knowledge(
        crop, observed_crop=accepted["crop"] if accepted is not None else None, visual=visual_first,
        extended=normalized.get("extended_phenology", False),
    )
    data = {
        "crop_context": crop,
        "context": {key: minimize_text(value) for key, value in normalized["context"].items()},
        "knowledge": selected,
    }
    if visual_first:
        book = phenology.reference(extended=normalized.get("extended_phenology", False))
        if accepted is None:
            data["bbch_reference"] = {key: value for key, value in book.items() if key != "inspection_only"}
            data["visual_vocabulary"] = {"organs": phenology.ORGANS, "patterns": phenology.PATTERNS,
                                         "locations": phenology.LOCATIONS, "pests": phenology.PESTS,
                                         "views": phenology.VIEWS, "pest_traits": phenology.PEST_TRAITS,
                                         "morphology": morphology.reference()["features"],
                                         "leaf_tiers": phenology.LEAF_TIERS, "appearance": phenology.APPEARANCES}
        else:
            selected["bbch_reference"] = book["crops"].get(crop)
            data["photo_assessment"] = phenology.select(normalized, accepted)
            chains = [row for row in morphology.project(data["photo_assessment"]) if row.get("relationship")]
            if chains:
                data["morphology_context"] = {
                    "standard": morphology.reference()["standard"],
                    "sha256": hashlib.sha256(morphology.REFERENCE.read_bytes()).hexdigest(),
                    "relationships": chains,
                }
            standard = v31_adapter.assess(normalized, accepted, data["photo_assessment"])
            if standard:
                data["v31_assessment"] = {
                    "condition": standard["condition"]["overall"],
                    "phase": standard["stage"]["value"],
                    "nutrition": [row["nutrient"] for row in standard["nutrition"] if row["level"]],
                    "limits": standard["outlook"]["limits"],
                }
            photo_stage = (data["photo_assessment"] or {}).get("stage")
            if photo_stage:
                code = photo_stage["code"]
            else:
                code = phenology.reported_stage(normalized, crop)
            if note := lifecycle_knowledge.phase_note(crop, code):
                data["growth_context"] = {
                    "basis": "photo_corroborated" if photo_stage else "client_report",
                    "physiology": note["physiology"], "nutrition": note["nutrition"],
                }
            reproductive = phenology.reproductive_context(data["photo_assessment"], accepted)
            if reproductive:
                data[f"{crop}_reproductive_context"] = reproductive
    if history:
        data["earlier_visual_context"] = {
            "use": "Earlier photo observations for context only. Current source references must point to current photos.",
            "rounds": history,
        }
    if accepted is None:
        data["client_text"] = minimize_text(normalized["client_text"])
    else:
        data["accepted_observations"] = minimize_observations(
            {key: value for key, value in accepted.items() if key != "visual"}
        )
    request = build_request(
        config, prompt=prompt, context=data, images=normalized["images"] if accepted is None else (),
    )
    return request, data, prompt_path, prompt


def visual_history(db, store, case, cycle):
    history = []
    for previous in range(cycle):
        checkpoint = store._checkpoint(db, case, "VALIDATING", previous)
        visual = checkpoint.get("photo_assessment") if checkpoint else None
        if not visual:
            continue
        history.append({
            "round": previous + 1,
            "crop": visual["crop"],
            "stage": (visual["stage"] or {}).get("code"),
            "patterns": [{"organ": item["organ"], "pattern": item["pattern"], "location": item["location"]}
                         for item in visual["findings"]],
        })
    return history


class Pipeline:
    def __init__(self, store, provider, *, case_id=None):
        with store.db() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                raise Conflict("explicit_v7_migration_required")
        self.case_id = case_id
        self.store = store
        self.provider = provider

    def run_once(self, *, commercial=False, commercial_profile=None):
        if commercial:
            import httpx
            from .commercial_profile import CommercialProfile
            from .provider import QwenProvider

            if type(self.provider) is not QwenProvider:
                raise Conflict("commercial_live_transport_disabled")
            if type(commercial_profile) is CommercialProfile:
                commercial_profile.require_runtime(self.store, provider=self.provider)
            elif commercial_profile is not None or type(self.provider._transport) is not httpx.MockTransport:
                raise Conflict("commercial_live_transport_disabled")
        with self.store.db() as db:
            if (
                db.execute("PRAGMA user_version").fetchone()[0] >= 3
                and db.execute("SELECT inference_hold FROM controls").fetchone()[0]
            ):
                return False
        if self.provider.live:
            import time
            from .commercial import case_filter
            with self.store.db() as db:
                isolated = budget.policy_for(db).scope == "closed_pilot"
                pending = db.execute(
                    "SELECT 1 FROM jobs WHERE state='READY' AND available<=? AND stage IN ('OBSERVING','REASONING') "
                    "AND (? IS NULL OR case_id=?)" + case_filter(db, 'jobs.case_id', commercial) + " LIMIT 1",
                    (self.store.now(), self.case_id, self.case_id)).fetchone()
            if isolated and pending:
                if time.monotonic() < getattr(self, '_billing_retry_at', 0):
                    return False
                from .closed_e2e import verify_billing
                try:
                    verify_billing(self.store, self.provider.config, before_dispatch=True)
                except budget.FinancialHold:
                    self._billing_retry_at = time.monotonic() + 15
                    return False
        job = self.store.claim(
            lease_seconds=self.provider.config.request_window_seconds + 30,
            stages=PIPELINE_STAGES,
            case_id=self.case_id,
            commercial=commercial,
        )
        if job is None:
            return False
        lease = job["lease"]
        case = job["case_id"]
        stage = job["stage"]
        cycle = job["cycle"]
        reserved = False
        try:
            if stage == "NORMALIZING":
                normalized = normalize(self.store.payload(case, cycle=cycle))
                normalized["extended_phenology"] = True
                import os
                jurisdiction = os.environ.get("AGROSCAN_V7_RECOMMENDATION_COUNTRY")
                if jurisdiction:
                    normalized["recommendation_jurisdiction"] = jurisdiction
                with self.store.db() as db:
                    dialogue = db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='max_dialogue_replies' AND type='table'"
                    ).fetchone() and db.execute(
                        "SELECT 1 FROM max_dialogue_replies WHERE case_id=? AND kind='intake_feedback'", (case,),
                    ).fetchone()
                if commercial and dialogue:
                    normalized["visual_first"] = True
                self.store.complete(lease, normalized)
            elif stage == "VALIDATING":
                normalized = self.store.checkpoint(case, "NORMALIZING", cycle=cycle)
                obs = self.store.checkpoint(case, "OBSERVING", cycle=cycle)
                reason = self.store.checkpoint(case, "REASONING", cycle=cycle)
                accepted = observations(
                    obs["data"], photo_ids=[i["id"] for i in normalized["images"]]
                )
                deferred = reason["schema"] == "agro.v7.deferred-reasoning/v1"
                if obs["provenance"]["knowledge_sha256"] != knowledge(
                    normalized["crop"], visual=normalized.get("visual_first", False),
                    extended=normalized.get("extended_phenology", False),
                )["version_sha256"]:
                    raise InvalidEvidence("knowledge_changed")
                if deferred:
                    if reason["observation_attempt"] != obs["provenance"]["attempt_id"] or (
                        normalized["crop"] != "UNKNOWN" and normalized["crop"] == accepted["crop"]
                    ):
                        raise InvalidEvidence("invalid_crop_clarification")
                    assessment = {
                        "schema": "agro.v7.reasoning/v2",
                        "hypotheses": [],
                        "actions": [{"code": "capture_whole_plant", "observation_refs": []}],
                        "uncertainty": quality.NEUTRAL_UNCERTAINTY,
                        "missing_information": [],
                    }
                else:
                    assessment = reasoning_v2(reason["data"], accepted_observations=accepted)
                    if reason["provenance"]["observations_sha256"] != digest(accepted):
                        raise InvalidEvidence("observation_checkpoint_changed")
                    if obs["provenance"]["knowledge_sha256"] != reason["provenance"]["knowledge_sha256"]:
                        raise InvalidEvidence("knowledge_changed")
                gate = quality.evaluate(normalized, accepted, assessment)
                from . import working_differential
                working = working_differential.build(normalized, accepted, assessment, gate)
                from . import decision_analysis
                analysis = decision_analysis.build(accepted, assessment, working)
                # Public cleared assessment retains the stable v2 contract; arguments are separately bound.
                assessment = {key: value for key, value in assessment.items() if key != 'analysis'}
                assessment['schema'] = 'agro.v7.reasoning/v2'
                visual = phenology.select(normalized, accepted)
                question = self._differential(case, cycle, normalized, accepted, assessment, gate, visual)
                projection = gate.pop("projection", None)
                if projection:
                    accepted = projection["observations"]
                    assessment = {key: value for key, value in projection["assessment"].items() if key != "analysis"}
                    assessment["schema"] = "agro.v7.reasoning/v2"
                else:
                    # The original model proposals remain in the private REASONING checkpoint.
                    assessment = {
                        **assessment,
                        "hypotheses": [],
                        "uncertainty": quality.NEUTRAL_UNCERTAINTY,
                        "missing_information": [],
                    }
                with self.store.db() as db:
                    managed = db.execute(
                        "SELECT 1 FROM intake_revisions WHERE case_id=? LIMIT 1", (case,)
                    ).fetchone()
                    scope = budget.policy_for(db).scope
                    max_bound = db.execute("SELECT 1 FROM commercial_cases WHERE case_id=?", (case,)).fetchone()
                    if max_bound:
                        from .intake import latest_input

                        measurement_data = (latest_input(db, case) or {}).get("measurements", {})
                    else:
                        measurement_data = {}
                enforce = deferred or bool(managed) or scope in budget.COMMERCIAL_SCOPES or (
                    gate["reason"] == "unverified_treatment_text"
                )
                billing = {}
                if scope in budget.ISOLATED_SCOPES:
                    from .closed_e2e import verify_billing

                    billing["provider_billing"] = verify_billing(self.store, self.provider.config)
                measured = max_measurements.report_values(case, normalized, measurement_data, visual)
                self.store.complete(
                    lease,
                    {
                        "schema": "agro.v7.validated-assessment/v1",
                        "observations": accepted,
                        "assessment": assessment,
                        "recommendations": [
                            {
                                "code": a["code"],
                                "text": ACTION_TEXT[a["code"]],
                                "observation_refs": a["observation_refs"],
                            }
                            for a in assessment["actions"]
                        ],
                        "photos": [
                            {k: i[k] for k in ("id", "sha256", "source_sha256")}
                            for i in normalized["images"]
                        ],
                        "provenance": {
                            "observation_attempt": obs["provenance"],
                            "reasoning_attempt": None if deferred else reason["provenance"],
                        },
                        "approval": "required",
                        "quality_gate": gate,
                        **({"working_differential": working} if working else {}),
                        **({"decision_analysis": analysis} if analysis else {}),
                        **({"differential_question": question} if question else {}),
                        **({"photo_assessment": visual} if visual else {}),
                        **({"measured_results": measured} if measured else {}),
                        **billing,
                    },
                    quality_state=(
                        "QUALITY_" + gate["status"]
                        if enforce and gate["status"] != "PASS" else None
                    ),
                )
            else:
                normalized = self.store.checkpoint(case, "NORMALIZING", cycle=cycle)
                previous = (
                    self.store.checkpoint(case, "OBSERVING", cycle=cycle)
                    if stage == "REASONING"
                    else None
                )
                if stage == "REASONING" and previous is None:
                    raise InvalidEvidence("observation_checkpoint_required")
                if previous and ((effective := phenology.effective_crop(normalized, previous["data"])) == "UNKNOWN"
                                 or previous["data"]["crop"] != effective):
                    self.store.defer_reasoning_for_crop(lease)
                    return True
                with self.store.db() as db:
                    history = visual_history(db, self.store, case, cycle)
                request, data, prompt_path, prompt = inference_request(
                    self.provider.config, normalized, accepted=previous["data"] if previous else None,
                    history=history,
                )
                knowledge_sha256 = data["knowledge"]["version_sha256"]
                if previous and previous["provenance"]["knowledge_sha256"] != knowledge_sha256:
                    raise InvalidEvidence("knowledge_changed")
                budget.reserve(
                    self.store,
                    lease,
                    request,
                    self.provider.config,
                    live=self.provider.live,
                )
                reserved = True
                response = self.provider.execute_reserved(self.store, lease, request)
                from .diagnostics import capture_received

                receipt_status = capture_received(self.store, lease, response)
                response = replace(
                    response,
                    receipt_status=receipt_status,
                    diagnostic_content=response.diagnostic_body,
                )
                failure = None
                validation_code = validation_field = None
                result = None
                if response.category == "success":
                    try:
                        raw = strict_json(response.content)
                        accepted = (
                            observations(
                                raw, photo_ids=[i["id"] for i in normalized["images"]],
                                has_client_text=bool(data["client_text"].strip()),
                            )
                            if stage == "OBSERVING"
                            else reasoning_v2(
                                raw, accepted_observations=previous["data"]
                            )
                        )
                        if (
                            stage == "OBSERVING"
                            and not accepted["observations"]
                            and not accepted["missing_evidence"]
                        ):
                            raise InvalidEvidence("missing_evidence_not_explained", field="$.missing_evidence")
                        provenance = {
                            "model": self.provider.config.model,
                            "application_version": __version__,
                            "config_sha256": self.provider.config.digest,
                            "prompt_version": prompt_path.name,
                            "prompt_sha256": hashlib.sha256(
                                prompt.encode()
                            ).hexdigest(),
                            "knowledge_sha256": knowledge_sha256,
                            "request_sha256": request.digest,
                            "response_sha256": response.content_hash,
                            "provider_request_id": response.request_id,
                            "attempt_id": job["attempt_id"],
                            "input_tokens": response.usage.input_tokens,
                            "output_tokens": response.usage.output_tokens,
                            "elapsed_seconds": response.elapsed,
                            "observations_sha256": digest(previous["data"])
                            if previous
                            else None,
                        }
                        result = {
                            "schema": "agro.v7.inference-checkpoint/v1",
                            "data": accepted,
                            "provenance": provenance,
                        }
                    except (InvalidEvidence, ProviderContractError) as exc:
                        failure = "invalid_evidence"
                        validation_code = str(exc)
                        validation_field = getattr(exc, "field", None) or "$"
                    except (TypeError, KeyError):
                        failure = "invalid_evidence"
                budget.finish(
                    self.store, lease, response, result=result, failure=failure,
                    validation_code=validation_code, validation_field=validation_field,
                )
        except budget.FinancialHold as exc:
            if stage == "VALIDATING" and str(exc) == "closed_e2e_provider_budget_unconfirmed":
                self.store.defer_validation_billing(lease)
            elif reserved:
                self.store.fail(lease)
                # A failed GET/pre-dispatch guard is not an unknown paid request.
                with self.store.db() as db:
                    unsent = not db.execute("SELECT 1 FROM dispatch_receipts WHERE job_id=?", (job['id'],)).fetchone()
                    recipient = db.execute("SELECT identity FROM admissions WHERE case_id=?", (case,)).fetchone()
                    pilot_preflight = budget.policy_for(db).scope == 'closed_pilot'
                if unsent and recipient and pilot_preflight:
                    from . import unsubmitted
                    unsubmitted.record(self.store, case, recipient[0], worker=True)
            else:
                self.store.block(lease, "financial_hold")
        except (
            InvalidEvidence,
            InvalidImage,
            ProviderContractError,
            KeyError,
            TypeError,
            ValueError,
        ):
            # If a call might have happened, retain exposure; never retry it here.
            if reserved:
                self.store.fail(lease)
            else:
                self.store.block(lease, "invalid_stage_input")
        return True

    def _differential(self, case, cycle, normalized, accepted, assessment, gate, visual):
        if not normalized.get("visual_first") or gate["status"] != "CLARIFY":
            return None
        with self.store.db() as db:
            earlier = (
                self.store._checkpoint(db, case, "VALIDATING", index) or {} for index in range(cycle)
            )
            questions = (row["differential_question"] for row in earlier if "differential_question" in row)
            previous = {part for item in questions for part in (item["pair"], *item.get("prompts", ()))}
        return knowledge_cards.select(
            phenology.effective_crop(normalized, accepted), accepted, assessment, gate,
            {item["id"] for item in normalized["images"] if usable_photo(item)}, previous, visual=visual,
        )
