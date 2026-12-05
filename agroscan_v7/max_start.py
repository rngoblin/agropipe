"""Identity of the authenticated MAX bot_started update."""

import hashlib

from . import access
from .store import canonical


def identify(event):
    user = event["user"]
    ident = access.identity(str(user["user_id"]))
    chat_id, timestamp = event["chat_id"], event["timestamp"]
    if (user.get("is_bot") is not False or type(chat_id) is not int
            or type(timestamp) is not int or timestamp <= 0
            or ("user_id" in event and str(event["user_id"]) != ident)):
        raise ValueError("invalid_start_event")
    return ident, "start:" + hashlib.sha256(canonical([ident, chat_id, timestamp]).encode()).hexdigest()
