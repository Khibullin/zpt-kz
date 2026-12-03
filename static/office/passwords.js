(() => {
  document.querySelectorAll('input[type="password"]').forEach(input => {
    input.autocomplete = input.name === 'password' || input.name === 'old_password' ? 'current-password' : 'new-password';
    const button = document.createElement('button');
    button.type = 'button'; button.textContent = 'Показать пароль';
    button.setAttribute('aria-controls', input.id); button.setAttribute('aria-pressed', 'false');
    button.style.cssText = 'margin:6px 0;width:auto;font-size:13px;cursor:pointer';
    button.addEventListener('click', () => {
      const show = input.type === 'password'; input.type = show ? 'text' : 'password';
      button.textContent = show ? 'Скрыть пароль' : 'Показать пароль';
      button.setAttribute('aria-pressed', String(show));
    });
    input.insertAdjacentElement('afterend', button);
  });
})();
