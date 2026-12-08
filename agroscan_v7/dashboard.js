'use strict';

let key = '', urls = [], managed = false, admin = false, nextClient = null;
let accountName = '';
const $ = id => document.getElementById(id);
const states = {
  RECEIVED: 'Принято', NORMALIZING: 'Обработка фотографий', OBSERVING: 'Извлечение наблюдений',
  REASONING: 'Агрономический анализ', VALIDATING: 'Проверка', RENDERING: 'Подготовка PDF',
  AWAITING_APPROVAL: 'Ожидает допуска', DELIVERING: 'Готово к отправке', SENT: 'Отправлено',
  DELIVERY_ACCEPTED: 'Доставку подтвердил MAX', QUALITY_CLARIFY: 'Нужно уточнение',
  QUALITY_HOLD: 'Заключение ограничено', QUALITY_PAUSED: 'Ожидает продолжения',
  BLOCKED: 'Заблокировано', FAILED: 'Ошибка', REJECTED: 'Отклонено', RETRY_WAIT: 'Повтор в очереди',
  UNKNOWN_DELIVERY_OUTCOME: 'Отправка требует сверки', UNKNOWN_PROVIDER_OUTCOME: 'Результат API требует сверки',
};
const labels = {PENDING: 'Ожидает оплаты', PAID: 'Подтверждена', CANCELLED: 'Отменена'};
const amount = n => new Intl.NumberFormat('ru-RU', {style: 'currency', currency: 'RUB', maximumFractionDigits: 2}).format(n);
const date = v => v == null ? '—' : new Intl.DateTimeFormat('ru-RU', {dateStyle: 'medium', timeStyle: 'short'}).format(
  typeof v === 'number' ? v * 1000 : new Date(String(v).replace(' ', 'T') + 'Z')
);
let plans = [];

async function api(path, body, blob = false) {
  const response = await fetch(path.slice(1), {
    method: body ? 'POST' : 'GET',
    headers: {Authorization: 'Bearer ' + key, ...(body ? {'Content-Type': 'application/json'} : {})},
    body: body ? JSON.stringify(body) : undefined,
    cache: 'no-store',
  });
  if (!response.ok) {
    const message = {
      401: 'Ключ не принят. Введите ключ своей учётной записи.',
      403: 'Операция недоступна с этой учётной записью.',
      409: 'Операция отклонена. Обновите карточку и проверьте состояние, лимит и введённые данные.',
      503: 'CRM временно недоступна. Повторите отправку той же операции после восстановления связи.',
    }[response.status];
    throw Error(message || 'Операция не выполнена (' + response.status + ').');
  }
  return blob ? response.blob() : response.json();
}

function safe(callback) {
  return async event => {
    try {
      $('error').textContent = '';
      await callback(event);
    } catch (error) {
      $('error').textContent = error.message;
    }
  };
}

function add(tag, text, parent) {
  const element = document.createElement(tag);
  if (text !== null) element.textContent = text;
  parent.append(element);
  return element;
}

function button(label, fn, parent) {
  const b = add('button', label, parent);
  b.type = 'button';
  b.onclick = safe(fn);
  return b;
}

function field(form, label, name, type, value = '', required = false, max = null) {
  const input = add('input', null, add('label', label, form));
  input.name = name;
  input.type = type;
  input.value = value;
  input.required = required;
  if (max !== null) input.maxLength = max;
  if (type === 'number') {input.min = '0'; input.max = '10000'; input.step = '1';}
  return input;
}

function formAction(form, label, callback) {
  const submit = add('button', label, form);
  submit.type = 'submit';
  form.onsubmit = safe(async event => {
    event.preventDefault();
    submit.disabled = true;
    try {
      await callback(Object.fromEntries(new FormData(form)));
    } finally {
      submit.disabled = false;
    }
  });
}

function choices(parent, label, list) {
  const select = add('select', null, add('label', label, parent));
  select.name = 'plan';
  select.required = true;
  for (const p of list) {
    const option = add('option', p.name + ' · ' + amount(p.price / 100) +
       (Number(p.v7_unlimited) ? ' · безлимит' : ' · ' + p.case_limit + ' обр.'), select);
    option.value = p.code;
  }
  return select;
}

function endTimestamp(value) {
  return value ? Math.floor(Date.parse(value + 'T23:59:59Z') / 1000) : null;
}

function table(parent, headers, rows) {
  const t = add('table', null, add('div', null, parent));
  t.parentElement.className = 'scroll';
  const head = add('tr', null, add('thead', null, t));
  for (const header of headers) add('th', header, head).scope = 'col';
  const body = add('tbody', null, t);
  for (const items of rows) {
    const tr = add('tr', null, body);
    for (const item of items) {
      const td = add('td', typeof item === 'function' ? null : item, tr);
      if (typeof item === 'function') item(td);
    }
  }
}

async function crm(action, data = {}, write = false) {
  if (!write) return api('/api/clients', {action, ...data});
  const payload = {action, ...data};
  const intent = new TextEncoder().encode(JSON.stringify([accountName, payload]));
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', intent));
  const slot = 'agroscan-write-' + [...digest].map(n => n.toString(16).padStart(2, '0')).join('');
  const requestId = sessionStorage.getItem(slot) || crypto.randomUUID().replaceAll('-', '');
  sessionStorage.setItem(slot, requestId);
  const reply = await api('/api/clients', {...payload, request_id: requestId});
  sessionStorage.removeItem(slot);
  $('saved').textContent = 'Изменение сохранено в CRM.';
  return reply;
}

async function showCompanies(after) {
  const data = await crm('directory', after ? {after} : {});
  plans = data.plans;
  $('company-list').replaceChildren();
  for (const c of data.companies) {
    button((c.company || c.name) + (Number(c.enabled) ? '' : ' · доступ выключен'),
           () => showCompany(String(c.id)), $('company-list'));
  }
  if (!data.companies.length) add('p', 'Компаний на этой странице нет.', $('company-list'));
  nextClient = data.next;
  $('client-next').hidden = !nextClient;
}

async function showCompany(company, before = null) {
  const data = await crm('company', {company, ...(before ? {before} : {})});
  const root = $('company-view');
  root.replaceChildren();
  root.className = 'panel';
  const c = data.company;
  add('h3', c.company || c.name, root);
  add('p', c.enabled ? 'Доступ компании открыт.' : 'Доступ компании отключён.', root);
  const e = data.entitlement;
  const entitlement = 'Текущий источник: ' + (plans.find(p => p.code === e.plan)?.name || e.plan || '—') +
    '. Использовано: ' + e.used + '. Остаток: ' + (e.unlimited ? 'без ограничения' : e.remaining) +
    '. Действует до: ' + date(e.expires_at) + '.';
  add('p', entitlement, root);
  button(c.enabled ? 'Отозвать доступ компании' : 'Восстановить доступ компании', async () => {
    await crm('company_access', {company, enabled: !c.enabled}, true);
    await showCompany(company);
  }, root);
  const edit = add('details', null, root);
  add('summary', 'Изменить компанию и основной контакт', edit);
  const contacts = add('form', null, edit);
  field(contacts, 'Компания', 'company_name', 'text', c.company, true, 190);
  field(contacts, 'Контактное лицо', 'name', 'text', c.name, true, 160);
  field(contacts, 'Телефон', 'phone', 'tel', c.phone, false, 80);
  field(contacts, 'Email', 'email', 'email', c.email, false, 190);
  formAction(contacts, 'Сохранить контакт', async values => {
    await crm('update_company', {company, ...values}, true); await showCompany(company);
  });

  add('h3', 'Сотрудники и MAX', root);
  function employee(parent, record) {
    const form = add('form', null, parent);
    field(form, 'Имя', 'name', 'text', record?.contact_name ?? '', true, 160);
    field(form, 'Телефон', 'phone', 'tel', record?.phone ?? '', false, 80);
    field(form, 'Email', 'email', 'email', record?.email ?? '', false, 190);
    const max = field(form, 'MAX ID', 'max_user', 'text', record?.max_user ?? '', false, 20);
    max.pattern = '[1-9][0-9]{0,19}';
    max.inputMode = 'numeric';
    max.readOnly = Boolean(record?.max_user);
    const tech = field(form, 'Технический доступ владельца', 'technical', 'checkbox');
    tech.checked = Boolean(Number(record?.technical || 0));
    formAction(form, record ? 'Сохранить сотрудника' : 'Добавить сотрудника', async values => {
      await crm('employee', {company, ...(record ? {employee: String(record.id)} : {}),
        ...values, max_user: values.max_user || null, technical: tech.checked}, true);
      await showCompany(company);
    });
  }
  for (const member of data.members) {
    const item = add('article', null, root);
    add('strong', member.contact_name || 'Сотрудник CRM', item);
    add('small', (member.max_user ? 'MAX ' + member.max_user : 'MAX не привязан') +
        (Number(member.technical) ? ' · владелец' : '') + (Number(member.active) ? '' : ' · доступ отозван'), item);
    button(Number(member.active) ? 'Отозвать' : 'Восстановить', async () => {
      await crm('employee_access', {company, employee: String(member.id), enabled: !Number(member.active)}, true);
      await showCompany(company);
    }, item);
    const details = add('details', null, item);
    add('summary', 'Редактировать', details);
    employee(details, member);
  }
  const addEmployee = add('details', null, root);
  add('summary', 'Добавить контакт или сотрудника', addEmployee);
  employee(addEmployee);

  add('h3', 'Тариф и оплаты', root);
  const active = plans.filter(p => Number(p.active));
  const paid = active.filter(p => Number(p.price) > 0);
  if (active.length) {
    const trialSection = add('details', null, root);
    add('summary', 'Выдать бесплатные обращения', trialSection);
    const trial = add('form', null, trialSection);
    choices(trial, 'Тариф CRM для записи линии', active);
    field(trial, 'Количество обращений', 'quota', 'number', '1', true).min = '1';
    field(trial, 'Действует по, UTC', 'expiry', 'date', '', true);
    formAction(trial, 'Выдать бесплатно', async v => {
      await crm('grant_trial', {company, plan: v.plan, quota: Number(v.quota), expires_at: endTimestamp(v.expiry)}, true);
      await showCompany(company);
    });
  }
  if (paid.length) {
    const plansSection = add('details', null, root);
    add('summary', 'Назначить тариф или продлить подписку', plansSection);
    const assign = add('form', null, plansSection);
    choices(assign, 'Платный тариф', paid);
    field(assign, 'Номер счёта или ссылка учёта', 'reference', 'text', '', true, 190);
    const renewal = field(assign, 'Продлить ранее оплаченный период', 'renewal', 'checkbox');
    formAction(assign, 'Создать ожидающую оплату', async v => {
      await crm('assign_plan', {company, plan: v.plan, reference: v.reference, renewal: renewal.checked}, true);
      await showCompany(company);
    });
  }
  table(root, ['Тариф / основание', 'Сумма и статус', 'Период (местное время)', 'Квота', 'Действия'], data.payments.map(p => [
    p.plan_name + (p.reference ? ' · ' + p.reference : ''),
    amount(p.amount / 100) + ' · ' + (labels[p.status] || p.status),
    date(p.period_start) + ' — ' + date(p.expires_at),
    Number(p.v7_unlimited) ? 'Без ограничения' : p.used_cases + ' / ' + p.case_limit,
    td => {
      if (p.status === 'PENDING') {
        const form = add('form', null, td);
        field(form, 'Оплата действительно получена', 'received', 'checkbox').required = true;
        formAction(form, 'Подтвердить оплату', async () => {
          await crm('confirm_payment', {company, payment: String(p.id), received: true}, true);
          await showCompany(company);
        });
      }
      if (p.status === 'PAID') {
        const details = add('details', null, td);
        add('summary', 'Квота и срок', details);
        const form = add('form', null, details);
        if (!Number(p.v7_unlimited)) field(form, 'Общий лимит', 'quota', 'number', p.case_limit, true).min = p.used_cases;
        field(form, 'Действует по, UTC', 'expiry', 'date', p.expires_at?.slice(0, 10) || '');
        formAction(form, 'Сохранить', async v => {
          const until = v.expiry === p.expires_at?.slice(0, 10)
            ? Date.parse(p.expires_at.replace(' ', 'T') + 'Z') / 1000 : endTimestamp(v.expiry);
          await crm('update_allowance', {company, payment: String(p.id), quota: v.quota === undefined ? null : Number(v.quota), expires_at: until}, true);
          await showCompany(company);
        });
      }
    },
  ]));
  if (data.payment_next) button('Ранние платежи', () => showCompany(company, data.payment_next), root);
  if (data.tariff_history?.length) {
    const history = add('details', null, root);
    add('summary', 'История изменений тарифов и квот', history);
    const titles = {v7_assign_plan: 'Назначен тариф', v7_confirm_payment: 'Оплата подтверждена',
                    v7_update_allowance: 'Изменены квота или срок', v7_grant_trial: 'Добавлена бесплатная квота'};
    table(history, ['Дата', 'Действие', 'Владелец'], data.tariff_history.map(row =>
      [date(row.created_at), titles[row.action] || row.action, JSON.parse(row.details).actor || '—']));
  }

  add('h3', 'Обращения V7 компании', root);
  for (const item of data.cases) {
    button(new Date(item.created * 1000).toLocaleDateString('ru-RU') + ' · ' + (states[item.state] || item.state),
           () => show(item.id, true), root);
  }
  if (!data.cases.length) add('p', 'У компании ещё нет обращений V7.', root);
  add('p', costLine(data.finance.totals), root);
}

function costLine(totals) {
  const value = micro => amount((micro || 0) / 1e6);
  return 'Подтверждено: ' + value(totals.confirmed_micro) +
    ' · По ответам провайдера без сверки: ' + value(totals.reported_unreconciled_micro) +
    ' · Резерв: ' + value(totals.reserved_micro) + ' · UNKNOWN: ' + value(totals.unknown_micro);
}

async function showFinance() {
  const data = await crm('metrics');
  const box = $('finance');
  box.hidden = false;
  box.replaceChildren();
  const m = data.metrics, f = data.finance;
  add('h3', 'Коммерческие показатели V7', box);
  add('p', 'Подтверждённая выручка: ' + amount(m.revenue_kopeks / 100), box);
  add('p', 'Платные компании: ' + m.paid_companies + '. Только бесплатный доступ: ' + m.free_companies +
      '. Действующие подписки: ' + m.active_subscriptions + '.', box);
  add('p', 'Переход с теста на оплату: ' + m.converted_companies + ' из ' + m.trial_companies, box);
  add('p', costLine(f.totals), box);
  const value = micro => micro == null ? 'нет подтверждённых данных' : amount(micro / 1e6);
  add('p', 'Остаток ключа ProxyAPI: ' + value(f.provider_remaining_micro), box);
  add('p', 'Средняя подтверждённая стоимость доставленного обращения: ' + value(f.confirmed_average_micro), box);
  add('p', 'Выручка за вычетом подтверждённых расходов AI: ' + value(f.revenue_minus_ai_micro), box);
  table(box, ['Компания CRM', 'Расходы AI'], Object.entries(f.by_company).map(([id, costs]) => [
    td => id === 'unbound' ? add('span', 'Без привязки', td) : button('Открыть компанию ' + id, () => showCompany(id), td),
    costLine(costs),
  ]));
}

async function command(data, caseId) {
  await api('/api/command', data);
  await refresh();
  if (caseId) await show(caseId);
}

async function refresh() {
  const s = await api('/api/status');
  managed = s.managed;
  admin = s.account.role === 'admin';
  accountName = s.account.name;
  $('account').textContent = 'Учётная запись: ' + s.account.name + (admin ? ' · администратор' : ' · оператор');
  $('clients').hidden = !managed || !admin;
  $('legacy-access').hidden = managed || !admin;
  $('client-source').textContent = 'Карточки, тарифы, лимиты и платежи хранятся в действующей CRM.';
  $('rawstatus').textContent = JSON.stringify({...s, cases: undefined}, null, 2);
  $('status').textContent = [
    'Версия: ' + s.version,
    'База данных: ' + s.database,
    'Заданий в очереди: ' + s.queue.filter(x => x.state === 'READY').reduce((a, x) => a + x.count, 0),
    'Вычисления: ' + (s.holds.inference_hold ? 'приостановлены' : 'проверяются по допуску'),
    'Отправка: ' + (s.holds.delivery_hold ? 'приостановлена' : 'проверяется по допуску'),
  ].join('\n');
  document.querySelectorAll('[data-hold]').forEach(b => {
    b.hidden = !admin || managed && b.dataset.hold.endsWith('false');
  });
  $('cases').replaceChildren();
  s.cases.forEach(c => button(c.id + ' · ' + (states[c.state] || c.state), () => show(c.id), $('cases')));
}

async function show(id, focus = false) {
  urls.forEach(URL.revokeObjectURL); urls = [];
  const c = await api('/api/cases/' + id);
  $('rawdetail').textContent = JSON.stringify(c, null, 2);
  $('detail').textContent = [
    'Статус: ' + (states[c.state] || c.state), ...(c.crm?.error ? ['CRM: ' + c.crm.error] : []),
    ...(c.finance ? [costLine(c.finance)] : []),
    ...(c.evidence?.quality_gate ? ['Решение проверки: ' + c.evidence.quality_gate.reason] : []),
    ...(c.deliveries || []).map(d => 'Отправка: ' + (states[d.state] || d.state) + (d.receipt ? ' · квитанция есть' : '')),
    ...(c.evidence ? ['Наблюдения:', ...c.evidence.observations.observations.map(x => '• ' + x.text),
         'Гипотезы:', ...c.evidence.assessment.hypotheses.map(x => '• ' + x.label),
         'Следующие шаги:', ...c.evidence.recommendations.map(x => '• ' + x.text)] :
         ['Последние события:', ...c.history.slice(-5).map(x => x.event)]),
  ].join('\n');
  $('photos').replaceChildren(); $('actions').replaceChildren();
  $('pdf').removeAttribute('src'); $('pdf-link').hidden = true;
  async function displayPhoto(photo, parent) {
    const url = URL.createObjectURL(await api('/api/cases/' + id + '/photos/' + photo.id, null, true));
    urls.push(url);
    const el = add('img', null, parent);
    el.src = url; el.alt = photo.id;
  }
  const snapshots = c.photos || c.evidence?.photos || [];
  for (const photo of snapshots.filter(item => !item.archived)) await displayPhoto(photo, $('photos'));
  const archive = snapshots.filter(item => item.archived);
  if (archive.length) {
    const details = add('details', null, $('photos'));
    add('summary', 'Снимки в истории обращения (' + archive.length + ')', details);
    for (const [i, photo] of archive.entries()) {
      const row = add('div', null, details);
      const b = button('Открыть архивный снимок ' + (i + 1), async () => {
        await displayPhoto(photo, row); b.hidden = true;
      }, row);
    }
  }
  const report = c.reports.at(-1);
  if (report) {
    const url = URL.createObjectURL(await api('/api/reports/' + report.id, null, true));
    urls.push(url); $('pdf').src = url; $('pdf-link').href = url; $('pdf-link').hidden = false;
    if (!managed && c.state === 'AWAITING_APPROVAL') for (const action of ['approve', 'reject']) {
      button(action === 'approve' ? 'Одобрить' : 'Отклонить', () => command({command: action, report_id: report.id}, id), $('actions'));
    }
  }
  if (c.state === 'REJECTED' && !managed) button('Новая редакция', () => command({command: 'revise', case_id: id}, id), $('actions'));
  if (!managed && ['BLOCKED', 'FAILED'].includes(c.state)) button('Безопасный повтор', () => command({command: 'retry', case_id: id}, id), $('actions'));
  if (managed && c.technical_recovery && admin) button('Восстановить подтверждённый сбой', () => {
    if (confirm('Продолжить то же обращение? Разрешённый запрос Qwen учитывается в финансовом лимите.')) {
      return command({command: 'technical_retry', case_id: id}, id);
    }
  }, $('actions'));
  if (!managed) c.deliveries.filter(d => d.state === 'UNKNOWN').forEach(d =>
    button('Сверить подтверждение', () => command({command: 'reconcile', outbox_id: d.id}, id), $('actions')));
  if (focus) $('detail').scrollIntoView();
}

$('refresh').onclick = safe(async () => {
  key = $('token').value || key;
  $('token').value = '';
  await refresh();
  if (managed && admin) await showCompanies();
});
$('logout').onclick = () => location.reload();
$('clients-reload').onclick = safe(() => showCompanies());
$('client-next').onclick = safe(() => showCompanies(nextClient));
$('finance-reload').onclick = safe(showFinance);
$('audit-reload').onclick = safe(async () => {
  $('audit').hidden = false;
  $('audit').textContent = (await api('/api/audit')).map(x => date(x.occurred) + ' · ' + x.actor + ' · ' + x.action)
    .join('\n');
});
formAction($('create-company'), 'Создать компанию', async data => {
  const reply = await crm('create_company', data, true);
  $('create-company').reset();
  await showCompanies();
  await showCompany(reply.company);
});
document.querySelectorAll('[data-hold]').forEach(b => b.onclick = safe(() => {
  const [kind, value] = b.dataset.hold.split(',');
  return command({command: 'hold', kind, enabled: value === 'true'});
}));
$('recover').onclick = safe(() => command({command: 'recover'}));
$('issue').onclick = safe(async () => {
  const r = await api('/api/command', {command: 'issue', client: $('client').value, quota: Number($('quota').value),
      expires: Date.now() / 1000 + Number($('days').value) * 86400});
  $('once').textContent = 'Показывается один раз: ' + r.token + ' · ID ' + r.id;
  setTimeout(() => $('once').textContent = '', 60000);
});
$('grants').onclick = safe(async () => {$('access').textContent = JSON.stringify(await api('/api/access'), null, 2);});
$('revoke').onclick = safe(() => command({command: 'revoke', grant_id: $('grant').value}));
