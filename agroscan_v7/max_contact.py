"""MAX contact verification. Keep vCards outside case and webhook storage."""

import hmac
import re

from .store import Conflict


CONTACT_BUTTON = {"type": "request_contact", "text": "Поделиться номером телефона"}
REPLY_KIND = "phone_link"


def _attachments(message):
    body = message.get("body") if isinstance(message, dict) else None
    attachments = body.get("attachments") if isinstance(body, dict) else None
    return attachments if isinstance(attachments, list) else []


def is_contact(event):
    return event.get("update_type") == "message_created" and any(
        isinstance(item, dict) and item.get("type") == "contact"
        for item in _attachments(event.get("message"))
    )


def _contact(message):
    items = _attachments(message)
    if len(items) != 1 or not isinstance(items[0], dict) or items[0].get("type") != "contact":
        raise Conflict("max_contact_invalid")
    payload = items[0].get("payload")
    link = message.get("link")
    if not isinstance(payload, dict) or (
        link is not None and (not isinstance(link, dict) or link.get("type") != "reply")
    ):
        raise Conflict("max_contact_invalid")
    return payload


def signed_phone(vcard, signature, token):
    if (not isinstance(vcard, str) or not 1 <= len(vcard) <= 8192
            or not isinstance(signature, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", signature)):
        raise Conflict("max_contact_invalid")
    if "\r\n" not in vcard:
        vcard = vcard.replace(r"\r\n", "\r\n")
    expected = hmac.digest(token.encode(), vcard.encode(), "sha256")
    if not hmac.compare_digest(expected, bytes.fromhex(signature)):
        raise Conflict("max_contact_invalid")
    lines = re.sub(r"\r\n[ \t]", "", vcard).split("\r\n")
    if lines[-1:] == [""]:
        lines.pop()
    if lines[:1] != ["BEGIN:VCARD"] or lines[-1:] != ["END:VCARD"]:
        raise Conflict("max_contact_invalid")
    values = [line.partition(":")[2] for line in lines[1:-1] if re.match(r"^TEL[;:]", line, re.I)]
    if len(values) != 1:
        raise Conflict("max_contact_invalid")
    number = values[0]
    if not re.fullmatch(r"\+?[0-9 ()\-.]{8,40}", number):
        raise Conflict("max_contact_invalid")
    digits = re.sub(r"[^0-9]", "", number)
    if len(digits) == 11 and not number.startswith("+") and digits.startswith("8"):
        digits = "7" + digits[1:]
    if not re.fullmatch(r"[1-9][0-9]{7,14}", digits):
        raise Conflict("max_contact_invalid")
    return "+" + digits


def verified_phone(transport, event, *, user, bot, mid):
    payload = _contact(event["message"])
    number = transport.verify_contact(payload.get("vcf_info"), payload.get("hash"))
    # The HMAC signs the vCard only. Verify message ownership separately against MAX.
    message = transport.contact_message(mid)
    try:
        sender, target = message["sender"], message["recipient"]
        confirmed = _contact(message)
        details = confirmed.get("max_info")
        if (str(sender["user_id"]) != user or sender.get("is_bot") is not False
                or str(target["user_id"]) != bot or target["chat_type"] != "dialog"
                or message["body"]["mid"] != mid
                or (confirmed.get("vcf_info"), confirmed.get("hash")) != (payload["vcf_info"], payload["hash"])
                or (details is not None and (str(details["user_id"]) != user or details.get("is_bot") is True))):
            raise ValueError()
    except (AttributeError, KeyError, TypeError, ValueError):
        raise Conflict("max_contact_invalid") from None
    return number
