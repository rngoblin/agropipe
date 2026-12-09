"""Small v1 evidence contracts; JSON shape is not agronomic approval."""

from contextlib import contextmanager

from .store import canonical
from .texts import ACTION_TEXT


class InvalidEvidence(ValueError):
    def __init__(self, code, *, field=None):
        super().__init__(code)
        self.field = field


@contextmanager
def evidence_field(field):
    try:
        yield
    except InvalidEvidence as exc:
        if exc.field is None:
            exc.field = field
        raise


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        raise InvalidEvidence("invalid_text")
    return value


def _keys(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise InvalidEvidence("unexpected_fields")


def _strings(value, *, allow_empty=False):
    if (
        not isinstance(value, list)
        or len(value) > 100
        or (not value and not allow_empty)
    ):
        raise InvalidEvidence("invalid_list")
    for item in value:
        _text(item)
    if len(set(value)) != len(value):
        raise InvalidEvidence("duplicate_reference")
    return value


def observations(value, *, photo_ids, has_client_text=True):
    schema = value.get("schema") if isinstance(value, dict) else None
    fields = ("schema", "crop", "uncertainty", "observations", "missing_evidence")
    if schema == "agro.v7.observations/v2":
        from .phenology import validate

        with evidence_field("$"):
            _keys(value, (*fields, "visual"))
        validate(value["visual"], photo_ids)
    elif schema == "agro.v7.observations/v1":
        with evidence_field("$"):
            _keys(value, fields)
    else:
        raise InvalidEvidence("schema_version", field="$.schema")
    photos = _strings(photo_ids)
    if len(photos) > 4:
        raise InvalidEvidence("photo_limit")
    with evidence_field("$.crop"):
        if _text(value["crop"]) not in ("sunflower", "corn", "winter_wheat", "UNKNOWN"):
            raise InvalidEvidence("unsupported_observed_crop")
    sources = set(photos)
    if has_client_text:
        sources.add("client_text")
    with evidence_field("$.uncertainty"):
        _text(value["uncertainty"])
    with evidence_field("$.missing_evidence"):
        _strings(value["missing_evidence"], allow_empty=True)
    items = value["observations"]
    if not isinstance(items, list) or len(items) > 100:
        raise InvalidEvidence("invalid_observations", field="$.observations")
    seen = set()
    for index, item in enumerate(items):
        path = f"$.observations[{index}]"
        with evidence_field(path):
            _keys(item, ("id", "kind", "text", "source_refs"))
        with evidence_field(path + ".id"):
            ident = _text(item["id"])
            if ident in seen:
                raise InvalidEvidence("duplicate_observation")
            seen.add(ident)
        if item["kind"] != "OBSERVED":
            raise InvalidEvidence("observation_kind", field=path + ".kind")
        with evidence_field(path + ".text"):
            _text(item["text"])
        with evidence_field(path + ".source_refs"):
            refs = _strings(item["source_refs"])
            if not set(refs) <= sources:
                raise InvalidEvidence("unknown_source")
    # A detached copy prevents a caller mutating validated evidence by alias.
    import json

    return json.loads(canonical(value))


def reasoning(value, *, accepted_observations):
    _keys(value, ("schema", "hypotheses", "next_steps", "uncertainty"))
    if value["schema"] != "agro.v7.reasoning/v1":
        raise InvalidEvidence("schema_version")
    _text(value["uncertainty"])
    _strings(value["next_steps"])
    items = value["hypotheses"]
    if not isinstance(items, list) or len(items) > 5:
        raise InvalidEvidence("hypothesis_limit")
    ids = {item["id"] for item in accepted_observations["observations"]}
    for item in items:
        _keys(
            item,
            ("label", "kind", "supporting_refs", "contradicting_refs", "confidence"),
        )
        _text(item["label"])
        if item["kind"] != "HYPOTHESIS":
            raise InvalidEvidence("hypothesis_kind")
        support = set(_strings(item["supporting_refs"]))
        contradict = set(_strings(item["contradicting_refs"], allow_empty=True))
        if not (support | contradict) <= ids:
            raise InvalidEvidence("invented_observation")
        if support & contradict:
            raise InvalidEvidence("contradictory_reference")
        if item["confidence"] not in ("low", "medium", "high"):
            raise InvalidEvidence("invalid_confidence")
    # Chemical-label verification and expert quality review remain separate gates.
    import json

    return json.loads(canonical(value))


def reasoning_v2(value, *, accepted_observations):
    if isinstance(value, dict) and value.get('schema') == 'agro.v7.reasoning/v3':
        _keys(value, ('schema', 'hypotheses', 'actions', 'uncertainty', 'missing_information', 'analysis'))
        core = {key: item for key, item in value.items() if key != 'analysis'}
        core['schema'] = 'agro.v7.reasoning/v2'
        reasoning_v2(core, accepted_observations=accepted_observations)
        from .decision_analysis import validate
        return validate(value, accepted_observations)
    _keys(
        value, ("schema", "hypotheses", "actions", "uncertainty", "missing_information")
    )
    if value["schema"] != "agro.v7.reasoning/v2":
        raise InvalidEvidence("schema_version")
    _text(value["uncertainty"])
    missing = _strings(value["missing_information"], allow_empty=True)
    missing_labels = {s.strip().casefold().rstrip(".?:")
                      for s in (*missing, *accepted_observations["missing_evidence"])}
    hypotheses = value["hypotheses"]
    if not isinstance(hypotheses, list) or len(hypotheses) > 5:
        raise InvalidEvidence("hypothesis_limit")
    observations_by_id = {o["id"]: o for o in accepted_observations["observations"]}
    ids = set(observations_by_id)
    seen = set()
    for hypothesis in hypotheses:
        _keys(
            hypothesis,
            (
                "id",
                "label",
                "kind",
                "supporting_refs",
                "contradicting_refs",
                "confidence",
            ),
        )
        ident = _text(hypothesis["id"])
        if ident in seen:
            raise InvalidEvidence("duplicate_hypothesis")
        seen.add(ident)
        label = _text(hypothesis["label"])
        if label.strip().casefold().rstrip(".?:") in missing_labels:
            raise InvalidEvidence("missing_fact_as_hypothesis")
        if hypothesis["kind"] != "HYPOTHESIS":
            raise InvalidEvidence("hypothesis_kind")
        support = set(_strings(hypothesis["supporting_refs"]))
        contrary = set(_strings(hypothesis["contradicting_refs"], allow_empty=True))
        if not (support | contrary) <= ids or support & contrary:
            raise InvalidEvidence("invalid_evidence_refs")
        if not any(
            set(observations_by_id[i]["source_refs"]) - {"client_text"} for i in support
        ):
            raise InvalidEvidence("visual_support_required")
        confidence = hypothesis["confidence"]
        if confidence not in ("low", "medium", "high"):
            raise InvalidEvidence("invalid_confidence")
        if confidence == "high" and (
            contrary
            or accepted_observations["missing_evidence"]
            or value["missing_information"]
        ):
            raise InvalidEvidence("unsupported_certainty")
    actions = value["actions"]
    if not isinstance(actions, list) or not 1 <= len(actions) <= 5:
        raise InvalidEvidence("invalid_actions")
    seen = set()
    for action in actions:
        _keys(action, ("code", "observation_refs"))
        code = action["code"]
        if not isinstance(code, str) or code not in ACTION_TEXT or code in seen:
            raise InvalidEvidence("unapproved_action")
        seen.add(code)
        refs = set(_strings(action["observation_refs"], allow_empty=True))
        if not refs <= ids:
            raise InvalidEvidence("invented_action_evidence")
        if code in ("compare_affected_healthy", "inspect_leaf_underside") and not refs:
            raise InvalidEvidence("action_evidence_required")
    import json

    return json.loads(canonical(value))
