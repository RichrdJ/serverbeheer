'use strict';
const $ = (s) => document.querySelector(s);
const KIND = {
  check: 'Controleren', update: 'Updaten', update_reboot: 'Updaten + herstarten', reboot: 'Herstarten',
  snap_delete: 'Snapshot verwijderen', snap_revert: 'Snapshot terugzetten',
};

function h(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, '');
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const k of kids.flat()) {
    if (k == null || k === false) continue;
    e.append(k.nodeType ? k : document.createTextNode(k));
  }
  return e;
}

async function api(method, url, body) {
  const r = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (r.status === 401) { location.href = '/login'; throw new Error('401'); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) {
    const det = d.detail;
    throw new Error(Array.isArray(det) ? det.map((x) => x.msg).join('; ') : det || r.statusText);
  }
  return d;
}

function showError(msg) {
  const e = $('#err');
  e.textContent = msg || '';
  e.hidden = !msg;
}

function ago(ts) {
  if (!ts) return 'nooit';
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return 'zojuist';
  if (s < 3600) return Math.floor(s / 60) + ' min geleden';
  if (s < 86400) return Math.floor(s / 3600) + ' uur geleden';
  return Math.floor(s / 86400) + ' dagen geleden';
}

function uptime(sec) {
  if (!sec) return '';
  const d = Math.floor(sec / 86400), u = Math.floor((sec % 86400) / 3600);
  return d ? `${d}d ${u}u` : `${u}u ${Math.floor((sec % 3600) / 60)}m`;
}

function time(ts) {
  return ts ? new Date(ts * 1000).toLocaleString('nl-NL', { dateStyle: 'short', timeStyle: 'short' }) : '';
}

function diskLine(st) {
  const d = st.disks || [];
  if (!st.online || !d.length) return null;
  const worst = d.reduce((a, b) => (b.pct > a.pct ? b : a));
  const cls = worst.pct >= 95 ? 'error' : worst.pct >= 90 ? 'warntext' : 'muted';
  return h('div', { class: cls + ' small', title: d.map((x) => `${x.mount}: ${x.pct}% van ${x.total_gb} GB`).join('\n') },
    `schijf ${worst.mount} ${worst.pct}% vol`);
}

function supportBadge(st) {
  const sp = st.support;
  if (!st.online || !sp || !sp.eol) return null;
  const end = new Date(sp.eol + 'T00:00:00');
  const days = (end - Date.now()) / 86400000;
  const when = end.toLocaleDateString('nl-NL', { month: 'short', year: 'numeric' });
  if (days < 0 && sp.pro) return h('div', { class: 'muted small' }, 'Ubuntu Pro actief');
  if (days < 0) {
    return h('div', {}, h('span', {
      class: 'badge bad below', title: 'Voor deze versie verschijnen geen reguliere beveiligingsupdates meer',
    }, `Geen updates sinds ${when}`));
  }
  if (days < 180) return h('div', {}, h('span', { class: 'badge warn below' }, `Ondersteuning tot ${when}`));
  return null;
}

// ------------------------------------------------------------------ tabel

let servers = [];
let vmware = { configured: false };

async function load() {
  try {
    servers = await api('GET', '/api/servers');
    render();
  } catch (e) {
    if (e.message !== '401') showError('Kan de serverlijst niet laden: ' + e.message);
  }
}

function running(s) {
  return s.last_job && s.last_job.status === 'running' ? s.last_job : null;
}

// Monitoring: tegels bovenaan, tevens filter op de tabel.
const isOn = (s) => !!(s.status && s.status.checked_at && s.status.online);
const isEol = (st) => !!(st.support && st.support.eol && !st.support.pro && new Date(st.support.eol + 'T00:00:00') < Date.now());
const FILTERS = {
  updates: (s) => isOn(s) && (s.status.updates || []).length > 0,
  security: (s) => isOn(s) && (s.status.updates || []).some((u) => u.security),
  reboot: (s) => isOn(s) && !!s.status.reboot_required,
  disk: (s) => isOn(s) && (s.status.disks || []).some((d) => d.pct >= 90),
  eol: (s) => isOn(s) && isEol(s.status),
  offline: (s) => !!(s.status && s.status.checked_at && !s.status.online) || s.needs_login,
};
let filter = null;

function renderTiles() {
  const count = (k) => servers.filter(FILTERS[k]).length;
  const online = servers.filter(isOn).length;
  const tiles = [
    [null, `${online} / ${servers.length}`, 'Servers online', online === servers.length ? 'ok' : 'warn'],
    ['updates', count('updates'), 'Met updates', 'warn'],
    ['security', count('security'), 'Met beveiligingsupdates', 'bad'],
    ['reboot', count('reboot'), 'Herstart nodig', 'warn'],
    ['disk', count('disk'), 'Schijf 90% of voller', 'bad'],
    ['eol', count('eol'), 'Zonder ondersteuning', 'bad'],
    ['offline', count('offline'), 'Onbereikbaar of login nodig', 'bad'],
  ];
  $('#tiles').hidden = !servers.length;
  $('#tiles').replaceChildren(...tiles.map(([key, num, label, cls]) => h('button', {
    class: 'tile ' + (key && !num ? 'zero' : cls) + (filter === key && key ? ' active' : ''),
    title: key ? 'Klik om de tabel hierop te filteren' : 'Toon alle servers',
    onclick: () => { filter = filter === key ? null : key; render(); },
  }, h('span', { class: 'num' }, String(num)), h('span', { class: 'lbl' }, label))));
}

function render() {
  renderTiles();
  const shown = filter ? servers.filter(FILTERS[filter]) : servers;
  const tb = $('#rows');
  tb.replaceChildren();
  if (servers.length && !shown.length) {
    tb.append(h('tr', {}, h('td', { colspan: 7, class: 'empty' }, 'Geen servers in dit filter. Klik nogmaals op de tegel om alles te tonen.')));
  }
  if (!servers.length) {
    tb.append(h('tr', {}, h('td', { colspan: 7, class: 'empty' }, 'Nog geen servers. Klik op “Server toevoegen”.')));
  }
  let totalUpd = 0, needReboot = 0, offline = 0;
  for (const s of shown) {
    const st = s.status || {};
    const job = running(s);
    const upd = st.updates || [];
    const sec = upd.filter((u) => u.security).length;
    const known = !!st.checked_at;
    if (known && st.online) { totalUpd += upd.length; if (st.reboot_required) needReboot++; }
    if (known && !st.online) offline++;

    let status;
    const off = !!job || s.needs_login;
    if (job) status = h('span', { class: 'badge busy' }, KIND[job.kind] + '…');
    else if (s.needs_login) status = h('span', { class: 'badge warn', title: 'Stel de login in via Bewerken' }, 'Login nodig');
    else if (!known) status = h('span', { class: 'badge' }, 'Onbekend');
    else if (st.online) status = h('span', { class: 'badge ok' }, 'Online');
    else status = h('span', { class: 'badge bad' }, 'Onbereikbaar');

    let updCell = '—';
    if (known && st.online) {
      updCell = upd.length
        ? h('button', { class: 'link', onclick: () => showUpdates(s) },
            `${upd.length} beschikbaar`, sec ? h('span', { class: 'badge bad small' }, `${sec} beveiliging`) : null)
        : h('span', { class: 'muted' }, 'Up-to-date');
    }

    tb.append(h('tr', {},
      h('td', {}, h('button', { class: 'link name', title: 'Details bekijken', onclick: () => showDetail(s) }, s.name),
        h('div', { class: 'muted small' }, `${s.host}:${s.port}`)),
      h('td', {}, st.os_name || (s.os === 'windows' ? 'Windows' : 'Ubuntu'),
        st.online && st.uptime ? h('div', { class: 'muted small' }, 'uptime ' + uptime(st.uptime)) : null,
        diskLine(st), supportBadge(st)),
      h('td', {}, status, known && !st.online && !job && !s.needs_login
        ? h('div', { class: 'error small clamp', title: st.error || '', onclick: () => alert(st.error || '') }, st.error || '')
        : null),
      h('td', { class: 'nowrap' }, updCell,
        s.last_update ? h('div', { class: 'muted small', title: time(s.last_update) }, 'bijgewerkt ' + ago(s.last_update)) : null),
      h('td', {}, known && st.online && st.reboot_required ? h('span', { class: 'badge warn' }, 'Nodig') : '—'),
      h('td', { class: 'muted nowrap' }, ago(st.checked_at)),
      h('td', { class: 'actions' },
        h('button', { disabled: off, onclick: () => act(s, 'check') }, 'Controleren'),
        h('button', { disabled: off, class: upd.length ? 'primary' : '', onclick: () => act(s, 'update') }, 'Updaten'),
        h('button', { disabled: off, onclick: () => act(s, 'update_reboot') }, 'Updaten + herstarten'),
        h('button', { disabled: off, onclick: () => act(s, 'reboot') }, 'Herstarten'),
        h('button', { class: 'ghost', disabled: !s.last_job, onclick: () => showLog(s) }, 'Log'),
        h('button', { class: 'ghost', onclick: () => openForm(s) }, 'Bewerken'),
        h('button', { class: 'ghost danger', disabled: !!job, onclick: () => remove(s) }, 'Verwijderen'))));
  }
  $('#summary').textContent = filter ? `${shown.length} van ${servers.length} servers getoond` : '';
}

// ---------------------------------------------------------------- details

function supportText(st) {
  const sp = st.support;
  if (!sp || !sp.eol) return 'Onbekend';
  const end = new Date(sp.eol + 'T00:00:00');
  const when = end.toLocaleDateString('nl-NL', { month: 'long', year: 'numeric' });
  if (end < Date.now()) return sp.pro ? `Ubuntu Pro actief (regulier afgelopen ${when})` : `Afgelopen sinds ${when}`;
  return `Tot ${when}`;
}

async function showDetail(s) {
  const st = s.status || {};
  const on = isOn(s);
  $('#det-title').textContent = s.name;
  const facts = [
    ['Adres', `${s.host}:${s.port}`],
    ['Besturingssysteem', st.os_name || (s.os === 'windows' ? 'Windows' : 'Ubuntu')],
    ['Status', s.needs_login ? 'Login nodig' : !st.checked_at ? 'Nog niet gecontroleerd' : on ? 'Online' : 'Onbereikbaar'],
    ['Uptime', on && st.uptime ? uptime(st.uptime) : '—'],
    ['Laatste controle', st.checked_at ? `${ago(st.checked_at)} (${time(st.checked_at)})` : 'nooit'],
    ['Laatst bijgewerkt', s.last_update ? `${ago(s.last_update)} (${time(s.last_update)})` : 'nog niet via ServerBeheer'],
    ['Ondersteuning', on ? supportText(st) : '—'],
    ['Herstart nodig', on ? (st.reboot_required ? 'Ja' : 'Nee') : '—'],
    ['VMware-snapshot vóór updaten', !vmware.configured ? 'geen koppeling' : s.snapshot ? `aan (${s.vm_name || 'VM automatisch zoeken'})` : 'uit'],
  ];
  $('#det-facts').replaceChildren(...facts.map(([k, v]) => h('div', {}, h('div', { class: 'muted small' }, k), h('div', {}, v))));
  if (!on && st.error) $('#det-facts').append(h('div', { class: 'error small' }, st.error));

  const disks = on ? (st.disks || []) : [];
  $('#det-disks').replaceChildren(...(disks.length ? disks.map((d) => {
    const fill = h('span', {});
    fill.style.width = Math.min(100, d.pct) + '%';
    return h('div', { class: 'disk' },
      h('div', { class: 'line' }, h('strong', {}, d.mount), h('span', { class: 'muted' }, `${d.pct}% van ${d.total_gb} GB gebruikt`)),
      h('div', { class: 'bar' + (d.pct >= 95 ? ' bad' : d.pct >= 90 ? ' warn' : '') }, fill));
  }) : [h('p', { class: 'muted small' }, 'Geen gegevens. Klik op Controleren om ze op te halen.')]));

  const upd = on ? (st.updates || []) : [];
  $('#det-upd-title').textContent = `Beschikbare updates (${upd.length})`;
  $('#det-updates').replaceChildren(...(upd.length ? upd.map((u) => h('tr', {},
    h('td', {}, u.name), h('td', { class: 'muted' }, u.version || ''),
    h('td', {}, u.security ? h('span', { class: 'badge bad small' }, 'beveiliging') : null)))
    : [h('tr', {}, h('td', { class: 'muted' }, on ? 'Geen updates beschikbaar.' : 'Onbekend.'))]));

  $('#det-jobs').replaceChildren(h('span', { class: 'muted small' }, 'Laden…'));
  $('#dlg-detail').showModal();
  try {
    const jobs = (await api('GET', `/api/servers/${s.id}/jobs`)).filter((j) => j.kind !== 'check').slice(0, 10);
    $('#det-jobs').replaceChildren(...(jobs.length ? jobs.map((j) => h('button', {
      class: 'chip', title: 'Log bekijken', onclick: () => { $('#dlg-detail').close(); showLog(s, j.id); },
    }, `${KIND[j.kind]} ${time(j.started)}`, j.status === 'failed' ? ' ✕' : j.status === 'running' ? ' …' : ' ✓'))
      : [h('span', { class: 'muted small' }, 'Nog geen updates, herstarts of snapshot-acties uitgevoerd.')]));
  } catch (e) { $('#det-jobs').replaceChildren(h('span', { class: 'error small' }, e.message)); }
}
$('#btn-det-close').addEventListener('click', () => $('#dlg-detail').close());

async function act(s, kind) {
  const snap = vmware.configured && s.snapshot
    ? '\n\nEr wordt eerst een VMware-snapshot gemaakt.'
    : '\n\nLet op: er wordt GEEN VMware-snapshot gemaakt.';
  if (kind === 'update' && !confirm(`Alle beschikbare updates installeren op ${s.name}?${snap}`)) return;
  if (kind === 'update_reboot' && !confirm(
    `Alle beschikbare updates installeren op ${s.name} en de server daarna direct herstarten?${snap}`)) return;
  if (kind === 'reboot' && !confirm(`${s.name} nu herstarten?`)) return;
  showError('');
  try {
    const r = await api('POST', `/api/servers/${s.id}/${kind}`);
    await load();
    if (kind !== 'check') showLog(s, r.job_id);
  } catch (e) { showError(e.message); }
}

async function remove(s) {
  if (!confirm(`${s.name} uit ServerBeheer verwijderen? (De server zelf blijft ongemoeid.)`)) return;
  try { await api('DELETE', `/api/servers/${s.id}`); await load(); } catch (e) { showError(e.message); }
}

// --------------------------------------------------------------- updates

function showUpdates(s) {
  $('#upd-title').textContent = `Updates voor ${s.name}`;
  const rows = (s.status.updates || []).map((u) => h('tr', {},
    h('td', {}, u.name), h('td', { class: 'muted' }, u.version || ''),
    h('td', {}, u.security ? h('span', { class: 'badge bad small' }, 'beveiliging') : null)));
  $('#upd-rows').replaceChildren(...rows);
  $('#dlg-updates').showModal();
}
$('#btn-upd-close').addEventListener('click', () => $('#dlg-updates').close());

// ------------------------------------------------------------------- log

let logTimer = null;

async function showLog(s, jobId) {
  clearTimeout(logTimer);
  $('#log-title').textContent = `Log — ${s.name}`;
  $('#log-body').textContent = '';
  $('#dlg-log').open || $('#dlg-log').showModal();
  try {
    const jobs = await api('GET', `/api/servers/${s.id}/jobs`);
    const current = jobId || (jobs[0] && jobs[0].id);
    // Toon alle acties, maar van de (uurlijkse) controles alleen de laatste paar.
    let checks = 0;
    const shown = jobs.filter((j) => j.id === current || j.kind !== 'check' || ++checks <= 4).slice(0, 14);
    $('#log-history').replaceChildren(...shown.map((j) =>
      h('button', { class: 'chip' + (j.id === current ? ' active' : ''), onclick: () => showLog(s, j.id) },
        `${KIND[j.kind]} ${time(j.started)}`, j.status === 'failed' ? ' ✕' : j.status === 'running' ? ' …' : '')));
    if (current) pollJob(current);
  } catch (e) { $('#log-body').textContent = e.message; }
}

async function pollJob(id) {
  try {
    const j = await api('GET', `/api/jobs/${id}`);
    const pre = $('#log-body');
    const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
    pre.textContent = j.log + (j.status === 'running' ? '\n… bezig' : j.status === 'ok' ? '\n✓ Voltooid' : '\n✕ Mislukt');
    if (atBottom) pre.scrollTop = pre.scrollHeight;
    if (j.status === 'running' && $('#dlg-log').open) logTimer = setTimeout(() => pollJob(id), 2000);
    else load();
  } catch (e) { /* venster gesloten of sessie verlopen */ }
}
$('#btn-log-close').addEventListener('click', () => $('#dlg-log').close());
$('#dlg-log').addEventListener('close', () => clearTimeout(logTimer));

// -------------------------------------------------------------- formulier

const form = $('#form-server');
let editing = null;

function syncForm() {
  const win = form.os.value === 'windows';
  const key = !win && form.auth.value === 'key';
  $('#f-auth').hidden = win;
  $('#f-key').hidden = !key;
  $('#f-winrm').hidden = !win;
  form.port.placeholder = win ? (form.winrm_ssl.checked ? '5986' : '5985') : '22';
  $('#pw-label').textContent = key ? 'Sudo-wachtwoord (optioneel)' : 'Wachtwoord';
  form.password.placeholder = editing ? 'leeg laten = ongewijzigd' : '';
  form.private_key.placeholder = editing && editing.auth === 'key'
    ? 'leeg laten = ongewijzigd' : '-----BEGIN OPENSSH PRIVATE KEY-----';
  $('#form-hint').textContent = win
    ? 'Vereist een account met beheerdersrechten en ingeschakelde WinRM (Enable-PSRemoting). Domeinaccount: DOMEIN\\gebruiker.'
    : 'De gebruiker moet sudo-rechten hebben (of root zijn). Bij key-login zonder sudo-wachtwoord is NOPASSWD nodig.';
}

function openForm(s) {
  editing = s || null;
  form.reset();
  $('#form-title').textContent = s ? `${s.name} bewerken` : 'Server toevoegen';
  $('#form-err').hidden = true;
  $('#btn-hostkey').hidden = !(s && s.os === 'ubuntu' && s.has_hostkey);
  if (s) {
    form.name.value = s.name; form.os.value = s.os; form.host.value = s.host; form.port.value = s.port;
    form.username.value = s.username; form.auth.value = s.auth;
    form.winrm_ssl.checked = s.winrm_ssl; form.winrm_verify.checked = s.winrm_verify;
    form.snapshot.checked = s.snapshot; form.vm_name.value = s.vm_name || '';
  }
  syncForm();
  $('#dlg-server').showModal();
}

form.os.addEventListener('change', () => { form.port.value = ''; syncForm(); });
form.auth.addEventListener('change', syncForm);
form.winrm_ssl.addEventListener('change', syncForm);
$('#btn-add').addEventListener('click', () => openForm());
$('#btn-cancel').addEventListener('click', () => $('#dlg-server').close());

$('#btn-hostkey').addEventListener('click', async () => {
  if (!confirm('Opgeslagen SSH host key wissen? Bij de volgende verbinding wordt de nieuwe key vertrouwd.')) return;
  await api('POST', `/api/servers/${editing.id}/reset-hostkey`);
  $('#btn-hostkey').hidden = true;
});

form.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const body = {
    name: form.name.value, os: form.os.value, host: form.host.value,
    port: form.port.value ? Number(form.port.value) : null,
    username: form.username.value, auth: form.auth.value,
    password: form.password.value, private_key: form.private_key.value,
    winrm_ssl: form.winrm_ssl.checked, winrm_verify: form.winrm_verify.checked,
    snapshot: form.snapshot.checked, vm_name: form.vm_name.value,
  };
  try {
    if (editing) await api('PUT', `/api/servers/${editing.id}`, body);
    else await api('POST', '/api/servers', body);
    $('#dlg-server').close();
    load();
  } catch (e) {
    $('#form-err').textContent = e.message;
    $('#form-err').hidden = false;
  }
});

// ------------------------------------------------------------------ kop

$('#btn-check-all').addEventListener('click', async () => {
  try { await api('POST', '/api/check-all'); load(); } catch (e) { showError(e.message); }
});
// ---------------------------------------------------------------- VMware

async function loadVmware() {
  try {
    vmware = await api('GET', '/api/vmware');
    $('#btn-vmware').textContent = vmware.configured ? 'VMware ✓' : 'VMware koppelen';
    $('#btn-import').hidden = !vmware.configured;
    $('#btn-snaps').hidden = !vmware.configured;
  } catch (e) { /* genegeerd; volgende poging bij openen */ }
}

// --------------------------------------------------------------- snapshots

function snapMsg(text) {
  $('#snap-msg').textContent = text || '';
  $('#snap-msg').hidden = !text;
}
async function snapAct(sn, what) {
  const s = servers.find((x) => x.id === sn.server_id);
  const question = what === 'revert'
    ? `${sn.server} TERUGZETTEN naar de snapshot van ${time(sn.created)}?\n\n`
      + 'Alles wat daarna op deze server is veranderd (updates, data, instellingen) gaat verloren. '
      + 'De server wordt hierbij opnieuw opgestart.'
    : `Snapshot van ${sn.server} (${time(sn.created)}) verwijderen? Terugzetten naar dat moment kan daarna niet meer.`;
  if (!confirm(question)) return;
  try {
    const r = await api('POST', `/api/servers/${sn.server_id}/snapshots/${sn.id}/${what}`);
    $('#dlg-snaps').close();
    await load();
    if (s) showLog(s, r.job_id);
  } catch (e) { snapMsg(e.message); }
}
async function openSnaps() {
  snapMsg('');
  const body = $('#snap-rows');
  body.replaceChildren(h('tr', {}, h('td', { colspan: 5, class: 'empty' }, 'Snapshots ophalen uit VMware…')));
  $('#dlg-snaps').open || $('#dlg-snaps').showModal();
  try {
    const list = await api('GET', '/api/vmware/snapshots');
    if (!list.length) {
      body.replaceChildren(h('tr', {}, h('td', { colspan: 5, class: 'empty' }, 'Er staan geen ServerBeheer-snapshots.')));
      return;
    }
    const keep = vmware.retention_days || 0;
    body.replaceChildren(...list.map((sn) => {
      const days = (Date.now() / 1000 - sn.created) / 86400;
      return h('tr', {},
        h('td', {}, h('strong', {}, sn.server)),
        h('td', { class: 'muted' }, sn.vm),
        h('td', {}, sn.name),
        h('td', { class: 'nowrap' + (days > 3 ? ' warntext' : ' muted'), title: time(sn.created) },
          ago(sn.created), keep ? h('div', { class: 'muted small' }, `wordt verwijderd na ${keep} dagen`) : null),
        h('td', { class: 'actions' },
          h('button', { onclick: () => snapAct(sn, 'revert') }, 'Terugzetten'),
          h('button', { class: 'ghost danger', onclick: () => snapAct(sn, 'delete') }, 'Verwijderen')));
    }));
  } catch (e) {
    body.replaceChildren();
    snapMsg(e.message);
  }
}
$('#btn-snaps').addEventListener('click', openSnaps);
$('#btn-snap-refresh').addEventListener('click', openSnaps);
$('#btn-snap-close').addEventListener('click', () => $('#dlg-snaps').close());

// ---------------------------------------------------------- VM's importeren

const impForm = $('#form-import');
function impMsg(text, ok) {
  const m = $('#imp-msg');
  m.textContent = text || '';
  m.className = 'small ' + (ok ? 'muted' : 'error');
  m.hidden = !text;
}
function impRows(vms) {
  if (!vms.length) return [h('tr', {}, h('td', { colspan: 5, class: 'empty' }, 'Geen VM’s gevonden.'))];
  return vms.map((v) => {
    const can = !v.linked && !!v.os;
    const note = v.linked ? 'Al gekoppeld' : !v.os ? 'Niet ondersteund' : !v.powered_on ? 'Staat uit'
      : !v.ip ? 'Geen IP bekend' : '';
    return h('tr', {},
      h('td', {}, h('input', { type: 'checkbox', value: v.name, disabled: !can, checked: can && v.powered_on && !!v.ip })),
      h('td', {}, h('strong', {}, v.name)),
      h('td', {}, v.guest || '—'),
      h('td', { class: 'muted' }, v.ip || v.hostname || '—'),
      h('td', { class: 'muted small' }, note));
  });
}
async function openImport() {
  impForm.reset();
  impMsg('');
  $('#imp-rows').replaceChildren(h('tr', {}, h('td', { colspan: 5, class: 'empty' }, 'VM’s ophalen uit VMware…')));
  $('#dlg-import').open || $('#dlg-import').showModal();
  try {
    $('#imp-rows').replaceChildren(...impRows(await api('GET', '/api/vmware/vms')));
  } catch (e) {
    $('#imp-rows').replaceChildren();
    impMsg(e.message);
  }
}
$('#btn-import').addEventListener('click', openImport);
$('#btn-imp-cancel').addEventListener('click', () => $('#dlg-import').close());
$('#imp-all').addEventListener('change', (ev) => {
  document.querySelectorAll('#imp-rows input:not(:disabled)').forEach((i) => { i.checked = ev.target.checked; });
});
impForm.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const names = [...document.querySelectorAll('#imp-rows input:checked')].map((i) => i.value);
  if (!names.length) return impMsg('Vink minstens één VM aan.');
  impMsg('Importeren…', true);
  try {
    const r = await api('POST', '/api/vmware/import', {
      names,
      linux_user: impForm.linux_user.value, linux_password: impForm.linux_password.value,
      windows_user: impForm.windows_user.value, windows_password: impForm.windows_password.value,
    });
    await load();
    await openImport();
    impMsg(`${r.added} server(s) toegevoegd.` + (r.skipped.length ? ' Overgeslagen: ' + r.skipped.join('; ') : ''), !r.skipped.length);
  } catch (e) { impMsg(e.message); }
});

const vmForm = $('#form-vmware');
function vmMsg(text, ok) {
  const m = $('#vm-msg');
  m.textContent = text || '';
  m.className = 'small ' + (ok ? 'muted' : 'error');
  m.hidden = !text;
}
function vmBody() {
  return {
    host: vmForm.host.value, port: vmForm.port.value ? Number(vmForm.port.value) : 443,
    username: vmForm.username.value, password: vmForm.password.value,
    verify: vmForm.verify.checked, cleanup: vmForm.cleanup.checked,
    retention_days: vmForm.retention_days.value ? Number(vmForm.retention_days.value) : 0,
  };
}
$('#btn-vmware').addEventListener('click', () => {
  vmForm.reset();
  vmMsg('');
  if (vmware.configured) {
    vmForm.host.value = vmware.host; vmForm.port.value = vmware.port; vmForm.username.value = vmware.username;
    vmForm.verify.checked = vmware.verify; vmForm.cleanup.checked = vmware.cleanup;
    vmForm.retention_days.value = vmware.retention_days || 0;
  }
  vmForm.password.placeholder = vmware.configured ? 'leeg laten = ongewijzigd' : '';
  $('#btn-vm-delete').hidden = !vmware.configured;
  $('#dlg-vmware').showModal();
});
$('#btn-vm-cancel').addEventListener('click', () => $('#dlg-vmware').close());
$('#btn-vm-test').addEventListener('click', async () => {
  if (!vmForm.reportValidity()) return;
  vmMsg('Verbinden…', true);
  try { vmMsg('Verbonden: ' + (await api('POST', '/api/vmware/test', vmBody())).info, true); }
  catch (e) { vmMsg(e.message); }
});
$('#btn-vm-delete').addEventListener('click', async () => {
  if (!confirm('VMware-koppeling verwijderen? Er worden dan geen snapshots meer gemaakt vóór updates.')) return;
  await api('DELETE', '/api/vmware');
  $('#dlg-vmware').close();
  loadVmware();
});
vmForm.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  try {
    await api('PUT', '/api/vmware', vmBody());
    $('#dlg-vmware').close();
    loadVmware();
  } catch (e) { vmMsg(e.message); }
});

const pwForm = $('#form-password');
$('#btn-password').addEventListener('click', () => {
  pwForm.reset();
  $('#pw-err').hidden = true;
  $('#dlg-password').showModal();
});
$('#btn-pw-cancel').addEventListener('click', () => $('#dlg-password').close());
pwForm.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const fail = (msg) => { $('#pw-err').textContent = msg; $('#pw-err').hidden = false; };
  if (pwForm.new.value !== pwForm.confirm.value) return fail('De nieuwe wachtwoorden zijn niet gelijk');
  try {
    await api('POST', '/api/password', { current: pwForm.current.value, new: pwForm.new.value });
    $('#dlg-password').close();
  } catch (e) { fail(e.message); }
});

$('#btn-logout').addEventListener('click', async () => {
  await api('POST', '/api/logout');
  location.href = '/login';
});

loadVmware();
load();
setInterval(load, 5000);
