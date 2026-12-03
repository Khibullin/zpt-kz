const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
function control(dataset = {}, checked = false) {
  return {dataset, checked, disabled:false, indeterminate:false, events:{},
    addEventListener(event, fn) { this.events[event] = fn; }};
}
function setup(disabled = false) {
  const inputs = ['stock','basket'].flatMap(section => ['view','change','export'].map(action => control({section,action})));
  if (disabled) inputs.find(input => input.dataset.section === 'basket' && input.dataset.action === 'export').disabled = true;
  const main = control({});
  const row = control({row:'stock'});
  const column = control({column:'change'});
  const views = control({column:'view'});
  const clear = control();
  const masters = [main,row,column,views];
  const form = {
    querySelectorAll(selector) { return selector.startsWith('[name=') ? inputs.filter(input => !input.disabled) : masters; },
    querySelector() { return clear; },
  };
  vm.runInNewContext(fs.readFileSync('static/office/permissions.js','utf8'), {document:{querySelector(){return form;}}});
  const click = (input, checked) => { input.checked = checked; input.events.change(); };
  return {inputs,main,row,column,views,clear,click};
}
test('global selection, row deselection and clear keep partial-state indicators', () => {
  const ui=setup();
  ui.click(ui.main,true); assert.ok(ui.inputs.every(input=>input.checked));
  ui.click(ui.row,false); assert.equal(ui.inputs.filter(input=>input.checked).length,3);
  assert.equal(ui.main.indeterminate,true);
  ui.clear.events.click(); assert.ok(ui.inputs.every(input=>!input.checked));
  assert.equal(ui.main.indeterminate,false);
});
test('column and individual actions require view; unavailable permissions stay unchecked', () => {
  const ui=setup(true);
  ui.click(ui.column,true);
  assert.equal(ui.inputs.filter(input=>input.checked).length,4);
  ui.click(ui.views,false); assert.ok(ui.inputs.every(input=>!input.checked));
  ui.click(ui.main,true);
  assert.ok(ui.inputs.filter(input=>!input.disabled).every(input=>input.checked));
  assert.equal(ui.inputs.find(input=>input.disabled).checked,false);
  const view=ui.inputs.find(input=>input.dataset.section==='stock'&&input.dataset.action==='view');
  ui.click(view,false);
  assert.ok(ui.inputs.filter(input=>input.dataset.section==='stock').every(input=>!input.checked));
});
test('show password reveals only the current field and can hide it again', () => {
  const fields=['password','new_password1'].map((name,index)=>({name,id:'field-'+index,type:'password',insertAdjacentElement(position,button){this.button=button;}}));
  const document={querySelectorAll(){return fields;},createElement(){return {style:{},attrs:{},events:{},setAttribute(k,v){this.attrs[k]=v;},addEventListener(e,fn){this.events[e]=fn;}};}};
  vm.runInNewContext(fs.readFileSync('static/office/passwords.js','utf8'),{document});
  fields[1].button.events.click();
  assert.equal(fields[1].type,'text');assert.equal(fields[0].type,'password');
  assert.equal(fields[1].button.attrs['aria-pressed'],'true');
  fields[1].button.events.click();assert.equal(fields[1].type,'password');
  assert.equal(fields[0].autocomplete,'current-password');
  assert.equal(fields[1].autocomplete,'new-password');
});
