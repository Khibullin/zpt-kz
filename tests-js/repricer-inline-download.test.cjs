const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../repricer/templates/repricer/price_panel_script.html'), 'utf8').replace(/<\/?script>/g, '');

async function submit(action, response) {
  let handler, prevented = false, fetched, clicked = false;
  const status = {textContent: 'Initial'};
  const panel = {outerHTML: '', dataset: {}};
  const button = {disabled: false, isConnected: true, name: 'action', value: action, dataset: {}};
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
  vm.runInNewContext(source, {document, window: {scrollY: 0, scrollTo: () => {}}, FormData: class {
    constructor() {this.values = new Map([['selected', ['test-selected-sku']]]);}
    get(name) {return this.values.get(name);}
    getAll(name) {const value = this.values.get(name); return value === undefined ? [] : Array.isArray(value) ? value : [value];}
    set(name, value) {this.values.set(name, value);}
  },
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

test('editing a proposal updates its change and marks only the draft dirty', () => {
  const handlers = {};
  const delta = {textContent: ''}, percent = {textContent: ''};
  const row = {querySelector: selector => selector === '[data-proposal-delta]' ? delta : percent};
  const input = {value: '2036', dataset: {original: '2050', current: '2100'},
    matches: selector => selector === '[data-proposal-input]', closest: () => row};
  const document = {addEventListener: (name, handler) => {handlers[name] = handler;},
    getElementById: () => null, querySelector: () => null, querySelectorAll: () => []};
  vm.runInNewContext(source, {document});
  handlers.input({target: input});
  assert.equal(input.dataset.dirty, '1');
  assert.equal(delta.textContent, '-64 ₸');
  assert.equal(percent.textContent, '-3,05%');
  input.value = '2050'; handlers.input({target: input});
  assert.equal(input.dataset.dirty, '0');
  input.value = '0'; handlers.input({target: input});
  assert.equal(delta.textContent, '—');
  assert.equal(percent.textContent, '');
});

