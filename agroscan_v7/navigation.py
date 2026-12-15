"""MAX inline menus. Message buttons use the existing authenticated message route."""

from dataclasses import dataclass

from . import access, max_contact, max_start, texts
from .store import Conflict

WELCOME = "menu_welcome"
MAIN = "menu_main"
CASE = "menu_case"
HISTORY = "menu_history"
TARIFFS = "menu_tariffs"
SUPPORT = "menu_support"
RECOVERY = "menu_recovery"
LINKED_PHONE = "phone_linked_menu"
KINDS = frozenset((WELCOME, MAIN, CASE, HISTORY, TARIFFS, SUPPORT, RECOVERY))
MAIN_BUTTONS = (
    "Начать диагностику", "Мои обращения", "Мой доступ", "Тарифы",
    "Как пользоваться", "Связаться с поддержкой",
)
CASE_BUTTONS = (
    "Дополнить обращение", "Получить заключение", "Отменить обращение", "Главное меню",
)
PUBLIC_TARIFFS = "https://agroscan.pro/#pricing"
PUBLIC_CONTACT = "https://agroscan.pro/#contact"


def _message_rows(labels):
    return [[{"type": "message", "text": label}] for label in labels]


def options(kind, *, phone_onboarding=False):
    if kind in (WELCOME, MAIN, LINKED_PHONE):
        buttons = _message_rows(MAIN_BUTTONS)
        if phone_onboarding and kind != LINKED_PHONE:
            buttons.append([max_contact.CONTACT_BUTTON])
        return {"buttons": buttons, "markdown": kind == WELCOME}
    if kind in (CASE, "intake_feedback"):
        return {"buttons": _message_rows(CASE_BUTTONS)}
    if kind == max_contact.REPLY_KIND:
        return {"buttons": [[max_contact.CONTACT_BUTTON], *_message_rows(("Главное меню",))]}
    if kind == RECOVERY:
        return {"buttons": _message_rows(("Повторить проверку", "Главное меню"))}
    if kind == HISTORY:
        return {"buttons": _message_rows(("Главное меню",))}
    if kind in (TARIFFS, SUPPORT):
        label, url = (("Открыть тарифы", PUBLIC_TARIFFS) if kind == TARIFFS else
                      ("Открыть форму", PUBLIC_CONTACT))
        return {"buttons": [[{"type": "link", "text": label, "url": url}],
                            *_message_rows(("Главное меню",))]}
    return {}


@dataclass(frozen=True)
class PublicReply:
    recipient: str
    kind: str
    text: str


PUBLIC_CONTROLS = {
    "/start": (WELCOME, "welcome"),
    "главное меню": (MAIN, "main_menu"),
    "как пользоваться": (MAIN, "help"),
    "тарифы": (TARIFFS, "tariff_link"),
    "связаться с поддержкой": (SUPPORT, "support_link"),
}


def private_text(event, bot):
    if event.get("update_type") != "message_created":
        return None
    try:
        message = event["message"]
        sender, target, body = message["sender"], message["recipient"], message["body"]
        if (sender.get("is_bot") is not False or target.get("chat_type") != "dialog"
                or str(target.get("user_id")) != bot or body.get("attachments")):
            return None
        access.identity(str(sender["user_id"]))
        return body["text"].strip().casefold()
    except (AttributeError, Conflict, KeyError, TypeError, ValueError):
        return None


def linked_control(event, bot):
    """Match menu actions in the bot's private dialog."""
    if event.get("update_type") == "bot_started":
        return "/start" if public_reply(event, bot) else None
    command = private_text(event, bot)
    if command in PUBLIC_CONTROLS or command in {"мой доступ", "мои обращения", "начать диагностику"}:
        return command
    return None


def public_reply(event, bot):
    """Match only informational actions in the authenticated bot's private dialog."""
    if not bot:
        return None
    try:
        if event["update_type"] == "bot_started":
            recipient, _ = max_start.identify(event)
            kind, template = WELCOME, "welcome"
        elif event["update_type"] == "message_created":
            kind, template = PUBLIC_CONTROLS[private_text(event, bot)]
            recipient = str(event["message"]["sender"]["user_id"])
        else:
            return None
    except (AttributeError, Conflict, KeyError, TypeError, ValueError):
        return None
    return PublicReply(recipient, kind, texts.TEXT[template])
