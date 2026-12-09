"""MAX command hints and message buttons; no import-time requests."""
from .store import Conflict

COMMANDS = (
    ('start', 'Старт и главное меню'),
    ('new', 'Новый кейс'),
    ('cases', 'Мои обращения'),
    ('status', 'Статус выбранного обращения'),
    ('help', 'Как отправить материалы'),
    ('limits', 'Тариф и доступный лимит'),
)


def command_list():
    return [{'name': name, 'description': description} for name, description in COMMANDS]


def keyboard(*, finish=False):
    rows = [[{'type': 'message', 'text': 'Получить заключение'}]] if finish else []
    rows += [[{'type': 'message', 'text': 'Новый кейс'}],
             [{'type': 'message', 'text': 'Мои кейсы'}, {'type': 'message', 'text': 'Статус'}],
             [{'type': 'message', 'text': 'Помощь'}, {'type': 'message', 'text': 'Старт'}]]
    return {'type': 'inline_keyboard', 'payload': {'buttons': rows}}


def _commands(value):
    if not isinstance(value, list) or len(value) > 32:
        raise Conflict('max_commands_invalid')
    result=[];seen=set()
    for row in value:
        if (not isinstance(row, dict) or set(row)-{'name','description'} or 'name' not in row
                or not isinstance(row['name'],str) or not 1<=len(row['name'])<=64
                or row['name'] in seen or row.get('description') is not None
                and (not isinstance(row['description'],str) or not 1<=len(row['description'])<=128)):
            raise Conflict('max_commands_invalid')
        seen.add(row['name']);result.append(dict(row))
    return result


def configure(client, token, expected_bot, *, backup):
    """One bot-profile update, preserving custom commands and checking the bot identity."""
    from .max_http import API
    from .store import canonical
    import os
    headers={'Authorization': token, 'Content-Type': 'application/json'}
    def read():
        response=client.get(API+'/me',headers=headers,timeout=8,follow_redirects=False)
        if response.status_code!=200:raise Conflict('max_menu_read_failed')
        data=response.json()
        if str(data.get('user_id'))!=str(expected_bot):raise Conflict('max_menu_bot_mismatch')
        return _commands(data.get('commands') or [])
    old=read();owned={name for name,_ in COMMANDS}
    requested=command_list()+[row for row in old if row['name'] not in owned]
    _commands(requested)
    if old==requested:return {'status':'already_configured','commands':[r['name'] for r in requested]}
    # Persist the prior public command configuration before the single PATCH.
    fd=os.open(backup,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as stream:
        stream.write(canonical({'bot':str(expected_bot),'commands':old}));stream.flush();os.fsync(stream.fileno())
    import httpx
    try:
        response=client.patch(API+'/me/commands',headers=headers,json={'commands':requested},timeout=8,follow_redirects=False)
        if response.status_code!=200:raise Conflict('max_menu_update_rejected')
    except httpx.HTTPError:
        # Read back after an uncertain response; never repeat the write automatically.
        pass
    if read()!=requested:raise Conflict('max_menu_update_unconfirmed')
    return {'status':'configured','commands':[r['name'] for r in requested]}
