// Выполнить локальные Code-узлы на сохранённой выдаче, без изменения n8n.
const fs = require('node:fs');
const { compileFunction } = require('node:vm');
const workflow = require('../workflows/emstudio-core.json');
const rows = JSON.parse(fs.readFileSync(0, 'utf8'));
const nodes = new Map(workflow.nodes.map(n => [n.name, n.parameters]));
const item = json => ({first: () => ({json})});

function run(name, input, previous) {
  const code = nodes.get(name).jsCode;
  const fn = compileFunction(code, ['$input', '$']);
  return fn(item(input), key => {
    if (key !== 'Отобрать выдержки') throw Error(key);
    return item(previous);
  })[0].json;
}

function answer({question, search}) {
  const payload = run('Проверить входные поля', {question});
  const route = run('Определить тип вопроса', payload).route;
  if (route === 'project') return JSON.parse(nodes.get('Ответ • уточнить проект').jsonOutput).body;
  if (route !== 'help') throw Error(route);
  const selected = run('Отобрать выдержки', {statusCode: 200, body: search});
  const branch = {
    empty: 'Ответ • уточнить вопрос',
    instruction: 'Ответ • инструкция по признаку',
    found: 'Ответ • цитата без LLM',
  }[selected.route];
  if (!branch) throw Error(selected.route);
  return run(branch, selected, selected).body;
}

const results = Object.entries(rows).map(([id, row]) => [id, answer(row)]);
process.stdout.write(JSON.stringify(Object.fromEntries(results)));
