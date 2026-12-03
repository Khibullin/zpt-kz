(() => {
  const form = document.querySelector('#permission-form'); if (!form) return;
  const all = [...form.querySelectorAll('[name="grant"]:not(:disabled)')];
  const masters = [...form.querySelectorAll('[data-all], [data-row], [data-column]')];
  const group = master => all.filter(input => (!master.dataset.row || input.dataset.section === master.dataset.row) && (!master.dataset.column || input.dataset.action === master.dataset.column));
  function sync() {
    masters.forEach(master => {
      const items = group(master), n = items.filter(input => input.checked).length;
      master.checked = items.length > 0 && n === items.length;
      master.indeterminate = n > 0 && n < items.length;
      master.disabled = !items.length;
    });
  }
  masters.forEach(master => master.addEventListener('change', () => {
    group(master).forEach(input => { input.checked = master.checked; });
    if (master.checked) all.filter(input => input.checked && input.dataset.action !== 'view').forEach(input => {
      const view = all.find(other => other.dataset.section === input.dataset.section && other.dataset.action === 'view');
      if (view) view.checked = true;
    });
    if (master.dataset.column === 'view' && !master.checked) all.forEach(input => { input.checked = false; });
    sync();
  }));
  all.forEach(input => input.addEventListener('change', () => {
    const row = all.filter(other => other.dataset.section === input.dataset.section);
    if (input.dataset.action === 'view' && !input.checked) row.forEach(other => { other.checked = false; });
    if (input.checked) row.find(other => other.dataset.action === 'view').checked = true;
    sync();
  }));
  form.querySelector('[data-clear]').addEventListener('click', () => { all.forEach(input => { input.checked = false; }); sync(); });
  sync();
})();
