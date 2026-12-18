const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../repricer/templates/repricer/price_panel_script.html'), 'utf8').replace(/<\/?script>/g, '');

async function submit(action, response) {
  let handler, prevented = false, fetched, clicked = false;
  const status = {textContent: 'Initial'};
  const panel = {outerHTML: ''};
  const button = {disabled: false, isConnected: true, name: 'action', value: action};
  // An input named "action" shadows HTMLFormElement.action in real browsers.
  const form = {action: {toString: () => '[object HTMLInputElement]'}, actionValue: action,
    dataset: {}, querySelector: () => null, closest: () => panel, getAttribute: name => name === 'action' ? '/office/repricer/prepare-kaspi-prices/' : null};
  const document = {
    addEventListener: (_event, callback) => {handler = callback;},
    getElementById: id => id === 'kaspi-file-status' ? status : panel,
    querySelector: () => null, querySelectorAll: () => [],
    createElement: () => ({click: () => {clicked = true;}, remove: () => {}}),
    body: {appendChild: () => {}},
  };
  vm.runInNewContext(source, {document, window: {scrollY: 0, scrollTo: () => {}}, FormData: class {constructor() {this.action = undefined;} get() {return this.action;} set(_name, value) {this.action = value;}},
    fetch: async (url, options) => {fetched = {url, options}; return response;},
    URL: {createObjectURL: () => 'blob:result', revokeObjectURL: () => {}}, setTimeout: () => {}});
  await handler({target: form, submitter: button, preventDefault: () => {prevented = true;}});
  assert.equal(prevented, true);
  assert.equal(fetched.url, '/office/repricer/prepare-kaspi-prices/');
  assert.equal(fetched.options.credentials, 'same-origin');
  assert.equal(fetched.options.body.get('action'), action);
  assert.equal(button.disabled, false);
  return {status: status.textContent, html: panel.outerHTML, clicked};
}

test('native file download stays on the page and reports prepared prices', async () => {
  const response = {ok: true, headers: {get: key => ({'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'Content-Disposition': 'attachment; filename="Kaspi_prices.xlsx"', 'X-Kaspi-Changed': '3'}[key])}, blob: async () => ({})};
  const result = await submit('download', response);
  assert.equal(result.clicked, true);
  assert.match(result.status, /Изменений: 3/);
});

test('original download reports unchanged source instead of completed repricing', async () => {
  const response = {ok: true, headers: {get: key => ({'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'Content-Disposition': 'attachment; filename="ACTIVE_original.xlsx"', 'X-Kaspi-Changed': '0'}[key])}, blob: async () => ({})};
  const result = await submit('download_source', response);
  assert.equal(result.clicked, true);
  assert.match(result.status, /Скачан исходный ACTIVE без изменения цен/);
  assert.doesNotMatch(result.status, /Файл подготовлен|Загрузите файл в Kaspi/);
});

test('saving floors replaces the same panel with the recalculated result', async () => {
  const result = await submit('save_floors', {ok: true, headers: {get: () => 'application/json'},
    json: async () => ({panel: '<div>Updated plan</div>', status: 'Расчёт обновлён.'})});
  assert.equal(result.html, '<div>Updated plan</div>');
  assert.match(result.status, /Расчёт обновлён/);
  assert.equal(result.clicked, false);
});

test('stale plan error updates the panel without a download or navigation', async () => {
  const result = await submit('download', {ok: false, headers: {get: () => 'application/json'},
    json: async () => ({panel: '<div>Fresh plan</div>', error: 'Расчёт устарел'})});
  assert.equal(result.status, 'Расчёт устарел');
  assert.equal(result.clicked, false);
});

test('server failure does not leave a perpetual preparation status', async () => {
  const result = await submit('download', {ok: false, headers: {get: () => 'text/html'}});
  assert.match(result.status, /Не удалось получить файл/);
  assert.equal(result.clicked, false);
});
