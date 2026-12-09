"""MAX inline menus. Message buttons use the existing authenticated message route."""

WELCOME = "menu_welcome"
MAIN = "menu_main"
CASE = "menu_case"
HISTORY = "menu_history"
TARIFFS = "menu_tariffs"
SUPPORT = "menu_support"
KINDS = frozenset((WELCOME, MAIN, CASE, HISTORY, TARIFFS, SUPPORT))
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


def options(kind):
    if kind in (WELCOME, MAIN):
        return {"buttons": _message_rows(MAIN_BUTTONS), "markdown": kind == WELCOME}
    if kind in (CASE, "intake_feedback"):
        return {"buttons": _message_rows(CASE_BUTTONS)}
    if kind == HISTORY:
        return {"buttons": _message_rows(("Главное меню",))}
    if kind in (TARIFFS, SUPPORT):
        label, url = (("Открыть тарифы", PUBLIC_TARIFFS) if kind == TARIFFS else
                      ("Открыть форму", PUBLIC_CONTACT))
        return {"buttons": [[{"type": "link", "text": label, "url": url}],
                            *_message_rows(("Главное меню",))]}
    return {}
