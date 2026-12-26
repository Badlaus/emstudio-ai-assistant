(function () {
  'use strict';
  // Сборщик подставляет только методы из проверенного каталога SDK.
  const catalog = [/* SDK_METHODS */];
  const methods = new Map(catalog.map(row => [row[0], row]));
  const get = name => document.getElementById('sdk-' + name);
  const dialog = document.getElementById('sdk');
  const search = get('search');
  const select = get('method');
  const params = get('params');
  const status = get('status');
  const output = get('result');
  const run = get('run');
  const shortcuts = Array.from(dialog.querySelectorAll('[data-sdk]'));
  const errors = {
    denied: 'Studio отказала в доступе. Проверьте права и доверие к сборке.',
    unavailable: 'Метод сейчас недоступен. Проверьте открытый проект и настройки Studio.',
    unknown_method: 'Эта версия Studio не поддерживает метод.',
    bad_params: 'Проверьте поля и типы параметров.',
    failed: 'Studio не выполнила запрос.'
  };
  const hints = {
    ToastParams: '{ kind: "ok" | "info" | "warn" | "bad"; title: string; text: string }',
    ChooseParams: '{ title: string; options: Array<{ value: Json; head: string; text: string }> }'
  };
  const examples = {
    'n8n.post': {body: {question: ''}},
    'ui.toast': {kind: 'info', title: 'Проверка', text: 'SDK подключён'},
    'ui.choose': {title: 'Выберите вариант', options: [{value: 1, head: 'Вариант 1', text: ''}]}
  };

  function warning(name, permission) {
    if (name === 'n8n.post') return 'Введённый JSON будет передан на сервер n8n.';
    if (permission === 'project.write') return 'Действие меняет проект. Используйте тестовую копию.';
    if (permission === 'jobs.run' || permission === 'optimize.run') return 'Управление расчётом или оптимизацией.';
    if (permission === 'files') return 'Действие с файлом или его передача в Studio.';
    if (permission === 'plugins.call') return 'Передача данных другому плагину.';
    if (name === 'storage.set') return 'Сохранённые настройки будут заменены.';
    if (permission === 'editors' && !['editors.capabilities', 'editors.snapshot'].includes(name))
      return 'Действие в редакторе плагина.';
    if (name === 'window.close') return 'Окно закроется вместе с текущей перепиской.';
    return '';
  }

  function report(message, error = false) {
    status.dataset.error = String(error);
    status.textContent = message;
  }

  function update() {
    output.textContent = '';
    const row = methods.get(select.value);
    run.disabled = !row || !window.mom3d;
    if (!row) {
      get('access').textContent = get('schema').textContent = params.value = '';
      params.hidden = true;
      report('Метод не найден. Попробуйте другое название.');
      return;
    }
    const [name, permission, , schema] = row;
    const notice = warning(name, permission);
    get('access').dataset.confirm = String(Boolean(notice));
    get('access').textContent = (permission ? 'Разрешение ' + permission : 'Без отдельного разрешения') +
      (notice ? ' · ' + notice : '');
    run.textContent = notice ? 'Проверить и подтвердить' : 'Выполнить';
    params.hidden = schema === 'NoParams';
    get('schema').textContent = params.hidden ? 'Параметры не нужны' : 'JSON · ' + (hints[schema] || schema);
    params.value = JSON.stringify(examples[name] || {}, null, 2);
    report(window.mom3d ? 'Выберите метод и нажмите кнопку выполнения.' : 'Нет связи с SDK.');
  }

  function filter(preferred) {
    const term = search.value.trim().toLowerCase();
    select.replaceChildren();
    for (const [name, permission, label] of catalog) {
      if (![name, permission || '', label].some(t => t.toLowerCase().includes(term))) continue;
      const option = document.createElement('option');
      option.value = name;
      option.textContent = label + ' · ' + name;
      select.appendChild(option);
    }
    if (preferred) select.value = preferred;
    else if (methods.has(term)) select.value = term;
    update();
  }

  function lock(busy) {
    for (const control of [search, select, params, run, get('reset'), get('check'), ...shortcuts]) control.disabled = busy;
    if (!busy) run.disabled = !methods.has(select.value) || !window.mom3d;
  }

  async function checkAccess() {
    if (get('check').disabled) return;
    lock(true);
    output.textContent = '';
    const probes = ['host.info', 'project.summary', 'results.list', 'circuit.models', 'editors.capabilities'];
    let successes = 0;
    try {
      for (const name of probes) {
        report('Проверяю ' + name + '…');
        const [, permission, label, , call] = methods.get(name);
        const prefix = label + ' (' + (permission || name) + ')';
        try {
          const result = await call({});
          const closed = name === 'project.summary' && result?.open === false;
          output.textContent += prefix + ' — ' + (closed ? 'проект не открыт' : 'OK') + '\n';
          successes++;
        } catch (error) {
          const code = error?.code || 'failed';
          output.textContent += prefix + ' — ' + code + '. ' + (errors[code] || 'Ошибка SDK') + '\n';
        }
      }
      report('Успешных вызовов ' + successes + ' из ' + probes.length + '. Остальные методы не проверялись.');
    } finally {
      lock(false);
    }
  }

  async function execute() {
    const row = methods.get(select.value);
    if (!row || run.disabled) return;
    const [name, permission, label, schema, call] = row;
    output.textContent = '';
    let args;
    try {
      args = schema === 'NoParams' ? {} : JSON.parse(params.value);
      if (!args || typeof args !== 'object' || Array.isArray(args)) throw new Error();
    } catch {
      report('Введите JSON-объект в фигурных скобках.', true);
      return;
    }
    const notice = warning(name, permission);
    lock(true);
    try {
      if (notice) {
        report('Ожидаю подтверждения в Studio…');
        const reply = await mom3d.call('ui.confirm', {
          title: label, text: name + '\n' + notice, ok: 'Выполнить', cancel: 'Отмена'
        });
        if (reply?.confirmed !== true) {
          report('Вызов отменён.');
          return;
        }
      }
      report('Ожидаю ответ Studio…');
      const result = await call(args);
      const text = JSON.stringify(result, null, 2) ?? 'Нет данных';
      const limit = 64000;
      output.textContent = text.slice(0, limit);
      report(name + ' выполнен.' + (text.length > limit ? ' Показаны первые 64 000 символов.' : ''));
    } catch (error) {
      const code = error?.code || 'failed';
      report(name + ' · ' + code + ' · ' + (errors[code] || 'Ошибка SDK'), true);
      output.textContent = String(error?.message || '').slice(0, 2000);
    } finally {
      lock(false);
    }
  }

  get('count').textContent = 'SDK 0.4.0 · Методов в каталоге ' + methods.size + ' · Ответы остаются в этой панели';
  get('open').addEventListener('click', () => dialog.showModal());
  get('close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      event.preventDefault();
      dialog.close();
    }
  });
  search.addEventListener('input', () => filter());
  select.addEventListener('change', update);
  get('reset').addEventListener('click', update);
  get('check').disabled = !window.mom3d;
  get('check').addEventListener('click', checkAccess);
  run.addEventListener('click', execute);
  for (const button of shortcuts) button.addEventListener('click', () => {
    search.value = '';
    filter(button.dataset.sdk);
  });
  filter('host.info');
})();
