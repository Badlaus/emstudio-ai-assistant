(function () {
  'use strict';
  const APP_VERSION = document.getElementById('sdk-open')?.dataset.version || '0.2.1';
  const MAX_QUESTION = 2000;
  const el = id => document.getElementById(id);
  const bridge = el('bridge');
  const input = el('question');
  const askButton = el('ask');
  const clearButton = el('clear');
  const counter = el('counter');
  const statusLine = el('status');
  const transcript = el('transcript');
  const chips = Array.from(document.querySelectorAll('.chip'));

  const hints = {
    denied: 'Доступ отклонён: проверьте установку, разрешение n8n.post и подтверждение вызова.',
    unavailable: 'Проверьте настройку вебхука на сервере Studio или занятость обработчика.',
    bad_params: 'Некорректное тело запроса.',
    failed: 'Ошибка или тайм-аут вебхука.'
  };
  const modeLabels = {help: 'справка', abstain: 'нет подтверждения', demo: 'демонстрация'};
  const kindLabels = {
    summary: 'ответ модели',
    excerpt: 'цитата из справки',
    instruction: 'готовая инструкция',
    clarification: 'уточнение',
    tool_result: 'результат расчёта'
  };

  const state = {ready: false, busy: false, started: 0, timer: null};

  function errorText(error) {
    return {
      code: (error && error.code) || 'unknown',
      message: (error && error.message) || String(error),
      hint: hints[error && error.code] || ''
    };
  }

  function seconds(ms) {
    return (ms / 1000).toFixed(2).replace('.', ',') + ' с';
  }

  function create(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function countChars(text) {
    return Array.from(text).length;
  }

  function refreshControls() {
    const length = countChars(input.value.trim());
    counter.textContent = countChars(input.value) + ' / ' + MAX_QUESTION;
    askButton.disabled = !state.ready || state.busy || length < 1 || length > MAX_QUESTION;
    input.disabled = state.busy;
    clearButton.disabled = !state.ready || state.busy || !transcript.querySelector('.entry');
    for (const chip of chips) chip.disabled = !state.ready || state.busy;
  }

  function scrollToEnd() {
    transcript.scrollTop = transcript.scrollHeight;
  }

  function hideEmptyNote() {
    const note = transcript.querySelector('.empty');
    if (note) note.remove();
  }

  function appendUser(question) {
    hideEmptyNote();
    const entry = create('article', 'entry user');
    entry.appendChild(create('div', 'bubble', question));
    transcript.appendChild(entry);
    scrollToEnd();
  }

  function appendAssistantShell() {
    const entry = create('article', 'entry assistant');
    const bubble = create('div', 'bubble');
    const answer = create('div', 'answer pending', 'Ожидание ответа…');
    bubble.appendChild(answer);
    entry.appendChild(bubble);
    transcript.appendChild(entry);
    scrollToEnd();
    return {entry, bubble, answer};
  }

  function renderSources(bubble, sources) {
    if (!Array.isArray(sources) || !sources.length) return;
    const valid = sources.filter(source => source && typeof source === 'object' &&
      typeof source.quote === 'string' && source.quote.trim());
    if (!valid.length) return;
    const section = create('section', 'sources');
    section.appendChild(create('h3', '', 'Источники'));
    const list = create('ol');
    for (const source of valid) {
      const item = create('li');
      const title = typeof source.title === 'string' && source.title.trim() ? source.title : 'Раздел справки';
      item.appendChild(create('div', 'source-title', title));
      item.appendChild(create('blockquote', '', source.quote));
      const meta = [];
      if (typeof source.local_anchor === 'string' && source.local_anchor) meta.push('раздел: ' + source.local_anchor);
      if (typeof source.url === 'string' && source.url.trim()) meta.push(source.url);
      if (meta.length) item.appendChild(create('div', 'source-meta', meta.join(' · ')));
      list.appendChild(item);
    }
    section.appendChild(list);
    bubble.appendChild(section);
  }

  function renderMeta(entry, reply, elapsedMs) {
    const meta = create('div', 'meta');
    const mode = typeof reply.mode === 'string' ? reply.mode : '';
    const kind = typeof reply.answer_kind === 'string' ? reply.answer_kind : '';
    if (mode) meta.appendChild(create('span', 'badge', 'режим: ' + (modeLabels[mode] || mode)));
    if (kind) meta.appendChild(create('span', 'badge', 'ответ: ' + (kindLabels[kind] || kind)));
    if (reply.model_used === true) meta.appendChild(create('span', 'badge', 'модель использована'));
    const retrievalMode = reply.retrieval && reply.retrieval.mode;
    if (typeof retrievalMode === 'string' && retrievalMode) {
      meta.appendChild(create('span', 'badge', 'поиск: ' + retrievalMode));
    }
    meta.appendChild(create('span', 'badge', 'время: ' + seconds(elapsedMs)));
    entry.appendChild(meta);
  }

  function renderRaw(entry, value) {
    const details = create('details', 'raw');
    details.appendChild(create('summary', '', 'Диагностика (JSON)'));
    let text;
    try {
      text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
    } catch (error) {
      text = String(value);
    }
    if (text.length > 20000) text = text.slice(0, 20000) + '\n…';
    details.appendChild(create('pre', '', text));
    entry.appendChild(details);
  }

  function failAssistant(shell, message, raw) {
    shell.answer.className = 'answer error';
    shell.answer.textContent = message;
    if (raw !== undefined) renderRaw(shell.entry, raw);
    refreshControls();
    scrollToEnd();
  }

  function stopTimer() {
    if (state.timer !== null) {
      clearInterval(state.timer);
      state.timer = null;
    }
  }

  function setBusy(busy) {
    state.busy = busy;
    refreshControls();
  }

  function startWaiting() {
    state.started = Date.now();
    const tick = () => {
      const passed = Date.now() - state.started;
      let text = 'Ожидание ответа… ' + seconds(passed);
      if (passed >= 60000) text += '. Лимит Studio — 60 с, ответ может не успеть вернуться.';
      statusLine.textContent = text;
    };
    tick();
    state.timer = setInterval(tick, 200);
  }

  async function ask(question) {
    appendUser(question);
    const shell = appendAssistantShell();
    input.value = '';
    setBusy(true);
    startWaiting();
    try {
      const reply = await mom3d.call('n8n.post', {body: {question}});
      const elapsed = Date.now() - state.started;
      stopTimer();
      if (!reply || typeof reply !== 'object') {
        statusLine.textContent = 'Ответ не получен.';
        failAssistant(shell, 'Сервер вернул пустой или некорректный ответ.', reply);
        return;
      }
      if (typeof reply.answer !== 'string' || !reply.answer.trim()) {
        const serverError = typeof reply.error === 'string' && reply.error.trim()
          ? reply.error : 'поле answer отсутствует или пусто';
        statusLine.textContent = 'Ответ не получен.';
        failAssistant(shell, 'Сервер не дал ответа: ' + serverError + '.', reply);
        return;
      }
      shell.answer.className = 'answer';
      shell.answer.textContent = reply.answer;
      if (typeof reply.notice === 'string' && reply.notice.trim()) {
        shell.bubble.appendChild(create('div', 'notice', reply.notice));
      }
      renderSources(shell.bubble, reply.sources);
      renderMeta(shell.entry, reply, elapsed);
      renderRaw(shell.entry, reply);
      statusLine.textContent = 'Ответ получен за ' + seconds(elapsed) + '.';
      refreshControls();
      scrollToEnd();
    } catch (error) {
      stopTimer();
      const details = errorText(error);
      statusLine.textContent = 'Вызов не выполнен.';
      const text = 'Не удалось получить ответ: ' + details.message +
        (details.hint ? '\n' + details.hint : '');
      failAssistant(shell, text, details);
    } finally {
      setBusy(false);
      input.focus();
    }
  }

  if (!window.mom3d) {
    bridge.textContent = 'Клиент SDK отсутствует.';
    statusLine.textContent = 'Откройте плагин внутри Studio.';
    refreshControls();
    return;
  }

  const handshake = setTimeout(() => {
    bridge.textContent = 'Мост пока не ответил. Откройте плагин внутри Studio.';
  }, 10000);

  mom3d.call('host.info').then(info => {
    clearTimeout(handshake);
    state.ready = true;
    bridge.textContent = 'Плагин ' + APP_VERSION + ' · Studio: ' + (info.studio_version || 'не указана') +
      ' · API: ' + (info.api || 'не указан');
    statusLine.textContent = 'Готово к вопросу.';
    refreshControls();
  }).catch(error => {
    clearTimeout(handshake);
    const details = errorText(error);
    bridge.textContent = 'Ошибка host.info: ' + details.message;
    statusLine.textContent = details.hint || 'Плагин не может связаться с Studio.';
    refreshControls();
  });

  function submitQuestion() {
    if (!state.ready || state.busy) return;
    const question = input.value.trim();
    const length = countChars(question);
    if (length < 1 || length > MAX_QUESTION) {
      statusLine.textContent = 'Введите вопрос длиной от 1 до 2000 символов.';
      return;
    }
    ask(question);
  }

  input.addEventListener('input', refreshControls);
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
      event.preventDefault();
      if (!askButton.disabled) submitQuestion();
    }
  });
  // Окно плагина работает в песочнице без разрешения форм, поэтому кнопка
  // обрабатывает нажатие сама, без отправки формы.
  askButton.addEventListener('click', submitQuestion);

  clearButton.addEventListener('click', () => {
    if (state.busy) return;
    transcript.replaceChildren();
    const note = create('p', 'empty', 'Задайте вопрос по официальной справке EMStudio. Ответ придёт с указанием источников.');
    note.id = 'empty';
    transcript.appendChild(note);
    statusLine.textContent = 'Готово к вопросу.';
    refreshControls();
    input.focus();
  });

  for (const chip of chips) {
    chip.addEventListener('click', () => {
      if (state.busy) return;
      input.value = chip.dataset.question || '';
      refreshControls();
      input.focus();
    });
  }

  refreshControls();
})();
