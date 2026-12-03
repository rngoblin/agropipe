"""Minimize textual evidence at the provider boundary."""

import re
import unicodedata


_CONTACT = re.compile(
    r"(?i)(?:https?://|www\.|t\.me/|mailto:|tel:)[^\s<>()]+"
    r"|(?<![\w.+-])[\w.+-]{1,64}@[\w.-]{1,253}\.[\w-]{2,63}"
    r"|(?<!\w)@[\w.]{2,}"
    r"|(?P<phone>(?<!\w)\+?[\d(][\d(). \t-]{5,}\d(?!\w))"
)


def minimize_text(value):
    # Normalize only for matching. Preserve the original spelling when there is
    # nothing to remove, so benign agronomic evidence stays unchanged.
    normalized = unicodedata.normalize("NFKC", value)
    if not _CONTACT.search(normalized):
        return value
    def replace_match(match):
        if match.group("phone"):
            candidate = match[0]
            if sum(c.isdigit() for c in candidate) < 7 or re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}", candidate
            ):
                return candidate
        return "[контакт скрыт]"

    minimized = _CONTACT.sub(replace_match, normalized)
    return value if minimized == normalized else minimized


def minimize_observations(value):
    if any(minimize_text(item["id"]) != item["id"] for item in value["observations"]):
        raise ValueError("private_observation_identifier")
    return {
        **value,
        "crop": minimize_text(value["crop"]),
        "uncertainty": minimize_text(value["uncertainty"]),
        "missing_evidence": [minimize_text(item) for item in value["missing_evidence"]],
        "observations": [
            {**item, "text": minimize_text(item["text"])}
            for item in value["observations"]
        ],
    }
