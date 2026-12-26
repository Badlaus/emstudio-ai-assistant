'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const catalog = require('../sdk/catalog.json');
const nodes = new Map();
const calls = [];
let approval = true;
let denied = false;
function element() {
  return {
    value: '', dataset: {}, listeners: {}, children: [],
    addEventListener(event, fn) { this.listeners[event] = fn; },
    appendChild(child) {
      this.children.push(child);
      if (this.children.length === 1) this.value = child.value;
    },
    replaceChildren() { this.children = []; this.value = ''; },
    querySelectorAll() { return []; }
  };
}
const get = id => nodes.get('sdk-' + id);
const document = {
  createElement: element,
  getElementById(id) {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  }
};
const mom3d = {
  async call(name, args) {
    calls.push({name, args});
    if (denied) throw Object.assign(new Error('blocked'), {code: 'denied'});
    if (name === 'ui.confirm') return {confirmed: approval};
    return {name};
  }
};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), {window: {mom3d}, mom3d, document});

function select(name) {
  get('method').value = name;
  get('method').listeners.change();
}
const execute = get('run').listeners.click;
async function test() {
  assert.equal(calls.length, 0);
  assert.equal(get('method').children.length, 107);
  await get('check').listeners.click();
  assert.deepEqual(calls.map(x => x.name),
    ['host.info', 'project.summary', 'results.list', 'circuit.models', 'editors.capabilities']);
  assert.match(get('status').textContent, /5 из 5/);
  for (const [name, permission, , schema] of catalog) {
    select(name);
    calls.length = 0;
    get('params').value = '{"id":"demo"}';
    await execute();
    assert.equal(calls.at(-1).name, name);
    assert.equal(calls.at(-1).args.id, schema === 'NoParams' ? undefined : 'demo');
    if (['project.write', 'jobs.run', 'optimize.run', 'files', 'plugins.call', 'n8n.post'].includes(permission)
        || ['storage.set', 'window.close', 'editors.replace'].includes(name)) {
      assert.deepEqual(calls.map(x => x.name), ['ui.confirm', name]);
    }
    assert.equal(calls.filter(x => x.name === 'n8n.post').length, name === 'n8n.post' ? 1 : 0);
  }
  approval = false;
  calls.length = 0;
  select('jobs.cancel');
  await execute();
  assert.deepEqual(calls.map(x => x.name), ['ui.confirm']);
  select('project.item');
  for (const invalid of ['null', '[]', '1', '{']) {
    get('params').value = invalid;
    await execute();
    assert.match(get('status').textContent, /JSON/);
  }
  select('unknown.method');
  await execute();
  assert.equal(calls.length, 1);
  denied = true;
  select('project.summary');
  await execute();
  assert.match(get('status').textContent, /denied/);
  assert.equal(get('run').disabled, false);
  get('search').value = 'материалы';
  get('search').listeners.input();
  assert.equal(get('method').value, 'project.materials');
  assert.equal(get('result').textContent, '');
  await get('check').listeners.click();
  assert.match(get('status').textContent, /0 из 5/);
  assert.match(get('result').textContent, /denied/);
}
test().catch(error => { console.error(error); process.exitCode = 1; });
