const files = {entry: 'emstudio-help.json', answer: 'emstudio-core.json', index: 'emstudio-index.json'};
const canvas = document.querySelector('#canvas');
const statusMessage = document.querySelector('#status');
let ready = false;
let sequence = 0;

async function selectWorkflow() {
  const request = ++sequence;
  const hash = location.hash.slice(1);
  const selection = Object.hasOwn(files, hash) ? hash : 'answer';
  for (const link of document.querySelectorAll('nav a')) {
    if (link.hash === '#' + selection) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  if (!ready) return;
  statusMessage.hidden = false;
  statusMessage.textContent = 'Загружается схема…';
  try {
    const response = await fetch('./' + files[selection], {cache: 'no-store'});
    if (!response.ok) throw new Error('workflow');
    const workflow = await response.json();
    if (request !== sequence) return;
    canvas.contentWindow.postMessage(JSON.stringify({command: 'openWorkflow', workflow, canOpenNDV: true}), location.origin);
    canvas.title = workflow.name;
    statusMessage.hidden = true;
  } catch {
    if (request === sequence) statusMessage.textContent = 'Не удалось открыть файл схемы.';
  }
}

window.addEventListener('message', event => {
  if (event.source !== canvas.contentWindow || event.origin !== location.origin || typeof event.data !== 'string') return;
  let message;
  try { message = JSON.parse(event.data); } catch { return; }
  if (message.command === 'n8nReady') {
    ready = true;
    selectWorkflow();
  } else if (message.command === 'error') {
    statusMessage.hidden = false;
    statusMessage.textContent = 'n8n не смог отобразить схему.';
  }
});
window.addEventListener('hashchange', selectWorkflow);
selectWorkflow();
canvas.src = '/workflows/demo';
