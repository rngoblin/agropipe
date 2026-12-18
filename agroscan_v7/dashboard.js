'use strict';

const $ = id => document.getElementById(id);
const tabs = {overview: 'Обзор', clients: 'Клиенты', access: 'Доступы', activity: 'Активность клиентов', plans: 'Тарифы',
  cases: 'Обращения', payments: 'Оплаты', finance: 'Финансы', system: 'Состояние системы', settings: 'Настройки'};
const states = {
  RECEIVED: 'Принято', NORMALIZING: 'Обработка фотографий', OBSERVING: 'Извлечение наблюдений',
  REASONING: 'Агрономический анализ', VALIDATING: 'Проверка', RENDERING: 'Подготовка PDF',
  AWAITING_APPROVAL: 'Ожидает допуска', DELIVERING: 'Готово к отправке', SENT: 'Отправлено',
  DELIVERY_ACCEPTED: 'Доставку подтвердил MAX', QUALITY_CLARIFY: 'Нужно уточнение',
  QUALITY_HOLD: 'Заключение ограничено', QUALITY_PAUSED: 'Ожидает продолжения',
  SERVICE_PAUSED: 'Проверка приостановлена', SERVICE_RETRY: 'Проверка задержалась',
  SERVICE_WAIT: 'Проверка заняла больше времени, чем обычно', QUALITY_INPUT_RECEIVED: 'Уточнения получены',
  BLOCKED: 'Заблокировано', FAILED: 'Ошибка', REJECTED: 'Отклонено', RETRY_WAIT: 'Повтор в очереди',
  UNKNOWN_DELIVERY_OUTCOME: 'Отправка требует сверки', UNKNOWN_PROVIDER_OUTCOME: 'Результат API требует сверки',
  READY: 'В очереди', RUNNING: 'В работе', DONE: 'Готово', WAITING_INPUT: 'Ожидает материалы',
  UNKNOWN: 'Требует сверки', API_ACCEPTED: 'Доставку подтвердил MAX', SENDING: 'Отправляется',
};
const payments = {PENDING: 'Ожидает оплаты', PAID: 'Подтверждена', CANCELLED: 'Отменена'};
const tariffActions = {v7_assign_plan: 'Назначен тариф', v7_confirm_payment: 'Оплата подтверждена',
  v7_update_allowance: 'Изменены квота или срок', v7_grant_trial: 'Добавлена бесплатная квота'};
const neutral = '—';
const pageSize = 12;
const money = new Intl.NumberFormat('ru-RU', {style: 'currency', currency: 'RUB', maximumFractionDigits: 2});
const integer = new Intl.NumberFormat('ru-RU');
const moscow = 'Europe/Moscow';
const stamp = new Intl.DateTimeFormat('ru-RU', {dateStyle: 'medium', timeStyle: 'short', timeZone: moscow});
const clock = new Intl.DateTimeFormat('ru-RU', {timeStyle: 'short', timeZone: moscow});
const amount = n => money.format(n);
const micro = n => n == null ? neutral : amount(n / 1e6);
const number = n => n == null ? neutral : integer.format(n);
const parseStamp = value => new Date(Number.isFinite(value) ? value * 1000 :
  String(value).replace(' ', 'T') + (/Z$|[+-]\d\d:\d\d$/.test(value) ? '' : 'Z'));
const date = value => {
  const parsed = parseStamp(value);
  return Number.isNaN(parsed.getTime()) ? neutral : stamp.format(parsed) + ' МСК';
};
const calendarDate = value => {
  const parsed = parseStamp(value);
  if (Number.isNaN(parsed.getTime())) return '';
  const parts = new Intl.DateTimeFormat('en', {timeZone: moscow, year: 'numeric', month: '2-digit',
    day: '2-digit'}).formatToParts(parsed);
  return ['year', 'month', 'day'].map(key => parts.find(part => part.type === key).value).join('-');
};
const endTimestamp = value => value ? Date.parse(value + 'T23:59:59+03:00') / 1000 : null;
const financeReasons = {
  terms_required: 'Установите лимит и срок действия.',
  finance_expired: 'Срок финансового допуска истёк. Продлите допуск.',
  finance_budget_exhausted: 'Доступного остатка не хватает для резерва следующего запроса.',
  finance_paused: 'Диагностика приостановлена владельцем.',
  finance_worker_unavailable: 'Исполнитель финансового допуска недоступен.',
  finance_balance_unconfigured: 'Для панели не настроен доступ к балансу ProxyAPI.',
  finance_balance_unavailable: 'Не удалось прочитать баланс ProxyAPI.',
  finance_balance_mismatch: 'Списание ProxyAPI не совпадает с журналом расходов.',
  finance_provider_limit_mismatch: 'Лимит ключа ProxyAPI не совпадает с финансовым профилем.',
  finance_authority_binding: 'Ключ, база или версия приложения не совпадает с финансовым профилем.',
  unresolved_exposure: 'Есть незавершённые или неопределённые расходы. Требуется сверка.',
  closed_e2e_usage_unconfirmed: 'Данные об использовании от провайдера не подтверждены.',
  finance_confirmation_required: 'Подтвердите действие.',
  finance_stale_revision: 'Другой владелец изменил допуск. Обновите страницу и повторно проверьте условия.',
  finance_invalid_terms: 'Проверьте лимит, остаток для резерва и срок действия.',
  finance_extension_required: 'Новый срок должен быть позже текущего.',
  finance_already_active: 'Допуск уже запущен.',
  activation_requires_both_holds: 'Для запуска сначала приостановите диагностику.',
};
const financeLabel = reason => financeReasons[reason] || 'Финансовая проверка отклонила операцию.';
const yes = value => Number(value) === 1;
const caseState = record => record.status || record.state;
const stateLabel = state => states[state] || 'Состояние не определено';
const enabledLabel = value => value == null ? 'Не настроен' : yes(value) ? 'Открыт' : 'Отозван';
const planName = code => plans.find(p => p.code === code)?.name || (code === 'FIRST_FREE' ? 'Первое обращение' : code) || neutral;
const companyName = c => c.company || c.name;
const categories = {test: 'Тестовые', commercial: 'Коммерческие', internal: 'Внутренние', archived: 'Архивные'};
const categoryOf = c => c.v7_category || 'test';
let directoryMatches = null, accessMatches = null;
const searches = new Map();

const shortCase = id => '№ ' + id.slice(0, 8).toUpperCase();
const offset = {clients: 0, cases: 0};
const companyReads = new Map();
let key = '', accountName = '', managed = false, admin = false;
let currentPage = 'overview', companyCard = null, currentCase = null, caseRequest = 0, urls = [];
let snapshot = null, companies = null, plans = [], finance = null, botHealth = null;

async function api(path, body, blob = false) {
  const response = await fetch(path.slice(1), {
    method: body ? 'POST' : 'GET',
    headers: {Authorization: 'Bearer ' + key, ...(body ? {'Content-Type': 'application/json'} : {})},
    body: body ? JSON.stringify(body) : undefined,
    cache: 'no-store',
    ...((path === '/api/clients' && !body?.request_id || path.startsWith('/api/activity?')) ? {signal: AbortSignal.timeout(20000)} : {}),
  });
  if (!response.ok) {
    if (path === '/api/finance' && response.status === 409) {
      const {error} = await response.json().catch(() => ({}));
      throw Error(financeLabel(error));
    }
    if (path === "/api/clients" && response.status === 409) {
      const {error} = await response.json().catch(() => ({}));
      if (error === "invalid_phone") throw Error("Проверьте номер телефона и код страны.");
      if (error === "phone_conflict") throw Error("Этот номер уже указан в CRM. Откройте существующую карточку и проверьте владельца номера.");
      if (error === "max_conflict" || error === "binding_conflict") throw Error("MAX ID уже привязан к сотруднику или защищён от изменения. Проверьте существующую привязку.");
      if (error === "company_archived") throw Error("Компания в архиве. Сначала верните её из архива.");
      if (error === "archive_test_only") throw Error("Архивировать можно только тестовые компании.");
      if (error === "invalid_category") throw Error("Выберите корректную категорию компании.");
    }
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

function add(tag, text, parent, css) {
  const element = document.createElement(tag);
  if (text !== null && text !== undefined) element.textContent = text;
  if (css) element.className = css;
  parent.append(element);
  return element;
}

function button(label, fn, parent, css) {
  const b = add('button', label, parent, css);
  b.type = 'button';
  b.onclick = safe(fn);
  return b;
}

function field(form, label, name, type, value = '', required = false, max = null) {
  const input = add('input', null, add('label', label, form));
  input.name = name;
  input.type = type;
  input.value = value ?? '';
  input.required = required;
  if (max !== null) input.maxLength = max;
  if (type === 'number') {input.min = '0'; input.max = '10000'; input.step = '1';}
  return input;
}

function formAction(form, label, callback) {
  const submit = form.querySelector('button[type="submit"]') || add('button', label, form);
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
  fillPlans(select, list);
  return select;
}

function fillPlans(select, list, withPrice = true) {
  const selected = select.value;
  select.replaceChildren();
  for (const p of list) {
    const option = add('option', withPrice ? p.name + ' · ' + amount(p.price / 100) : p.name, select);
    option.value = p.code;
  }
  if (list.some(p => p.code === selected)) select.value = selected;
}

function table(parent, headers, rows, emptyText = 'Записей пока нет.') {
  if (!rows.length) {
    add('p', emptyText, parent, 'empty');
    return;
  }
  const t = add('table', null, add('div', null, parent, 'scroll'));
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

function pill(parent, label, tone = '') {
  return add('span', label, parent, ('pill ' + tone).trim());
}
function casePill(parent, state) {
  const tone = ['SENT', 'API_ACCEPTED', 'DELIVERY_ACCEPTED', 'DONE'].includes(state) ? 'good' :
    ['FAILED', 'BLOCKED', 'REJECTED'].includes(state) ? 'bad' :
      /UNKNOWN|WAITING|QUALITY_|HOLD/.test(state || '') ? 'warn' : '';
  return pill(parent, stateLabel(state), tone);
}
function stat(parent, label, value, note = '', style = '') {
  const card = add('article', null, parent, ('stat ' + style).trim());
  add('p', label, card, 'stat-label');
  add('strong', value, card, 'stat-value');
  if (note) add('small', note, card);
}
function information(parent, rows) {
  for (const [label, value] of rows) {
    const row = add('div', null, parent, 'info-row');
    add('span', label, row, 'muted');
    add('strong', value, row, 'numeric');
  }
}
function sectionTitle(parent, label) { return add('h3', label, parent, 'section-label'); }

function pageRows(name, rows, container, render) {
  const last = Math.max(0, Math.ceil(rows.length / pageSize) - 1);
  offset[name] = Math.min(offset[name], last);
  const start = offset[name] * pageSize;
  render(rows.slice(start, start + pageSize));
  container.replaceChildren();
  if (!rows.length) return;
  const update = step => {
    offset[name] += step;
    if (name === 'cases') renderCaseList();
    else renderDirectory();
  };
  if (last > 0) {
    button('Назад', () => update(-1), container).disabled = !offset[name];
    button('Далее', () => update(1), container).disabled = offset[name] >= last;
  }
  add('span', number(start + 1) + '–' + number(Math.min(rows.length, start + pageSize)) + ' из ' + number(rows.length), container);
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
  $('saved').textContent = reply.max_access_sync === 'route_unavailable'
    ? 'Изменение сохранено в CRM. Подключение MAX пока не подтверждено. Откройте карточку компании для повторной проверки.'
    : 'Изменение сохранено в CRM.';
  return reply;
}

function allowed(page) {
  const item = document.querySelector('[data-tab="' + page + '"]');
  return item && !item.hidden;
}

function navigate(page, resetScroll = true) {
  if (!Object.hasOwn(tabs, page) || !allowed(page)) page = 'overview';
  const changed = currentPage !== page;
  currentPage = page;
  if (location.hash !== '#' + page) history.pushState(null, '', '#' + page);
  document.title = tabs[page] + ' · АГРОСКАН V7';
  $('route-name').textContent = tabs[page];
  for (const link of document.querySelectorAll('[data-tab]')) {
    if (link.dataset.tab === page) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  document.querySelectorAll('[data-page]').forEach(section => { section.hidden = section.dataset.page !== page; });
  if (changed && resetScroll) window.scrollTo(0, 0);
  if (page === 'activity' && managed && admin) return refreshActivity();
  if (page === 'access' && managed && !$('access-details').hasChildNodes()) return showSelectedCompany('access');
  if (page === 'payments' && !$('payment-details').hasChildNodes()) return showSelectedCompany('payments');
}

async function loadCompanies(query = "") {
  const collected = [];
  const cursors = new Set();
  let after = null;
  do {
    const data = await crm('directory', {...(after ? {after} : {}), ...(query ? {query} : {})});
    collected.push(...data.companies);
    if (!query) plans = data.plans;
    after = data.next;
    if (after && cursors.has(after)) throw Error('CRM вернула повтор страницы. Обновите каталог.');
    cursors.add(after);
  } while (after);
  return collected;
}

async function showCompanies() {
  companies = await loadCompanies();
  await searchCompanies("clients");
  await searchCompanies("access");
  renderPlans();
  if (finance) renderFinance();
  renderOverview();
}

async function searchCompanies(area) {
  const input = $(area === 'clients' ? 'company-search' : 'access-company-search');
  const query = input.value.trim();
  const marker = {};
  searches.set(area, marker);
  const matches = query ? await loadCompanies(query) : null;
  if (searches.get(area) !== marker || input.value.trim() !== query) return;
  if (area === 'clients') {
    directoryMatches = matches;
    offset.clients = 0;
    renderDirectory();
  } else {
    accessMatches = matches;
    syncCompanySelects();
    if (currentPage === 'access') await showSelectedCompany('access');
  }
}

function renderDirectory() {
  const root = $('company-list');
  root.replaceChildren();
  if (companies === null) {
    add('p', 'Список пока не загружен.', root, 'empty');
    return;
  }
  const category = $('company-category-filter').value;
  const filter = $('company-filter').value;
  const rows = (directoryMatches ?? companies).filter(c => {
    const matchesCategory = category === "all" ? categoryOf(c) !== "archived" : categoryOf(c) === category;
    const status = c.enabled == null ? 'unset' : yes(c.enabled) ? 'enabled' : 'blocked';
    return matchesCategory && (filter === 'all' || filter === status);
  });
  pageRows('clients', rows, $('company-pages'), page => table(root,
    ['Компания', 'Категория', 'Контактное лицо', 'Доступ', ''], page.map(c => [
      td => add('strong', companyName(c), td),
      categories[categoryOf(c)],
      td => {add("strong", c.name || neutral, td); if (c.phone) add("small", c.phone, td);},
      td => pill(td, enabledLabel(c.enabled), c.enabled == null ? '' : yes(c.enabled) ? 'good' : 'warn'),
      td => button('Открыть карточку', () => showCompany(String(c.id), true), td, 'link'),
    ]), 'По этому поиску компаний нет.'));
}

function syncCompanySelects(preferred = '') {
  for (const id of ['access-company', 'manage-access-company', 'payment-company']) {
    const select = $(id);
    const previous = select.value;
    select.replaceChildren();
    const rows = id === 'payment-company' ? companies : (accessMatches ?? companies);
    add('option', 'Выберите компанию', select).value = '';
    for (const [category, label] of Object.entries(categories)) {
      if (id === 'access-company' && category === 'archived') continue;
      const group = (rows || []).filter(c => categoryOf(c) === category);
      if (!group.length) continue;
      const element = add('optgroup', null, select);
      element.label = label;
      for (const c of group) add('option', companyName(c), element).value = String(c.id);
    }
    select.value = [preferred, previous].find(id => [...select.options].some(option => option.value === id)) ||
      select.options[0]?.value || '';
  }
  configureAccess();
}

function configureAccess() {
  const type = $('access-kind').value;
  const trial = type === 'trial', paid = type === 'paid', technical = type === 'technical';
  $('access-phone-label').hidden = technical;
  $('access-phone').required = !technical;
  $('access-phone').disabled = technical;
  $('access-max-label').hidden = !technical;
  $('access-max').required = technical;
  $('access-max').disabled = !technical;
  const offers = plans.filter(p => yes(p.active) && (!paid || Number(p.price) > 0));
  const sel = $('access-plan');
  fillPlans(sel, trial || paid ? offers : [], paid);
  $('access-plan-label').firstChild.textContent = trial ? 'Тариф для бесплатной квоты' : 'Тариф';
  $('access-plan-label').hidden = !(trial || paid);
  $('access-quota-label').hidden = !(trial || paid);
  $('access-expiry-label').hidden = !trial;
  $('access-ref-label').hidden = !paid;
  sel.required = trial || paid;
  sel.disabled = !(trial || paid);
  const quota = $('access-quota');
  quota.required = trial;
  quota.disabled = !trial;
  $('access-expiry').required = trial;
  $('access-expiry').disabled = !trial;
  $('access-ref').required = paid;
  $('access-ref').disabled = !paid;
  if (paid) {
    const plan = plans.find(p => p.code === sel.value);
    quota.value = plan && !yes(plan.v7_unlimited) ? plan.case_limit : '';
  } else if (trial && !Number(quota.value)) quota.value = 1;
  const instruction = 'Клиенту нужно открыть бота и нажать «Поделиться номером телефона».';
  $('access-hint').textContent = technical ? 'Технический доступ доступен только подтверждённым владельцам.' :
    paid ? 'Оплату можно подтвердить в разделе «Оплаты». ' + instruction : instruction;
  return Boolean($('access-company').value) && (!(trial || paid) || offers.length > 0);
}

function renderPlans() {
  const root = $('plan-list');
  root.replaceChildren();
  table(root, ['Тариф', 'Стоимость', 'Обращения', 'Период', 'Состояние'], plans.map(p => [
    td => add('strong', p.name, td), amount(p.price / 100),
    yes(p.v7_unlimited) ? 'Без ограничения' : number(p.case_limit),
    Number(p.duration_months) ? number(p.duration_months) + ' мес.' : 'По квоте',
    td => pill(td, yes(p.active) ? 'Действует' : 'Неактивен', yes(p.active) ? 'good' : ''),
  ]), 'Тарифы CRM пока не загружены.');
}

async function readCompany(company, before = null) {
  return crm('company', {company, ...(before ? {before} : {})});
}

function contactFields(form, c) {
  field(form, 'Компания', 'company_name', 'text', c.company, true, 190);
  field(form, 'Контактное лицо', 'name', 'text', c.name, true, 160);
  field(form, 'Телефон', 'phone', 'tel', c.phone, false, 80);
  field(form, 'Эл. почта', 'email', 'email', c.email, false, 190);
}

function fold(root, title) {
  const panel = add('details', null, root);
  add('summary', title, panel);
  return panel;
}

async function showCompany(company, focus = false, before = null) {
  const root = $('company-view');
  companyCard = company;
  root.hidden = false;
  root.replaceChildren();
  add('p', 'Загружаем карточку…', root, 'empty');
  let data;
  try {
    data = await readCompany(company, before);
  } catch (error) {
    if (companyCard !== company) return;
    await navigate('clients', !focus);
    root.replaceChildren();
    add('p', 'Не удалось загрузить компанию. ' + error.message, root, 'empty');
    button('Повторить загрузку', () => showCompany(company, true, before), root);
    if (focus) root.scrollIntoView({block: 'start'});
    return;
  }
  if (companyCard !== company) return;
  await navigate('clients', !focus);
  root.hidden = false;
  root.replaceChildren();
  const c = data.company;
  const heading = add('div', null, root, 'panel-title');
  const label = add('div', null, heading);
  add('h2', companyName(c), label);
  add('p', [c.name, c.phone, c.email].filter(Boolean).join(' · '), label, 'muted');
  const shortcuts = add('div', null, heading, 'actions');
  button('Доступы', () => openCompanySection('access', company), shortcuts);
  button('Оплаты', () => openCompanySection('payments', company), shortcuts);
  button('Закрыть', () => {companyCard = null; root.hidden = true;}, shortcuts, 'quiet');

  renderEntitlement(root, data);
  if (categoryOf(c) !== 'archived') {
    const edit = add('form', null, fold(root, 'Изменить компанию и основной контакт'), 'form-grid');
    contactFields(edit, c);
    formAction(edit, 'Сохранить контакт', async values => {
      await crm('update_company', {company, ...values}, true);
      await showCompanies();
      await showCompany(company);
    });
  }
  renderMembers(root, data, () => showCompany(company));
  renderPaymentPanel(root, data, () => showCompany(company), next => showCompany(company, false, next));
  sectionTitle(root, 'История изменений тарифов и квот');
  renderTariffHistory(root, data.tariff_history);
  renderQuotaHistory(root, data.quota_history);
  sectionTitle(root, 'Обращения компании');
  renderCases(root, data.cases, false);
  add('p', costLine(data.finance?.totals), root, 'hint block-gap');
  if (focus) root.scrollIntoView({block: 'start'});
}

function renderEntitlement(root, data) {
  const e = data.entitlement;
  const active = yes(data.company.enabled);
  const values = add('div', null, root, 'detail-grid');
  stat(values, 'Доступ компании', categoryOf(data.company) === 'archived' ? 'В архиве' : active ? 'Открыт' : 'Отозван', categories[categoryOf(data.company)] + ' · ' + planName(e.plan), 'compact');
  stat(values, 'Остаток', e.unlimited ? 'Без ограничения' : number(e.remaining), 'Использовано ' + number(e.used), 'compact');
  stat(values, 'Действует до', date(e.expires_at), '', 'compact');
}

function renderMembers(root, data, reload) {
  const company = String(data.company.id);
  const active = yes(data.company.enabled);
  const heading = add('div', null, root, 'panel-title block-gap');
  add('h3', 'Сотрудники и MAX', heading);
  const category = categoryOf(data.company);
  if (category === 'archived') {
    button('Вернуть из архива', async () => {
      await crm('restore_company', {company}, true);
      $('company-category-filter').value = 'test';
      await showCompanies();
      await reload();
    }, heading);
  } else {
    const select = add('select', null, add('label', 'Категория', heading));
    for (const [value, label] of Object.entries(categories)) {
      if (value !== 'archived') add('option', label, select).value = value;
    }
    select.value = category;
    button('Сохранить категорию', async () => {
      await crm('company_category', {company, category: select.value}, true);
      await showCompanies();
      await reload();
    }, heading);
    if (category === 'test') button('В архив', async () => {
      if (!confirm('Архивировать тестовую компанию? Доступ всех сотрудников будет закрыт, история сохранится.')) return;
      await crm('archive_company', {company}, true);
      $('company-category-filter').value = 'archived';
      await showCompanies();
      await reload();
    }, heading, 'danger');
  }
  if (category !== 'archived') button(active ? 'Отозвать доступ компании' : 'Восстановить доступ компании', async () => {
    if (active && !confirm('Отозвать доступ для всей компании?')) return;
    await crm('company_access', {company, enabled: !active}, true);
    await showCompanies();
    await reload();
  }, heading, active ? 'danger' : '');

  function employee(parent, record) {
    const form = add('form', null, parent, 'form-grid');
    field(form, 'Имя', 'name', 'text', record?.contact_name, true, 160);
    const phone = field(form, 'Телефон', 'phone', 'tel', record?.phone, !record, 80);
    phone.readOnly = Boolean(record?.max_user && record?.phone);
    field(form, 'Эл. почта', 'email', 'email', record?.email, false, 190);
    const tech = field(form, 'Технический доступ владельца', 'technical', 'checkbox');
    tech.checked = yes(record?.technical);
    tech.disabled = !record?.max_user;
    formAction(form, record ? 'Сохранить сотрудника' : 'Добавить сотрудника', async values => {
      await crm('employee', {company, ...(record ? {employee: String(record.id)} : {}),
        ...values, max_user: record?.max_user ? String(record.max_user) : null, technical: tech.checked}, true);
      await reload();
    });
  }

  const routes = {
    no_max: 'Требуется привязка MAX', awaiting_phone: 'Ждём подтверждения номера в MAX', crm_disabled: 'Отозван в CRM',
    local_block: 'Заблокирован в V7', not_routed: 'Не подключён к V7',
    expired: 'Допуск V7 истёк', routed: 'Подключён к V7', crm_configured: 'Настроен в CRM',
    awaiting_entitlement: 'Ожидает действующего тарифа', quota_exhausted: 'Квота исчерпана',
    financial_hold: 'Подключение ждёт финансового допуска', capacity_reached: 'Лимит участников достигнут',
    binding_conflict: 'MAX ID закреплён за другой компанией', route_unavailable: 'Подключение MAX пока недоступно',
  };
  const search = field(root, 'Поиск сотрудников', 'member-search', 'search', '', false, 100);
  search.placeholder = 'Имя или телефон';
  const list = add('div', null, root);
  const render = () => {
    list.replaceChildren();
    const query = search.value.trim().toLocaleLowerCase('ru');
    const digits = query.replace(/[^0-9]/g, '').replace(/^8([0-9]{10})$/, '7$1');
    const members = data.members.filter(member => {
      const phone = String(member.phone || '');
      return !query || String(member.contact_name || '').toLocaleLowerCase('ru').includes(query)
        || phone.includes(query) || (/^[+0-9 ().-]+$/.test(query) && digits
            && phone.replace(/[^0-9]/g, '').replace(/^8([0-9]{10})$/, '7$1').includes(digits));
    });
    table(list, ['Сотрудник', 'Телефон', 'MAX ID', 'Доступ в MAX', 'Управление'], members.map(member => [
    td => {
      add('strong', member.contact_name || 'Сотрудник CRM', td);
      if (yes(member.technical)) add('small', 'Технический доступ владельца', td);
    },
    member.phone || neutral,
    member.max_user || 'Не привязан',
    td => pill(td, routes[member.v7_route] || 'Статус уточняется', member.v7_route === 'routed' ? 'good' : 'warn'),
    td => {
      if (category === 'archived') {add('span', 'В архиве', td); return;}
      button(yes(member.active) ? 'Отозвать' : 'Восстановить', async () => {
        if (yes(member.active) && !confirm('Отозвать доступ этого сотрудника?')) return;
        await crm('employee_access', {company, employee: String(member.id), enabled: !yes(member.active)}, true);
        await reload();
      }, td, 'link');
      employee(fold(td, 'Редактировать'), member);
    },
  ]), 'Сотрудники не найдены.');
  };
  search.oninput = render;
  render();
  if (category !== 'archived') employee(fold(root, 'Добавить сотрудника по телефону'));
}

function grantForm(root, company, reload) {
  const active = plans.filter(p => yes(p.active));
  if (!active.length) return;
  const trial = add('form', null, fold(root, 'Выдать бесплатные обращения'), 'form-grid');
  choices(trial, 'Тариф CRM для бесплатной квоты', active);
  field(trial, 'Количество обращений', 'quota', 'number', '1', true).min = '1';
  field(trial, 'Действует по, МСК', 'expiry', 'date', '', true);
  formAction(trial, 'Выдать бесплатно', async v => {
    await crm('grant_trial', {company, plan: v.plan, quota: Number(v.quota), expires_at: endTimestamp(v.expiry)}, true);
    await reload();
  });
}

function renderPaymentPanel(root, data, reload, page, title = true) {
  const company = String(data.company.id);
  if (title) sectionTitle(root, 'Оплаты, тариф и квота');
  if (categoryOf(data.company) !== 'archived') grantForm(root, company, reload);
  const paid = plans.filter(p => yes(p.active) && Number(p.price) > 0);
  if (paid.length && categoryOf(data.company) !== 'archived') {
    const assign = add('form', null, fold(root, 'Назначить тариф или продлить подписку'), 'form-grid');
    choices(assign, 'Платный тариф', paid);
    field(assign, 'Номер счёта или ссылка учёта', 'reference', 'text', '', true, 190);
    const renewal = field(assign, 'Продлить ранее оплаченный период', 'renewal', 'checkbox');
    formAction(assign, 'Создать ожидающую оплату', async v => {
      await crm('assign_plan', {company, plan: v.plan, reference: v.reference, renewal: renewal.checked}, true);
      await reload();
    });
  }
  const ledger = add('div', null, root, 'block-gap');
  table(ledger, ['Тариф / основание', 'Сумма и статус', 'Период', 'Квота', 'Действия'], data.payments.map(p => [
    td => {add('strong', p.plan_name, td); if (p.reference) add('small', p.reference === 'V7_TRIAL' ? 'Пробный доступ' : p.reference, td);},
    td => {add('strong', amount(p.amount / 100), td, 'numeric'); add('div', null, td, 'payment-status');
      pill(td.lastElementChild, payments[p.status] || 'Статус не определён', p.status === 'PAID' ? 'good' : p.status === 'PENDING' ? 'warn' : '');},
    td => {add('span', date(p.period_start), td); add('small', 'До ' + date(p.expires_at), td);},
    yes(p.v7_unlimited) ? 'Без ограничения' : number(p.used_cases) + ' / ' + number(p.case_limit),
    td => {
      if (p.status === 'PENDING') {
        const form = add('form', null, fold(td, 'Подтверждение'), 'form-grid');
        field(form, 'Оплата действительно получена', 'received', 'checkbox').required = true;
        formAction(form, 'Подтвердить оплату', async () => {
          await crm('confirm_payment', {company, payment: String(p.id), received: true}, true);
          await reload();
        });
      }
      if (p.status === 'PAID') {
        const form = add('form', null, fold(td, 'Квота и срок'), 'form-grid');
        const expiry = calendarDate(p.expires_at);
        if (!yes(p.v7_unlimited)) field(form, 'Общий лимит', 'quota', 'number', p.case_limit, true).min = p.used_cases;
        field(form, 'Действует по, МСК', 'expiry', 'date', expiry);
        formAction(form, 'Сохранить', async v => {
          const until = v.expiry === expiry && expiry
            ? parseStamp(p.expires_at).getTime() / 1000 : endTimestamp(v.expiry);
          await crm('update_allowance', {company, payment: String(p.id), quota: v.quota === undefined ? null : Number(v.quota), expires_at: until}, true);
          await reload();
        });
      }
    },
  ]), 'В этой компании ещё нет оплат и начислений.');
  if (data.payment_next) button('Ранние платежи', () => page(data.payment_next), root);
}

function renderTariffHistory(root, rows = []) {
  const actor = row => {
    try { return JSON.parse(row.details)?.actor || neutral; }
    catch { return neutral; }
  };
  table(root, ['Дата', 'Действие', 'Владелец'], rows.map(row =>
    [date(row.created_at), tariffActions[row.action] || 'Изменение тарифа', actor(row)]), 'История изменения тарифов пока пуста.');
}

async function openCompanySection(area, company) {
  if (area === 'access' && $('access-company-search').value) {
    $('access-company-search').value = '';
    accessMatches = null;
    searches.delete('access');
    syncCompanySelects();
  }
  $(area === 'access' ? 'manage-access-company' : 'payment-company').value = company;
  companyReads.set(area, null);
  const root = $(area === 'access' ? 'access-details' : 'payment-details');
  root.replaceChildren();
  if (currentPage === area) await showSelectedCompany(area);
  else await navigate(area);
}

async function showSelectedCompany(area, before = null) {
  const access = area === 'access';
  const company = $(access ? 'manage-access-company' : 'payment-company').value;
  const root = $(access ? 'access-details' : 'payment-details');
  const request = {};
  companyReads.set(area, request);
  root.replaceChildren();
  if (!company) {
    add('p', 'Выберите компанию из CRM.', root, 'empty');
    return;
  }
  add('p', 'Загружаем карточку…', root, 'muted');
  let data;
  try {
    data = await readCompany(company, before);
  } catch (error) {
    if (companyReads.get(area) !== request) return;
    root.replaceChildren();
    add('p', 'Не удалось загрузить компанию.', root, 'empty');
    throw error;
  }
  if (companyReads.get(area) !== request) return;
  const reload = () => showSelectedCompany(area);
  root.replaceChildren();
  renderEntitlement(root, data);
  if (access) {
    renderMembers(root, data, reload);
    button('Оплаты, квоты и продления', () => openCompanySection('payments', company), root);
  } else {
    renderPaymentPanel(root, data, reload, next => showSelectedCompany(area, next), false);
    sectionTitle(root, 'История изменений');
    renderTariffHistory(root, data.tariff_history);
    renderQuotaHistory(root, data.quota_history);
  }
}

async function createAccess(v) {
  if (!configureAccess()) throw Error('Выберите компанию и действующий тариф.');
  const company = v.company, tech = v.kind === 'technical';
  const data = await readCompany(company);
  if (!yes(data.company.enabled)) throw Error('Сначала восстановите доступ компании в карточке.');
  if (tech) {
    const member = data.members.find(m => m.max_user && String(m.max_user) === v.max_user);
    if (member && !yes(member.active)) throw Error('Восстановите доступ владельца в таблице сотрудников.');
    await crm('employee', {company, name: v.name, max_user: v.max_user, technical: true,
      ...(member ? {employee: String(member.id), email: member.email || '', phone: member.phone || ''} : {})}, true);
  } else {
    const plan = v.kind === 'trial' ? {plan: v.plan, quota: Number(v.quota), expires_at: endTimestamp(v.expiry)} :
      v.kind === 'paid' ? {plan: v.plan, reference: v.reference} : {};
    const result = await crm('provision_phone', {company, name: v.name, phone: v.phone, kind: v.kind, ...plan}, true);
    if (result.phone_pending) {
      $('saved').textContent = 'Доступ сохранён в CRM. Клиенту нужно подтвердить номер в MAX.';
    }
  }
  $('access-form').reset();
  $('access-company').value = company;
  $('manage-access-company').value = company;
  configureAccess();
  await showSelectedCompany('access');
}

function costLine(f) {
  if (!f) return 'Расходы пока недоступны.';
  return 'Подтверждено ' + micro(f.confirmed_micro) + ' · Без сверки ' + micro(f.reported_unreconciled_micro) +
    ' · Резерв ' + micro(f.reserved_micro) + ' · Неопределённые операции ' + micro(f.unknown_micro);
}

async function showFinance() {
  finance = await crm('metrics');
  renderFinance();
  renderOverview();
}

function renderQuotaHistory(root, history) {
  if (!history) return;
  sectionTitle(root, 'История списаний квоты');
  const authoritative = history.source === 'crm';
  if (!authoritative) add('p', 'Показаны подтверждения обращений V7. Источник списания и операции старой CRM в этой выгрузке недоступны.', root, 'hint');
  if (history.truncated) add('p', 'Показаны последние 100 записей.', root, 'hint');
  table(root, ['Обращение', 'Учёт', 'Дата'], history.entries.map(row => [
    td => {
      if (row.v7_case && snapshot?.cases.some(item => item.id === row.v7_case)) {
        button(shortCase(row.v7_case), () => show(row.v7_case, true), td, 'link');
        add('small', 'CRM № ' + row.crm_case, td);
      } else add('span', 'CRM № ' + row.crm_case, td);
    },
    authoritative ? (yes(row.is_free) ? 'Первое бесплатное обращение' : 'Тариф или бесплатный пакет CRM') : 'CRM подтвердила учёт V7',
    row.confirmed_at ? date(row.confirmed_at) : date(row.case_created) + ' · создано',
  ]), 'Подтверждённых записей пока нет.');
}

function renderFinanceControl() {
  const root = $('finance-control');
  const control = snapshot?.finance_control;
  root.hidden = !managed || !admin || !control;
  if (root.hidden) return;
  root.replaceChildren();
  add('h2', 'Финансовый допуск Qwen', root);
  if (!control.enabled) {
    add('p', financeLabel('finance_worker_unavailable'), root, 'hint');
    return;
  }
  information(add('div', null, root, 'info-list block-gap'), [
    ['Статус', control.active ? 'Диагностика разрешена' : 'Диагностика приостановлена'],
    ['Баланс ключа ProxyAPI', micro(control.balance_remaining)],
    ['Последнее чтение баланса', date(control.balance_at)],
    ['Последняя сверка с журналом', date(control.verified_at)],
    ['Расход по данным ProxyAPI', micro(control.balance_used)],
    ['Общий лимит допуска', micro(control.limit_micro)],
    ['Учитываемые расходы и резервы', micro(control.retained_micro)],
    ['Доступно по допуску', micro(control.headroom_micro)],
    ['Срок действия', date(control.expires)],
  ]);
  if (control.balance_error) add('p', financeLabel(control.balance_error), root, 'hint');
  if (control.reasons.length) {
    const list = add('ul', null, root, 'hint');
    control.reasons.forEach(reason => add('li', financeLabel(reason), list));
  }
  async function send(action, extra = {}) {
    await api('/api/finance', action === 'refresh' ? {action} :
      {action, ...extra, confirm: true, revision: control.revision});
    applyStatus(await api('/api/status'));
    await showFinance();
  }
  const buttons = add('div', null, root, 'actions block-gap');
  button('Сверить баланс', () => send('refresh'), buttons);
  button('Приостановить', () => {
    if (confirm('Приостановить диагностику и отправку? Уже начатый запрос может завершиться и быть оплачен.')) return send('pause');
  }, buttons).disabled = !control.active && Boolean(snapshot.holds.inference_hold && snapshot.holds.delivery_hold);
  button('Запустить диагностику', () => {
    if (confirm('Разрешить платную диагностику Qwen до ' + date(control.expires) +
                ' в пределах общего лимита ' + micro(control.limit_micro) + '?')) return send('start');
  }, buttons, 'primary').disabled = control.active || control.limit_micro == null ||
    ['finance_expired', 'finance_worker_unavailable', 'finance_balance_unconfigured',
      'finance_budget_exhausted', 'unresolved_exposure'].some(reason => control.reasons.includes(reason));
  const form = add('form', null, root, 'form-grid block-gap');
  field(form, 'Общий лимит в рублях', 'rubles', 'number',
    control.limit_micro == null ? '' : control.limit_micro / 1e6, true).step = '0.01';
  field(form, 'Действует по, МСК', 'expiry', 'date', calendarDate(control.expires), true);
  add('p', 'Лимит включает прежние расходы и резервы. Срок до 7 суток. Сохранение условий приостанавливает диагностику до отдельного запуска.', form, 'hint wide');
  const actions = add('div', null, form, 'actions wide');
  for (const [action, label] of [['configure', 'Сохранить лимит и срок'], ['extend', 'Продлить допуск']]) {
    const submit = add('button', label, actions);
    submit.type = 'submit';
    submit.value = action;
    submit.disabled = action === 'extend' && control.expires == null;
  }
  form.onsubmit = safe(async event => {
    event.preventDefault();
    const values = new FormData(form);
    const expires = endTimestamp(values.get('expiry'));
    const rubles = String(values.get('rubles'));
    if (!confirm('Сохранить лимит ' + amount(Number(rubles)) + ' до ' + date(expires) +
                 ' и оставить диагностику приостановленной?')) return;
    const submit = event.submitter;
    submit.disabled = true;
    try {
      await send(submit.value, {rubles, expires});
    } finally {
      submit.disabled = false;
    }
  });
}

function renderFinance() {
  const box = $('finance');
  box.replaceChildren();
  if (!finance) {
    add('p', 'Сводка CRM пока не загружена.', box, 'empty');
    return;
  }
  const m = finance.metrics, f = finance.finance, costs = f.totals;
  const tiles = add('div', null, box, 'stat-grid');
  stat(tiles, 'Подтверждённая выручка', amount(m.revenue_kopeks / 100), 'Оплаты по данным CRM');
  stat(tiles, 'Подтверждённые расходы AI', micro(costs.confirmed_micro), 'По сверенным вызовам');
  stat(tiles, 'Выручка за вычетом AI', micro(f.revenue_minus_ai_micro), 'По сверенным данным');
  stat(tiles, 'Остаток бюджета', micro(f.provider_remaining_micro), 'Лимит ключа ProxyAPI', 'accent');

  const split = add('div', null, box, 'split block-gap');
  const budget = add('section', null, split, 'panel');
  add('h2', 'Расходы и резервы', budget);
  if (f.proof_verification_failed) {
    add('p', 'Часть операций требует сверки. Их суммы сохранены в неопределённых расходах.', budget, 'hint');
  }
  const spend = add('div', null, budget, 'info-list block-gap');
  information(spend, [
    ['Расходы по ответам провайдера без сверки', micro(costs.reported_unreconciled_micro)],
    ['Открытый резерв', micro(costs.reserved_micro)],
    ['Сумма по неопределённым операциям', micro(costs.unknown_micro)],
    ['Средняя себестоимость AI на доставленное обращение', micro(f.confirmed_average_micro)],
  ]);
  const funnel = add('section', null, split, 'panel');
  add('h2', 'Клиенты CRM', funnel);
  information(add('div', null, funnel, 'info-list block-gap'), [
    ['Платные компании', number(m.paid_companies)],
    ['Компании только с бесплатными обращениями', number(m.free_companies)],
    ['Действующие подписки', number(m.active_subscriptions)],
    ['Перешли с бесплатного доступа на оплату', number(m.converted_companies) + ' из ' + number(m.trial_companies)],
  ]);
  const businesses = add('section', null, box, 'panel block-gap');
  add('h2', 'Расходы по компаниям', add('div', null, businesses, 'panel-title'));
  table(businesses, ['Компания', 'Подтверждено', 'Без сверки', 'Резерв', 'Неопределённые'], Object.entries(f.by_company).map(([id, cost]) => [
    td => id === 'unbound' ? add('span', 'Без привязки', td) : button(
      companyName(companies?.find(c => String(c.id) === id) || {name: 'Компания № ' + id}),
      () => showCompany(id, true), td, 'link'),
    micro(cost.confirmed_micro), micro(cost.reported_unreconciled_micro), micro(cost.reserved_micro), micro(cost.unknown_micro),
  ]), 'Расходов по компаниям пока нет.');
}

function renderOverview() {
  if (!snapshot) return;
  const target = $('overview-metrics');
  target.replaceChildren();
  const m = finance?.metrics;
  const f = finance?.finance;
  stat(target, 'Активные клиенты', number(companies?.filter(c => yes(c.enabled)).length));
  stat(target, 'Бесплатные компании', number(m?.free_companies));
  stat(target, 'Платные компании', number(m?.paid_companies));
  stat(target, 'Обращения V7', number(snapshot.cases.length));
  stat(target, 'Активные подписки', number(m?.active_subscriptions));
  stat(target, 'Выручка', m ? amount(m.revenue_kopeks / 100) : neutral, 'Подтверждённые оплаты');
  stat(target, 'Расходы AI', micro(f?.totals.confirmed_micro), 'Сверенные списания');
  stat(target, 'Остаток бюджета', micro(f?.provider_remaining_micro), 'По данным ProxyAPI', 'accent');
  const status = $('bot-status');
  status.textContent = botHealth?.label || 'Проверяется';
  status.className = 'pill ' + (botHealth?.tone || '');
  const ready = snapshot.queue.filter(row => row.state === 'READY').reduce((n, row) => n + row.count, 0);
  const running = snapshot.queue.filter(row => row.state === 'RUNNING').reduce((n, row) => n + row.count, 0);
  $('queue-brief').textContent = 'В очереди ' + number(ready) + ' · В работе ' + number(running);
  $('as-of').textContent = 'Обновлено в ' + clock.format(new Date()) + ' МСК';
  $('recent-cases').replaceChildren();
  renderCases($('recent-cases'), snapshot.cases.slice(0, 5), false);

  const activity = $('case-activity');
  activity.replaceChildren();
  const stages = [
    ['Доставлены', row => ['SENT', 'DELIVERY_ACCEPTED'].includes(row.state), ''],
    ['Ждут материалов', row => ['QUALITY_CLARIFY', 'QUALITY_PAUSED'].includes(row.state), 'warn'],
    ['Требуют проверки', row => /HOLD|FAILED|UNKNOWN|BLOCKED|REJECTED/.test(row.state), 'warn'],
  ];
  const summarized = stages.map(([label, matches, tone]) => ({label, count: snapshot.cases.filter(matches).length, tone}));
  summarized.push({label: 'Прочие', count: snapshot.cases.length - summarized.reduce((n, row) => n + row.count, 0)});
  if (!snapshot.cases.length) {
    add('p', 'Обращений пока нет.', activity, 'empty');
    return;
  }
  for (const {label, count, tone} of summarized) {
    const row = add('div', null, activity, 'activity-line');
    add('span', label, row);
    const track = add('div', null, row, 'track');
    track.setAttribute('aria-hidden', 'true');
    add('span', null, track, tone).style.width = (100 * count / snapshot.cases.length) + '%';
    add('strong', number(count), row, 'numeric');
  }
}

async function checkBot() {
  try {
    const response = await fetch('../health', {cache: 'no-store', signal: AbortSignal.timeout(4500)});
    if (response.status === 404) botHealth = {label: 'Нет данных', tone: ''};
    else if (response.ok && (await response.json()).status === 'ok') botHealth = {label: 'Доступна', tone: 'good'};
    else botHealth = {label: 'Требует проверки', tone: 'warn'};
  } catch {
    botHealth = {label: 'Нет ответа', tone: 'warn'};
  }
  renderOverview();
  renderSystem();
}

function renderCases(root, items, updated = true) {
  const headers = updated ? ['Номер', 'Статус', 'Создано', 'Обновлено'] : ['Номер', 'Статус', 'Создано'];
  table(root, headers, items.map(c => [
    td => {
      const link = button(shortCase(c.id), () => show(c.id, true), td, 'link');
      link.title = c.id;
    },
    td => casePill(td, caseState(c)),
    date(c.created), ...(updated ? [date(c.updated)] : []),
  ]), 'Обращений по этим условиям нет.');
}

function renderCaseList() {
  const root = $('cases');
  root.replaceChildren();
  const stage = $('case-filter').value;
  const query = $('case-search').value.trim().toLowerCase().replace(/^№\s*/, '');
  const rows = (snapshot?.cases || []).filter(c => (!stage || stage === caseState(c)) && (!query || c.id.toLowerCase().includes(query)));
  pageRows('cases', rows, $('case-pages'), items => renderCases(root, items));
}

function resetImages() {
  urls.forEach(URL.revokeObjectURL);
  urls = [];
  $('photos').replaceChildren();
  $('archive-photos').replaceChildren();
  $('pdf').removeAttribute('src');
  $('pdf-preview').hidden = true;
  $('pdf-preview').open = false;
  $('pdf-link').removeAttribute('href');
  $('pdf-link').hidden = true;
}

async function show(id, focus = false) {
  const request = ++caseRequest;
  await navigate('cases', !focus);
  const panel = $('case-view');
  panel.hidden = false;
  resetImages();
  $('case-facts').replaceChildren();
  $('actions').replaceChildren();
  $('technical-case').textContent = 'Загружаем диагностику обращения…';
  $('raw-case').hidden = true;
  $('case-title').textContent = 'Обращение ' + shortCase(id);
  $('detail').textContent = 'Загружаем материалы…';
  if (focus) panel.scrollIntoView({block: 'start'});
  let c;
  try {
    c = await api('/api/cases/' + id);
  } catch (error) {
    if (request === caseRequest) $('detail').textContent = 'Не удалось загрузить обращение.';
    throw error;
  }
  if (request !== caseRequest) return;
  currentCase = id;
  const delivery = c.deliveries.at(-1);
  stat($('case-facts'), 'Статус', stateLabel(caseState(c)), '', 'compact');
  stat($('case-facts'), 'Доставка', delivery ? (delivery.receipt ? 'Подтверждена' : stateLabel(delivery.state)) : 'Ожидает отправки', '', 'compact');
  stat($('case-facts'), 'Сверенные расходы AI', micro(c.finance?.confirmed_micro), c.crm?.charged ? 'Квота учтена' : '', 'compact');

  const detail = $('detail');
  detail.replaceChildren();
  const sections = [
    ['Наблюдения', c.evidence?.observations?.observations?.map(x => x.text)],
    ['Диагностические гипотезы', c.evidence?.assessment?.hypotheses?.map(x => x.label)],
    ['Следующие шаги', c.evidence?.recommendations?.map(x => x.text)],
  ];
  renderEvidence(sections, detail);
  if (!detail.hasChildNodes()) add('p', 'Диагностические материалы пока не готовы.', detail, 'muted');

  async function displayPhoto(photo, parent, index) {
    const frame = add('figure', null, parent);
    frame.hidden = true;
    const image = add('img', null, frame);
    image.alt = 'Фотография обращения ' + index;
    add('figcaption', 'Фотография ' + index, frame);
    try {
      const blob = await api('/api/cases/' + id + '/photos/' + photo.id, null, true);
      if (request !== caseRequest) return;
      const url = URL.createObjectURL(blob);
      urls.push(url);
      image.src = url;
      frame.hidden = false;
    } finally {
      if (frame.hidden) frame.remove();
    }
  }
  const snapshots = c.photos || c.evidence?.photos || [];
  const archive = snapshots.filter(item => item.archived);
  if (archive.length) {
    const photos = fold($('archive-photos'), 'Архив материалов · ' + archive.length);
    const list = add('div', null, photos, 'actions');
    const gallery = add('div', null, photos, 'photo-grid');
    archive.forEach((photo, i) => button('Снимок ' + (i + 1), async event => {
      const b = event.currentTarget;
      b.disabled = true;
      try {
        await displayPhoto(photo, gallery, i + 1);
        b.hidden = true;
      } finally {
        b.disabled = false;
      }
    }, list));
  }
  const report = c.reports.at(-1);
  renderCaseTools(c, id, report);
  const current = snapshots.filter(item => !item.archived);
  const tasks = current.map((photo, i) => displayPhoto(photo, $('photos'), i + 1));
  if (report) tasks.push((async () => {
    const blob = await api('/api/reports/' + report.id, null, true);
    if (request !== caseRequest) return;
    const url = URL.createObjectURL(blob);
    urls.push(url);
    $('pdf').src = url;
    $('pdf-link').href = url;
    $('pdf-link').hidden = false;
    $('pdf-preview').hidden = false;
  })());
  await Promise.all(tasks);
  if (focus && request === caseRequest && currentPage === 'cases') panel.scrollIntoView({block: 'start'});
}

function renderEvidence(sections, root) {
  for (const [label, items] of sections) {
    if (!items?.length) continue;
    sectionTitle(root, label);
    const list = add('ul', null, root);
    for (const item of items) add('li', item, list);
  }
}

function renderCaseTools(c, id, report) {
  $('raw-case').hidden = false;
  $('rawdetail').textContent = JSON.stringify(c, null, 2);
  const reason = c.evidence?.quality_gate?.reason;
  $('technical-case').textContent = shortCase(id) + ' · ' + stateLabel(caseState(c)) +
    (c.crm?.error ? ' · Ошибка CRM ' + c.crm.error : '') + (reason ? ' · Решение проверки ' + reason : '');
  const actions = $('actions');
  if (!managed) {
    if (report && c.state === 'AWAITING_APPROVAL') for (const [code, label] of [['approve', 'Одобрить'], ['reject', 'Отклонить']]) {
      button(label, () => command({command: code, report_id: report.id}, id), actions);
    }
    if (c.state === 'REJECTED') button('Новая редакция', () => command({command: 'revise', case_id: id}, id), actions);
    if (['BLOCKED', 'FAILED'].includes(c.state)) button('Безопасный повтор', () => command({command: 'retry', case_id: id}, id), actions);
    c.deliveries.filter(d => d.state === 'UNKNOWN').forEach(d =>
      button('Сверить подтверждение', () => command({command: 'reconcile', outbox_id: d.id}, id), actions));
  }
  if (managed && c.technical_recovery && admin) button('Восстановить подтверждённый сбой', () => {
    if (confirm('Продолжить то же обращение? Разрешённый запрос учитывается в финансовом лимите.')) {
      return command({command: 'technical_retry', case_id: id}, id);
    }
  }, actions);
}

function renderSystem() {
  if (!snapshot) return;
  const root = $('system-metrics');
  root.replaceChildren();
  stat(root, 'Служба бота', botHealth?.label || 'Проверяется', '', 'compact');
  stat(root, 'База данных', snapshot.database === 'ok' ? 'Исправна' : 'Требует проверки', '', 'compact');
  stat(root, 'Вычисления', snapshot.holds.inference_hold || snapshot.finance_control?.enabled && !snapshot.finance_control.active ? 'Приостановлены' : 'По допуску', '', 'compact');
  stat(root, 'Отправка', snapshot.holds.delivery_hold || snapshot.finance_control?.enabled && !snapshot.finance_control.active ? 'Приостановлена' : 'По допуску', '', 'compact');
  $('rawstatus').textContent = JSON.stringify({...snapshot, cases: undefined}, null, 2);
  $('system-queue').replaceChildren();
  table($('system-queue'), ['Этап', 'Состояние', 'Количество'], snapshot.queue.map(row => [
    stateLabel(row.stage), td => casePill(td, row.state), number(row.count),
  ]), 'Заданий пока нет.');
  const errors = $('system-errors');
  errors.replaceChildren();
  const control = snapshot.finance_control;
  if (control?.reasons?.length) information(errors, control.reasons.map(reason => [
    'Финансовый допуск', financeLabel(reason),
  ]));
  if (control?.balance_error && !control.reasons.includes(control.balance_error)) {
    information(errors, [['Последняя сверка ProxyAPI', financeLabel(control.balance_error)]]);
  }
  if (control?.enabled && !control.active && snapshot.holds.inference_hold === 0) {
    information(errors, [['Вычисления', 'Заблокированы проверкой финансового допуска.']]);
  }
  if (snapshot.commercial) information(errors, [
    ['Ожидает синхронизации с CRM', number(snapshot.commercial.crm_pending)],
    ['Ошибки синхронизации', number(snapshot.commercial.crm_errors.reduce((n, row) => n + row.count, 0))],
  ]);
  if (snapshot.workers?.length) {
    const labels = {idle: 'Ожидает задания', running: 'Работает', stopped: 'Остановлен', error: 'Ошибка', starting: 'Запускается'};
    information(errors, snapshot.workers.map(w => ['Исполнитель ' + w.name, labels[w.phase] || 'Состояние в журнале']));
  }
}

function renderSettings() {
  const identity = $('settings-account');
  identity.replaceChildren();
  information(identity, [['Учётная запись', accountName], ['Роль', admin ? 'Администратор' : 'Оператор']]);
  const connections = $('settings-connections');
  connections.replaceChildren();
  information(connections, [['Версия панели', snapshot.version], ['Клиентские операции', managed ? 'CRM' : 'Автономный режим'],
    ['Вход', 'Ключ доступа на текущий сеанс']]);
}

function applyStatus(s) {
  snapshot = s;
  managed = s.managed;
  admin = s.account.role === 'admin';
  accountName = s.account.name;
  $('account').textContent = admin ? 'Администратор' : 'Оператор';
  $('account').title = accountName;
  $('avatar').textContent = accountName.charAt(0).toUpperCase();
  document.querySelectorAll('[data-admin]').forEach(item => {item.hidden = !admin;});
  document.querySelectorAll('[data-crm]').forEach(item => {item.hidden = !managed || !admin;});
  $('crm-access').hidden = !managed || !admin;
  $('legacy-access').hidden = managed || !admin;
  document.querySelectorAll('[data-hold]').forEach(item => {
    item.hidden = !admin || managed && (item.dataset.hold.endsWith('false') || s.finance_control?.enabled);
  });
  const selected = $('case-filter').value;
  $('case-filter').replaceChildren();
  add('option', 'Все состояния', $('case-filter')).value = '';
  for (const state of [...new Set(s.cases.map(caseState))]) add('option', stateLabel(state), $('case-filter')).value = state;
  $('case-filter').value = [...$('case-filter').options].some(o => o.value === selected) ? selected : '';
  renderCaseList();
  renderOverview();
  renderSystem();
  renderFinanceControl();
  renderSettings();
}

async function refresh(initial = false) {
  applyStatus(await api('/api/status'));
  if (initial) {
    $('sign-in').hidden = true;
    $('shell').hidden = false;
  }
  const result = await Promise.allSettled(managed && admin ? [showCompanies(), showFinance(), checkBot()] : [checkBot()]);
  await navigate(location.hash.slice(1) || 'overview', initial);
  if (!initial && ['access', 'payments'].includes(currentPage) && managed && admin) {
    await showSelectedCompany(currentPage);
  }
  const failure = result.find(item => item.status === 'rejected');
  if (failure) throw failure.reason;
}

async function command(data, caseId) {
  await api('/api/command', data);
  await refresh();
  if (caseId) {
    await show(caseId);
    await navigate('system');
  }
  $('saved').textContent = 'Действие выполнено.';
}

$('login').onsubmit = async event => {
  event.preventDefault();
  const button = $('login').querySelector('button');
  button.disabled = true;
  $('login-error').textContent = '';
  key = $('token').value;
  $('token').value = '';
  try {
    await refresh(true);
  } catch (error) {
    if ($('shell').hidden) {
      key = '';
      $('login-error').textContent = error.message;
      $('token').focus();
    } else $('error').textContent = error.message;
  } finally {
    button.disabled = false;
  }
};
$('refresh').onclick = safe(() => refresh());
$('logout').onclick = () => {key = ''; location.reload();};
document.querySelectorAll('[data-tab]').forEach(link => {
  link.onclick = safe(event => {event.preventDefault(); return navigate(link.dataset.tab);});
});
window.addEventListener('hashchange', safe(() => {if (snapshot) return navigate(location.hash.slice(1));}));
$('to-system').onclick = safe(() => navigate('system'));
$('to-cases').onclick = safe(() => navigate('cases'));
let createFrom = 'clients';
function openCreateCompany(area) {
  createFrom = area;
  const panel = $('company-create');
  if (area === 'access') $('access-form').closest('.panel').before(panel);
  else $('page-clients').querySelector('.page-head').after(panel);
  panel.hidden = false;
  $('create-company').querySelector('input').focus();
}
$('open-create-company').onclick = () => openCreateCompany('clients');
$('access-create-company').onclick = () => openCreateCompany('access');
$('close-create-company').onclick = () => {$('company-create').hidden = true;};
$('clients-reload').onclick = safe(showCompanies);
$('plans-reload').onclick = safe(showCompanies);
$('finance-reload').onclick = safe(showFinance);
function bindCompanySearch(id, area) {
  let timer;
  $(id).oninput = () => {
    clearTimeout(timer);
    timer = setTimeout(safe(() => searchCompanies(area)), 300);
  };
}
bindCompanySearch('company-search', 'clients');
bindCompanySearch('access-company-search', 'access');
$('company-category-filter').onchange = $('company-filter').onchange = () => {offset.clients = 0; renderDirectory();};
$('case-search').oninput = $('case-filter').onchange = () => {offset.cases = 0; renderCaseList();};
$('access-kind').onchange = $('access-plan').onchange = configureAccess;
$('manage-access-company').onchange = safe(() => showSelectedCompany('access'));
$('payment-company').onchange = safe(() => showSelectedCompany('payments'));
$('case-tools').onclick = safe(async () => {
  await navigate('system');
  if (currentCase) $('case-technical').scrollIntoView({block: 'start'});
});
formAction($('access-form'), 'Создать доступ', createAccess);
formAction($('create-company'), 'Создать компанию', async data => {
  const reply = await crm('create_company', data, true);
  $('create-company').reset();
  $('company-create').hidden = true;
  if (createFrom === 'access') {
    $('access-company-search').value = '';
    accessMatches = null;
    await showCompanies();
    syncCompanySelects(String(reply.company));
    $('access-form').elements.name.value = data.name;
    $('access-form').elements.phone.value = data.phone || '';
    await showSelectedCompany('access');
  } else {
    $('company-search').value = '';
    $('company-category-filter').value = data.category;
    await showCompanies();
    await showCompany(reply.company, true);
  }
});
function financeAuditTerms(reference) {
  try {
    const event = JSON.parse(reference);
    return micro(event.limit_micro) + ' до ' + date(event.expires);
  } catch {
    return neutral;
  }
}

$('audit-reload').onclick = safe(async () => {
  const rows = await api('/api/audit');
  $('audit').replaceChildren();
  const labels = {FINANCE_CONTROL_INSTALLED: 'Подключено управление допуском',
    FINANCE_CONFIGURED: 'Сохранены лимит и срок', FINANCE_EXTENDED: 'Продлён допуск',
    FINANCE_STARTED: 'Запущена диагностика', FINANCE_PAUSED: 'Допуск приостановлен',
    FINANCE_TERMS_HELD: 'Диагностика приостановлена для изменения условий',
    FINANCE_AUTO_PAUSED: 'Допуск автоматически приостановлен'};
  table($('audit'), ['Дата', 'Оператор', 'Действие', 'Подробности'], rows.map(x => [
    date(x.occurred), x.actor, labels[x.action] || x.action,
    x.action === 'FINANCE_AUTO_PAUSED' ? financeLabel(x.reference) :
      ['FINANCE_CONFIGURED', 'FINANCE_EXTENDED', 'FINANCE_STARTED'].includes(x.action)
        ? financeAuditTerms(x.reference) : neutral,
  ]),
    'В журнале ещё нет административных действий.');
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
  setTimeout(() => {$('once').textContent = '';}, 60000);
});
$('grants').onclick = safe(async () => {
  const records = await api('/api/access');
  $('access').replaceChildren();
  table($('access'), ['ID доступа', 'MAX ID', 'Срок', 'Квота', 'Статус'], records.map(r => [
    r.id, r.identity, date(r.expires), number(r.quota),
    td => pill(td, r.revoked ? 'Отозван' : r.activated ? 'Активирован' : 'Ожидает активации', r.revoked ? 'warn' : ''),
  ]));
});
$('revoke').onclick = safe(() => command({command: 'revoke', grant_id: $('grant').value}));

const activitySeries = [
  {label: 'Активные пользователи', color: '#237650'},
  {label: 'Взаимодействия', color: '#4984bb'},
  {label: 'Начато диагностик', color: '#b98325'},
  {label: 'Заключения доставлены', color: '#7962a8'},
];
let activityData = null, activityMinute = null, activityRequest = 0, activityLoading = false;
const activityVisible = activitySeries.map(() => true);
const activityExpanded = new Set();
const activityCategories = {...categories, unlinked: 'Без привязки'};
const activityInputs = ['period', 'category', 'company', 'employee'];
const activityFormat = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 2});
function activityOptions(select, items, placeholder) {
  const previous = select.value;
  select.replaceChildren();
  add('option', placeholder, select).value = '';
  for (const item of items) add('option', item.name, select).value = item.id;
  if (items.some(item => item.id === previous)) select.value = previous;
}
function activityFilters() {
  if (!activityData) return;
  const category = $('activity-category').value;
  const companies = activityData.options.filter(group => !category || group.category === category);
  activityOptions($('activity-company'), companies, 'Все компании');
  const company = $('activity-company').value;
  const employees = companies.filter(group => !company || company === group.id)
    .flatMap(group => group.members.map(member => ({id: member.id, name: company ? member.name : group.name + ' · ' + member.name})));
  activityOptions($('activity-employee'), employees, 'Все сотрудники');
}
function activityMetrics(data) {
  const m = data.metrics, root = $('activity-metrics');
  root.replaceChildren();
  const fmt = value => value == null ? neutral : activityFormat.format(value);
  const pct = value => value == null ? neutral : fmt(value) + '%';
  stat(root, 'Активны за сутки', fmt(m.daily), 'Последние 24 часа', 'accent');
  stat(root, 'Активны за неделю', fmt(m.weekly), 'Последние 7 дней');
  stat(root, 'Активны за месяц', fmt(m.monthly), 'Последние 30 дней');
  stat(root, 'Взаимодействия', fmt(m.interactions), fmt(m.active) + ' уникальных за период');
  stat(root, 'Новые пользователи', fmt(m.new), 'Впервые в известных данных');
  stat(root, 'Вернувшиеся', fmt(m.returning), 'Ранее были активны');
  stat(root, 'Обращений на пользователя', fmt(m.average), 'Начатые кейсы / активные или начавшие кейс');
  stat(root, 'Диагностики завершены', pct(m.completion), fmt(m.started) + ' начато за период');
  stat(root, 'Конверсия запуска в PDF', pct(m.conversion), fmt(m.launch_users) + ' пользователей запустили бота');
  stat(root, 'Заключения доставлены', fmt(m.completed), 'Первое подтверждение MAX за период');
}
function activityCompanies(data) {
  const root = $('activity-companies');
  root.replaceChildren();
  const sorted = [...data.companies].sort((a,b) => (b.last || 0) - (a.last || 0));
  if (!sorted.length) {add('p', 'Нет компаний по выбранным фильтрам.', root, 'empty'); return;}
  const t = add('table', null, add('div', null, root, 'scroll'));
  const head = add('tr', null, add('thead', null, t));
  for (const caption of ['Компания', 'Сотрудники', 'Активные', 'Диагностики', 'Последняя активность']) add('th', caption, head).scope = 'col';
  const body = add('tbody', null, t);
  for (const group of sorted) {
    const row = add('tr', null, body), name = add('td', null, row);
    const toggle = button(group.name, () => {}, name, 'link');
    add('small', activityCategories[group.category], name);
    add('td', number(group.members.length), row);
    add('td', number(group.active), row);
    const cases = add('td', number(group.started), row);
    add('small', number(group.completed) + ' доставлено', cases);
    add('td', group.last == null ? neutral : date(group.last), row);
    const detail = add('tr', null, body, 'activity-detail');
    const cell = add('td', null, detail); cell.colSpan = 5;
    table(cell, ['Сотрудник', 'Взаимодействия', 'Начато', 'Доставлено', 'Последняя активность'],
      group.members.map(member => [member.name, number(member.interactions), number(member.started),
        number(member.completed), member.last == null ? neutral : date(member.last)]), 'Сотрудников нет.');
    const sync = () => {detail.hidden = !activityExpanded.has(group.id); toggle.setAttribute('aria-expanded', String(!detail.hidden));};
    toggle.onclick = () => {if (activityExpanded.has(group.id)) activityExpanded.delete(group.id); else activityExpanded.add(group.id); sync();};
    sync();
  }
}
function activityChart() {
  if (!activityData || currentPage !== 'activity') return;
  const canvas = $('activity-chart');
  const bounds = canvas.getBoundingClientRect();
  if (bounds.width < 100) return;
  const width = bounds.width, height = bounds.height, scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * scale); canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext('2d'); ctx.scale(scale, scale);
  const start = Math.floor(activityData.since / 60) * 60, end = Math.floor(activityData.until / 60) * 60;
  const values = new Map(activityData.series.map(point => [point[0], point.slice(1)]));
  const zeros = [0,0,0,0];
  const left = 44, right = 18, top = 16, bottom = 39;
  const x = t => left + (t - start) / Math.max(60,end - start) * (width - left - right);
  let max = 4;
  for (const point of values.values()) for (let i=0; i<4; i++) if (activityVisible[i]) max = Math.max(max, point[i]);
  const step = Math.max(1, Math.ceil(max / 4)); max = 4 * step;
  const y = n => height - bottom - n / max * (height - top - bottom);
  ctx.font = '12px system-ui'; ctx.fillStyle = '#63716a'; ctx.strokeStyle = '#e2e8e3';
  ctx.textAlign = 'right';
  for (let n=0; n<=max; n+=step) {
    ctx.beginPath(); ctx.moveTo(left,y(n)); ctx.lineTo(width-right,y(n)); ctx.stroke(); ctx.fillText(number(n),left-9,y(n)+4);
  }
  ctx.textAlign = 'center';
  const labels = width < 500 ? 3 : 5;
  for (let i=0; i<labels; i++) {
    const t = start + (end-start)*i/(labels-1);
    const label = (end-start > 86400 ? calendarDate(t).slice(5).replace('-', '.') + ' ' : '') + clock.format(new Date(t*1000));
    ctx.fillText(label, Math.max(left+12,Math.min(width-right-20,x(t))), height-13);
  }
  for (let i=0; i<4; i++) {
    if (!activityVisible[i]) continue;
    ctx.strokeStyle = activitySeries[i].color; ctx.lineWidth = 1.6; ctx.beginPath();
    for (let t=start;t<=end;t+=60) {
      const level = y((values.get(t) || zeros)[i]);
      if (t===start) ctx.moveTo(x(t),level); else ctx.lineTo(x(t),level);
    }
    ctx.stroke();
  }
  const minute = Math.max(start,Math.min(end,activityMinute ?? end));
  ctx.strokeStyle='#c1cdc3'; ctx.lineWidth=1; ctx.beginPath(); ctx.moveTo(x(minute),top); ctx.lineTo(x(minute),height-bottom); ctx.stroke();
  const point=values.get(minute) || zeros;
  for (let i=0;i<4;i++) if (activityVisible[i]) {
    ctx.fillStyle=activitySeries[i].color; ctx.beginPath(); ctx.arc(x(minute),y(point[i]),3.2,0,2*Math.PI); ctx.fill();
  }
  $('activity-readout').textContent = date(minute) + ' · ' + activitySeries.map((series,i) => series.label + ' ' + number(point[i])).join('  ·  ');
}
function activityRender(data) {
  activityData = data;
  activityFilters(); activityMetrics(data); activityCompanies(data); activityChart();
  $('activity-updated').textContent = 'Обновлено ' + clock.format(new Date(data.until * 1000)) + ' МСК · каждые 30 сек.';
  $('activity-coverage').textContent = 'Сбор входящих событий включён с ' + date(data.coverage_since) + '. Ранее — только сохранившиеся подтверждённые входящие события' +
    (data.first_known ? ' (первое известное: ' + date(data.first_known) + ')' : '') +
    '. Категория и принадлежность — по текущей CRM. Завершение — первое подтверждение доставки PDF от MAX. Конверсия — среди запустивших бота за период, получивших PDF после запуска. Процент завершения рассчитан по обращениям, начатым за период.';
}
async function refreshActivity(force = false) {
  if (!key || !managed || !admin || currentPage !== 'activity' || (activityLoading && !force)) return;
  const sequence = ++activityRequest;
  activityLoading = true;
  const params = new URLSearchParams(activityInputs.map(name => [name, $('activity-' + name).value]));
  try {
    const data = await api('/api/activity?' + params);
    if (sequence === activityRequest && currentPage === 'activity') activityRender(data);
  } catch (error) {
    if (sequence === activityRequest && currentPage === 'activity') $('activity-updated').textContent = 'Не удалось обновить: ' + error.message;
  } finally {if (sequence === activityRequest) activityLoading = false;}
}
for (const [i, series] of activitySeries.entries()) {
  const label = add('label', null, $('activity-legend'));
  const input = add('input', null, label); input.type = 'checkbox'; input.checked = true;
  const swatch = add('span', null, label, 'activity-swatch'); swatch.style.backgroundColor = series.color;
  add('span', series.label, label);
  input.onchange = () => {activityVisible[i]=input.checked; activityChart();};
}
for (const name of activityInputs) $('activity-' + name).onchange = () => {
  if (name === 'category' || name === 'company') $('activity-employee').value = '';
  activityFilters(); activityMinute = null; refreshActivity(true);
};
$('activity-reload').onclick = () => refreshActivity(true);
$('activity-chart').onpointermove = event => {
  if (!activityData) return;
  const b = event.currentTarget.getBoundingClientRect();
  const fraction = Math.max(0, Math.min(1, (event.clientX - b.left - 44) / Math.max(1,b.width - 62)));
  activityMinute = Math.round((activityData.since + fraction*(activityData.until-activityData.since))/60)*60;
  activityChart();
};
$('activity-chart').onkeydown = event => {
  if (!activityData || !['ArrowLeft','ArrowRight'].includes(event.key)) return;
  event.preventDefault();
  activityMinute = Math.max(Math.floor(activityData.since/60)*60, Math.min(Math.floor(activityData.until/60)*60,
    (activityMinute ?? Math.floor(activityData.until/60)*60) + (event.key==='ArrowLeft' ? -60 : 60)));
  activityChart();
};
new ResizeObserver(() => activityChart()).observe($('activity-chart'));
setInterval(() => {if (!document.hidden) refreshActivity();}, 30000);
