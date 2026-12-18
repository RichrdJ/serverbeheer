'use strict';
// Gedeeld door de inlogpagina en de eerste-keer-pagina (setup).
const form = document.getElementById('login');
form.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const err = document.getElementById('err');
  const fail = (msg) => { err.textContent = msg; err.hidden = false; };
  err.hidden = true;
  if (form.confirm && form.confirm.value !== form.password.value) {
    return fail('De wachtwoorden zijn niet gelijk');
  }
  const r = await fetch(form.dataset.endpoint || '/api/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: form.username.value, password: form.password.value }),
  });
  if (r.ok) { location.href = '/'; return; }
  const d = await r.json().catch(() => ({}));
  const det = d.detail;
  fail(Array.isArray(det) ? 'Ongeldige invoer (gebruikersnaam: alleen letters, cijfers en . _ - @)' : det || 'Mislukt');
});
