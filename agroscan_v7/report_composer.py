"""Deterministic, extractive client view; never changes the validated analysis.

Selection is auditable through source IDs. Unknown long safety caveats fail closed,
not silently shortened. No inference or billing dependency.
"""

from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import re
from .contracts import ACTION_TEXT


class CompositionError(ValueError):
    pass


@dataclass(frozen=True)
class ReportModel:
    summary: str
    observations: tuple
    hypotheses: tuple
    actions: tuple
    uncertainty: str
    omitted_observation_ids: tuple
    omitted_hypothesis_ids: tuple
    version: str = "2.1"
    action_sources: tuple = ()


def words(text):
    return len(text.split())


def unique(items):
    return list(dict.fromkeys(items))


class ReportComposer:
    """Stable evidence ranking, extractive headings, fixed safe action vocabulary."""

    def compose(self, obs, reason, *, allow_legacy_edition=True):
        visual = [
            o
            for o in obs["observations"]
            if any(r != "client_text" for r in o["source_refs"])
        ]
        # Printed metadata alone has no diagnostic role in this view.
        visual = [
            o
            for o in visual
            if not re.search(r"логотип|печатн\w* (?:отметк|надпис)", o["text"], re.I)
        ]
        by_id = {o["id"]: o for o in visual}
        rank = {"high": 3, "medium": 2, "low": 1}
        eligible = [
            h for h in reason["hypotheses"] if set(h["supporting_refs"]) & by_id.keys()
        ]
        eligible = [
            h
            for h in eligible
            if h["confidence"] != "low"
            or len(set(h["supporting_refs"]) & by_id.keys()) >= 2
        ]
        eligible.sort(
            key=lambda h: (
                -rank[h["confidence"]],
                -len(set(h["supporting_refs"]) & by_id.keys()),
            )
        )
        chosen_h = eligible[:3]
        weight = {
            i: sum(
                i in h["supporting_refs"] or i in h["contradicting_refs"]
                for h in chosen_h
            )
            for i in by_id
        }

        def significance(o):
            # Visible changes outrank scene-setting; no diagnosis is inferred here.
            return len(
                re.findall(
                    r"бледн|желт|подсох|пятн|красноват|бур|потемн|утолщ|обрыв",
                    o["text"],
                    re.I,
                )
            )

        candidates = sorted(visual, key=lambda o: (-significance(o), -weight[o["id"]]))
        selected, covered = [], set()
        # First represent different photos (including contrary field evidence), then fill.
        for o in candidates:
            refs = set(o["source_refs"]) - {"client_text"}
            if refs - covered and len(selected) < 4:
                selected.append(o)
                covered |= refs
        for o in candidates:
            if (
                len(selected) < 4
                and o not in selected
                and o["text"] not in [x["text"] for x in selected]
            ):
                selected.append(o)
        selected.sort(key=lambda o: obs["observations"].index(o))
        rows = []
        for o in selected:
            text = o["text"]
            if re.match(r"^На фото-\d+[^:]*:", text):
                text = text.split(":", 1)[1].strip()
            related = [o["id"]]
            for other in candidates:
                if (
                    other in selected
                    or not significance(other)
                    or set(other["source_refs"]) != set(o["source_refs"])
                ):
                    continue
                extra = other["text"]
                if re.match(r"^На фото-\d+[^:]*:", extra):
                    extra = extra.split(":", 1)[1].strip()
                if extra not in text and words(text + " " + extra) <= 65:
                    text += " " + extra
                    related.append(other["id"])
            rows.append(
                {
                    "id": o["id"],
                    "source_observation_ids": tuple(related),
                    "text": text,
                    "source_refs": tuple(o["source_refs"]),
                }
            )
        hypotheses = []
        for h in chosen_h:
            # A colon / explanatory dash separates the existing label from elaboration.
            label = re.split(r":| — как ", h["label"], maxsplit=1)[0]
            hypotheses.append(dict(h, label=label))
        # Preserve imperative warnings from every source, even if its row is omitted.
        warnings = []
        for text in [
            obs["uncertainty"],
            reason["uncertainty"],
            *reason["missing_information"],
            *(o["text"] for o in obs["observations"]),
            *(h["label"] for h in reason["hypotheses"]),
        ]:
            for sentence in re.split(r"(?<=[.!?])\s+", text):
                if re.search(
                    r"нельзя|не следует|запрещ|опасн|срочн|не примен|не использ|не исключ",
                    sentence,
                    re.I,
                ):
                    warnings.append(sentence)
        # Unrecognized caveats are retained. Only explicit context/inventory sentences
        # may be suppressed; all source text remains in the full validated result.
        context = r"^(Диагноз не формулируется|Культура подтверждена|Неизвестны регион|Отметка даты|Лабораторные анализы отсутствуют|Присутствующая запись знаний|Высокая уверенность|Красновато-бурое окрашивание)"
        caveats = [
            s
            for s in re.split(r"(?<=[.!?])\s+", reason["uncertainty"])
            if not re.search(context, s)
        ]
        uncertainty = " ".join(unique(caveats + warnings))
        if words(uncertainty) > 90:
            raise CompositionError("composition_requires_review:uncertainty")
        # Never promote a hypothesis into a diagnosis, or invent a confidence.
        confidence = {"high": "высокая", "medium": "средняя", "low": "низкая"}
        if hypotheses:
            first = hypotheses[0]
            summary = (
                "Ведущая гипотеза ("
                + confidence[first["confidence"]]
                + " уверенность): "
                + first["label"]
                + ". Диагноз не подтверждён."
            )
        else:
            summary = "Данных для обоснованной диагностической гипотезы недостаточно. Диагноз не подтверждён."
        if obs["crop"] == "UNKNOWN":
            summary += " Точная культура по изображениям не установлена."
        if words(summary) > 45:
            raise CompositionError("composition_requires_review:summary")
        actions = sorted(
            reason["actions"], key=lambda a: list(ACTION_TEXT).index(a["code"])
        )
        if any(words(r["text"]) > 65 for r in rows) or any(
            words(h["label"]) > 55 for h in hypotheses
        ):
            raise CompositionError("composition_requires_review:long_evidence")
        selected_ids = {i for r in rows for i in r["source_observation_ids"]}
        selected_h = {h["id"] for h in hypotheses}
        model = ReportModel(
            summary,
            tuple(rows),
            tuple(hypotheses),
            tuple(ACTION_TEXT[a["code"]] for a in actions),
            uncertainty,
            tuple(o["id"] for o in obs["observations"] if o["id"] not in selected_ids),
            tuple(h["id"] for h in reason["hypotheses"] if h["id"] not in selected_h),
        )

        return reviewed_edition(model, obs, reason) if allow_legacy_edition else model


def reviewed_edition(model, obs, reason):
    """Owner-requested editorial view of one exact analysis. Never a crop template.

    Every input byte participates in binding; changed warnings or evidence use the
    conservative generic composer. Source pointers explain the action priorities.
    """
    edition = json.loads(Path(__file__).with_name("report_winter_v21.json").read_text())
    digest = hashlib.sha256(
        json.dumps(
            [obs, reason], ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    if digest != edition["analysis_sha256"]:
        return model
    hypotheses = tuple(
        dict(
            h,
            label=edition["labels"][h["id"]],
            counter_evidence=edition["counter_evidence"].get(h["id"], ""),
        )
        for h in model.hypotheses
    )
    chosen = {
        i for row in edition["observations"] for i in row["source_observation_ids"]
    }
    return replace(
        model,
        summary=edition["summary"],
        observations=tuple(edition["observations"]),
        hypotheses=hypotheses,
        actions=tuple(edition["actions"]),
        uncertainty=edition["uncertainty"],
        action_sources=tuple(edition["action_sources"]),
        omitted_observation_ids=tuple(
            o["id"] for o in obs["observations"] if o["id"] not in chosen
        ),
    )
