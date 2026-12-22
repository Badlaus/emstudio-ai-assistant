'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..', 'emstudio-ai-assistant');
const appCode = fs.readFileSync(path.join(root, 'ui', 'app.js'), 'utf8');

class FakeNode {
  constructor(tagName) {
    this.tagName = String(tagName).toUpperCase();
    this.children = [];
    this.parentNode = null;
    this._text = '';
    this.className = '';
    this.id = '';
    this.dataset = {};
    this.listeners = {};
    this.disabled = false;
    this.value = '';
    this.scrollTop = 0;
    this.scrollHeight = 0;
  }
  set textContent(value) {
    for (const child of this.children) child.parentNode = null;
    this.children = [];
    this._text = String(value);
  }
  get textContent() {
    return this._text + this.children.map(child => child.textContent).join('');
  }
  appendChild(child) {
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  removeChild(child) {
    const index = this.children.indexOf(child);
    if (index >= 0) this.children.splice(index, 1);
    child.parentNode = null;
    return child;
  }
  remove() {
    if (this.parentNode) this.parentNode.removeChild(this);
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parentNode = null;
    this.children = [];
    for (const node of nodes) this.appendChild(node);
  }
  matches(selector) {
    return selector.startsWith('.') && this.className.split(/\s+/).includes(selector.slice(1));
  }
  querySelector(selector) {
    for (const child of this.children) {
      if (child.matches(selector)) return child;
      const found = child.querySelector(selector);
      if (found) return found;
    }
    return null;
  }
  querySelectorAll(selector) {
    const found = [];
    for (const child of this.children) {
      if (child.matches(selector)) found.push(child);
      found.push(...child.querySelectorAll(selector));
    }
    return found;
  }
  addEventListener(type, handler) {
    (this.listeners[type] ||= []).push(handler);
  }
  dispatch(type, extra) {
    const event = Object.assign({
      type,
      target: this,
      currentTarget: this,
      defaultPrevented: false,
      isComposing: false,
      preventDefault() { this.defaultPrevented = true; }
    }, extra || {});
    for (const handler of this.listeners[type] || []) handler(event);
    return event;
  }
  focus() {}
  requestSubmit() {
    this.dispatch('submit');
  }
}

function tick() {
  return new Promise(resolve => setImmediate(resolve));
}

async function settle(rounds = 6) {
  for (let i = 0; i < rounds; i++) await tick();
}

function createApp(options = {}) {
  const byId = {};
  const make = (tag, id, className) => {
    const node = new FakeNode(tag);
    if (id) { node.id = id; byId[id] = node; }
    if (className) node.className = className;
    return node;
  };
  const transcript = make('section', 'transcript', 'transcript');
  transcript.appendChild(make('p', 'empty', 'empty'));
  byId.empty.textContent = 'Задайте вопрос по официальной справке EMStudio. Ответ придёт с указанием источников.';
  const chips = ['Маркер на кривой', 'Импорт STEP', 'Единицы AWR .lpf'].map((label, index) => {
    const chip = make('button', 'chip-' + index, 'chip');
    chip.textContent = label;
    chip.dataset.question = 'Вопрос ' + (index + 1);
    return chip;
  });
  make('form', 'ask-form');
  make('textarea', 'question');
  make('button', 'ask');
  make('button', 'clear');
  make('span', 'counter');
  make('p', 'status');
  make('p', 'bridge');

  const calls = [];
  const handlers = {
    host: options.host || (() => Promise.resolve({studio_version: '1.1.13', api: '0.1'})),
    n8n: options.n8n || (() => Promise.resolve({answer: 'Ответ'}))
  };
  const mom3d = {
    info: null,
    call(method, params) {
      calls.push({method, params});
      if (method === 'host.info') return handlers.host();
      if (method === 'n8n.post') return handlers.n8n(params);
      return Promise.reject(Object.assign(new Error('unknown method'), {code: 'failed'}));
    },
    on() { return () => {}; }
  };
  const document = {
    getElementById: id => byId[id] || null,
    createElement: tag => new FakeNode(tag),
    querySelectorAll: selector => selector === '.chip' ? chips : []
  };
  const context = {
    window: {document},
    document,
    mom3d,
    console,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    Date,
    Array,
    Object,
    String,
    JSON,
    Promise,
    Error
  };
  context.window.mom3d = mom3d;
  vm.runInNewContext(appCode, context, {filename: 'ui/app.js'});
  return {byId, transcript, chips, calls, context};
}

async function testReadyAndSuccess() {
  let resolveReply;
  const app = createApp({
    n8n: () => new Promise(resolve => { resolveReply = resolve; })
  });
  await settle();
  assert.equal(app.calls[0].method, 'host.info');
  assert.match(app.byId.bridge.textContent, /Плагин 0\.2\.0/);
  assert.match(app.byId.bridge.textContent, /Studio: 1\.1\.13/);
  assert.equal(app.byId.question.disabled, false);
  assert.equal(app.byId.ask.disabled, true);
  assert.equal(app.byId.clear.disabled, true);

  app.chips[0].dispatch('click');
  assert.equal(app.byId.question.value, 'Вопрос 1');
  assert.equal(app.byId.ask.disabled, false);

  app.byId.question.value = '  Как поставить маркер?  ';
  app.byId.question.dispatch('input');
  assert.equal(app.byId.counter.textContent, '25 / 2000');
  app.byId['ask-form'].requestSubmit();
  await settle();

  assert.equal(app.calls[1].method, 'n8n.post');
  assert.equal(app.calls[1].params.body.question, 'Как поставить маркер?');
  assert.deepEqual(Object.keys(app.calls[1].params), ['body']);
  assert.deepEqual(Object.keys(app.calls[1].params.body), ['question']);
  assert.equal(app.byId.question.disabled, true);
  assert.equal(app.byId.ask.disabled, true);
  assert.match(app.byId.status.textContent, /Ожидание ответа…/);
  assert.equal(app.transcript.querySelector('.empty'), null);

  resolveReply({
    answer: 'Нажмите на кривую.',
    notice: 'Показана выдержка из справки.',
    mode: 'help',
    answer_kind: 'summary',
    model_used: true,
    retrieval: {mode: 'hybrid', semantic_status: 'ready'},
    sources: [{
      title: 'Маркеры — Полотно',
      quote: 'Чтобы поставить маркер, нажмите на кривую.',
      local_anchor: 'markers-2',
      url: 'https://emstudio.online/#markers-2'
    }]
  });
  await settle();

  const entries = app.transcript.querySelectorAll('.entry');
  assert.equal(entries.length, 2);
  assert.ok(entries[0].className.includes('user'));
  assert.ok(entries[1].className.includes('assistant'));
  const text = entries[1].textContent;
  assert.match(text, /Нажмите на кривую\./);
  assert.match(text, /Показана выдержка из справки\./);
  assert.match(text, /Маркеры — Полотно/);
  assert.match(text, /Чтобы поставить маркер, нажмите на кривую\./);
  assert.match(text, /раздел: markers-2/);
  assert.match(text, /режим: справка/);
  assert.match(text, /ответ: ответ модели/);
  assert.match(text, /модель использована/);
  assert.match(text, /поиск: hybrid/);
  assert.match(text, /Диагностика \(JSON\)/);
  assert.match(text, /"answer_kind": "summary"/);
  assert.match(app.byId.status.textContent, /Ответ получен за [0-9]+,[0-9]{2} с\./);
  assert.equal(app.byId.question.disabled, false);
  assert.equal(app.byId.clear.disabled, false);
  assert.equal(app.byId.ask.disabled, true);
}

async function testAbstainWithoutSources() {
  const app = createApp({
    n8n: () => Promise.resolve({
      answer: 'В справке нет подтверждения.',
      mode: 'abstain',
      answer_kind: 'clarification',
      model_used: false,
      sources: []
    })
  });
  await settle();
  app.byId.question.value = 'Как запустить ядерный синтез?';
  app.byId.question.dispatch('input');
  app.byId['ask-form'].requestSubmit();
  await settle();
  const text = app.transcript.querySelectorAll('.entry')[1].textContent;
  assert.match(text, /В справке нет подтверждения\./);
  assert.match(text, /режим: нет подтверждения/);
  assert.match(text, /ответ: уточнение/);
  assert.doesNotMatch(text, /Источники/);
  assert.match(app.byId.status.textContent, /Ответ получен за/);
}

async function testServerError() {
  const app = createApp({
    n8n: () => Promise.resolve({error: 'Индекс недоступен'})
  });
  await settle();
  app.byId.question.value = 'Вопрос';
  app.byId.question.dispatch('input');
  app.byId['ask-form'].requestSubmit();
  await settle();
  const text = app.transcript.querySelectorAll('.entry')[1].textContent;
  assert.match(text, /Сервер не дал ответа: Индекс недоступен\./);
  assert.match(text, /"error": "Индекс недоступен"/);
  assert.equal(app.byId.status.textContent, 'Ответ не получен.');
  assert.equal(app.byId.question.disabled, false);
}

async function testEmptyAnswer() {
  const app = createApp({
    n8n: () => Promise.resolve({answer: '   '})
  });
  await settle();
  app.byId.question.value = 'Вопрос';
  app.byId.question.dispatch('input');
  app.byId['ask-form'].requestSubmit();
  await settle();
  const text = app.transcript.querySelectorAll('.entry')[1].textContent;
  assert.match(text, /поле answer отсутствует или пусто/);
}

async function testBridgeError() {
  const app = createApp({
    n8n: () => Promise.reject(Object.assign(new Error('the method requires an installed plugin'), {code: 'denied'}))
  });
  await settle();
  app.byId.question.value = 'Вопрос';
  app.byId.question.dispatch('input');
  app.byId['ask-form'].requestSubmit();
  await settle();
  const text = app.transcript.querySelectorAll('.entry')[1].textContent;
  assert.match(text, /Не удалось получить ответ: the method requires an installed plugin/);
  assert.match(text, /проверьте установку, разрешение n8n\.post/);
  assert.equal(app.byId.status.textContent, 'Вызов не выполнен.');
  assert.match(text, /"code": "denied"/);
  assert.equal(app.byId.question.disabled, false);
}

async function testClearAndValidation() {
  const app = createApp({
    n8n: () => Promise.resolve({answer: 'Ответ', mode: 'help', answer_kind: 'instruction', sources: []})
  });
  await settle();
  app.byId.question.value = 'x'.repeat(2001);
  app.byId.question.dispatch('input');
  assert.equal(app.byId.ask.disabled, true);
  app.byId['ask-form'].requestSubmit();
  await settle();
  assert.equal(app.calls.filter(call => call.method === 'n8n.post').length, 0);
  assert.equal(app.byId.status.textContent, 'Введите вопрос длиной от 1 до 2000 символов.');

  app.byId.question.value = 'Нормальный вопрос';
  app.byId.question.dispatch('input');
  app.byId['ask-form'].requestSubmit();
  await settle();
  assert.equal(app.transcript.querySelectorAll('.entry').length, 2);

  app.byId.clear.dispatch('click');
  assert.equal(app.transcript.querySelectorAll('.entry').length, 0);
  assert.equal(app.transcript.querySelectorAll('.empty').length, 1);
  assert.equal(app.byId.clear.disabled, true);

  app.byId.question.value = 'Ещё вопрос';
  app.byId.question.dispatch('input');
  app.byId['ask-form'].requestSubmit();
  await settle();
  assert.equal(app.transcript.querySelectorAll('.empty').length, 0);
  assert.equal(app.transcript.querySelectorAll('.entry').length, 2);
}

async function testCtrlEnterAndPending() {
  let resolveReply;
  const app = createApp({
    n8n: () => new Promise(resolve => { resolveReply = resolve; })
  });
  await settle();
  app.byId.question.value = 'Вопрос с клавиатуры';
  app.byId.question.dispatch('input');
  app.byId.question.dispatch('keydown', {key: 'Enter', ctrlKey: true});
  await settle();
  assert.equal(app.calls.filter(call => call.method === 'n8n.post').length, 1);
  resolveReply({answer: 'Ответ', mode: 'help', answer_kind: 'excerpt', sources: []});
  await settle();
  assert.match(app.byId.status.textContent, /Ответ получен за/);
}

async function testNoBridge() {
  const byId = {};
  for (const id of ['bridge', 'ask-form', 'question', 'ask', 'clear', 'counter', 'status', 'transcript']) {
    const node = new FakeNode('div');
    node.id = id;
    byId[id] = node;
  }
  const document = {
    getElementById: id => byId[id] || null,
    createElement: tag => new FakeNode(tag),
    querySelectorAll: () => []
  };
  const context = {window: {document}, document, console, setTimeout, clearTimeout, setInterval, clearInterval};
  vm.runInNewContext(appCode, context, {filename: 'ui/app.js'});
  assert.equal(byId.bridge.textContent, 'Клиент SDK отсутствует.');
  assert.equal(byId.ask.disabled, true);
}

(async () => {
  const tests = [
    testReadyAndSuccess,
    testAbstainWithoutSources,
    testServerError,
    testEmptyAnswer,
    testBridgeError,
    testClearAndValidation,
    testCtrlEnterAndPending,
    testNoBridge
  ];
  for (const test of tests) {
    await test();
    console.log('ok', test.name);
  }
})().catch(error => {
  console.error(error);
  process.exit(1);
});
