(() => {
  'use strict';
  const root = document.getElementById('app');
  const CSRF = root.dataset.csrf;
  const TITLES = {};
  document.querySelectorAll('.nav-item').forEach((b) => (TITLES[b.dataset.section] = b.textContent.trim()));

  // ---------- helpers ----------
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
  const $ = (id) => document.getElementById(id);
  const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString() : '—');

  function toast(message, isError = false) {
    const box = $('toast');
    box.textContent = message;
    box.classList.toggle('error', isError);
    box.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => (box.hidden = true), 4200);
  }

  async function api(path, { method = 'GET', body, form } = {}) {
    const headers = {};
    const options = { method, credentials: 'same-origin', headers };
    if (method !== 'GET') headers['X-CSRF-Token'] = CSRF;
    if (form) {
      options.body = form;
    } else if (body !== undefined) {
      headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    if (response.status === 401) {
      window.location.href = '/login';
      throw new Error('Session expired');
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = typeof data.detail === 'object' ? data.detail.message : data.detail;
      throw new Error(detail || `Request failed (${response.status})`);
    }
    return data;
  }

  function badge(status) {
    const good = ['sent', 'delivered', 'connected'];
    const bad = ['failed', 'blocked', 'crashed', 'disconnected'];
    const cls = good.includes(status) ? 'ok' : bad.includes(status) ? 'bad' : 'warn';
    return `<span class="badge ${cls}">${esc(status)}</span>`;
  }

  // ---------- navigation ----------
  const loaders = {
    overview: loadOverview,
    connection: loadConnection,
    contacts: loadContacts,
    history: loadHistory,
    otp: loadOtp,
    activity: loadActivity,
    settings: loadSettings,
    health: loadHealth,
  };

  function show(section) {
    document.querySelectorAll('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.section === section));
    document.querySelectorAll('.section').forEach((s) => s.classList.toggle('active', s.id === `sec-${section}`));
    $('page-title').textContent = TITLES[section] || 'RB WhatsApp Manager';
    $('sidebar').classList.remove('open');
    history.replaceState(null, '', `#${section}`);
    if (loaders[section]) loaders[section]().catch((e) => toast(e.message, true));
  }

  document.querySelectorAll('.nav-item').forEach((b) =>
    b.addEventListener('click', () => show(b.dataset.section)));
  $('menu-btn').addEventListener('click', () => $('sidebar').classList.toggle('open'));

  // ---------- live status ----------
  function applyConnection(conn) {
    const pill = $('status-pill');
    pill.className = `status-pill ${conn.status}`;
    const labels = {
      connected: 'WhatsApp connected',
      awaiting_scan: 'Scan QR to pair',
      starting: 'Starting browser…',
      disconnected: 'Disconnected',
      crashed: 'Browser crashed · retrying',
      disabled: 'Browser connection disabled',
    };
    $('status-text').textContent = labels[conn.status] || conn.status;
    if ($('sec-connection').classList.contains('active')) renderConnection(conn);
  }

  function connect() {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
    const socket = new WebSocket(`${scheme}://${location.host}/ws/status`);
    socket.onmessage = (event) => {
      const data = JSON.parse(event.data);
      applyConnection(data.connection);
      if ($('sec-overview').classList.contains('active')) renderQueue(data.queue);
    };
    socket.onclose = () => setTimeout(connect, 4000);
  }

  // ---------- overview ----------
  function renderQueue(q) {
    $('ov-queued').textContent = q.queued + q.sending;
    $('ov-sent').textContent = q.sent + q.delivered;
    $('ov-failed').textContent = q.failed + q.blocked;
  }

  async function loadOverview() {
    const s = await api('/api/status');
    $('ov-conn').textContent = s.connection.status.replace('_', ' ');
    renderQueue(s.queue);
    $('ov-contacts').textContent = s.contacts;
    $('ov-messageable').textContent = s.messageable_contacts;
    applyConnection(s.connection);
  }

  // ---------- connection ----------
  function renderConnection(c) {
    $('conn-status').textContent = {
      connected: 'Connected. Messages will be sent from this linked browser.',
      awaiting_scan: 'Open WhatsApp on your phone and scan the code below.',
      starting: 'Starting the WhatsApp Web browser…',
      disconnected: c.last_error || 'Disconnected. Waiting to reconnect.',
      crashed: `Browser crashed (${c.last_error || 'unknown'}). Restarting with backoff.`,
      disabled: 'The browser connection is disabled on this server (RB_WA_BROWSER=0).',
    }[c.status] || c.status;
    const box = $('qr-box');
    if (c.status === 'awaiting_scan' && c.qr_data_url) {
      box.innerHTML = `<img alt="WhatsApp pairing QR code" src="${c.qr_data_url}">`;
    } else if (c.status === 'connected') {
      box.innerHTML = '<span class="badge ok">Paired and connected</span>';
    } else {
      box.innerHTML = '<span class="muted">Waiting for QR code…</span>';
    }
    $('conn-details').innerHTML = [
      ['Status', c.status],
      ['Connected since', fmtTime(c.connected_since)],
      ['Browser restarts', c.restarts],
      ['Last error', c.last_error || '—'],
      ['Mode', 'Unofficial WhatsApp Web automation'],
    ].map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
    $('conn-unavailable').innerHTML = Object.values(c.unavailable_features || {})
      .map((text) => `<li>${esc(text)}</li>`).join('');
  }

  async function loadConnection() {
    renderConnection(await api('/api/connection'));
  }

  $('conn-refresh').addEventListener('click', async () => {
    try { await api('/api/connection/refresh', { method: 'POST' }); toast('QR refresh requested'); }
    catch (e) { toast(e.message, true); }
  });
  $('conn-logout').addEventListener('click', async () => {
    if (!confirm('Clear the local WhatsApp session? You will need to scan a new QR code.')) return;
    try { await api('/api/connection/logout', { method: 'POST' }); toast('Local session cleared'); loadConnection(); }
    catch (e) { toast(e.message, true); }
  });

  // ---------- send ----------
  $('send-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const f = event.target;
    try {
      const data = await api('/api/message/send', {
        method: 'POST',
        body: { phone: f.phone.value, message: f.message.value, force: f.force.checked },
      });
      toast(`Queued message #${data.message.id}`);
      f.message.value = '';
    } catch (e) { toast(e.message, true); }
  });

  $('media-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const f = event.target;
    const form = new FormData(f);
    form.set('force', f.force.checked ? 'true' : 'false');
    try {
      const data = await api('/api/message/media', { method: 'POST', form });
      toast(`Queued ${data.message.kind} #${data.message.id}`);
      f.reset();
    } catch (e) { toast(e.message, true); }
  });

  // ---------- contacts ----------
  async function loadContacts() {
    const search = $('contact-search').value.trim();
    const data = await api(`/api/contacts?limit=300${search ? `&search=${encodeURIComponent(search)}` : ''}`);
    const labels = {
      ok: '<span class="badge ok">consented</span>',
      no_consent: '<span class="badge warn">no consent</span>',
      consent_withdrawn: '<span class="badge bad">withdrawn</span>',
      opted_out: '<span class="badge bad">opted out</span>',
    };
    $('contacts-body').innerHTML = data.items.map((c) => `
      <tr>
        <td>${esc(c.phone)}</td><td>${esc(c.name)}</td><td>${esc(c.tags)}</td>
        <td>${labels[c.consent_state] || esc(c.consent_state)}</td>
        <td class="row gap">
          <button class="btn" data-consent="${esc(c.phone)}" data-granted="true" type="button">Consent</button>
          <button class="btn ghost" data-consent="${esc(c.phone)}" data-granted="false" type="button">Withdraw</button>
          <button class="btn danger" data-optout="${esc(c.phone)}" type="button">Opt out</button>
        </td>
      </tr>`).join('') || '<tr><td colspan="5" class="muted">No contacts yet.</td></tr>';
  }

  $('contact-search').addEventListener('input', debounce(() => loadContacts().catch((e) => toast(e.message, true)), 250));

  $('contact-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const f = event.target;
    try {
      await api('/api/contacts', { method: 'POST', body: { phone: f.phone.value, name: f.name.value, tags: f.tags.value } });
      toast('Contact saved'); f.reset(); loadContacts();
    } catch (e) { toast(e.message, true); }
  });

  $('contacts-body').addEventListener('click', async (event) => {
    const consent = event.target.closest('[data-consent]');
    const optout = event.target.closest('[data-optout]');
    try {
      if (consent) {
        await api('/api/contacts/consent', {
          method: 'POST',
          body: { phone: consent.dataset.consent, granted: consent.dataset.granted === 'true', source: 'dashboard' },
        });
        toast('Consent recorded');
      } else if (optout) {
        if (!confirm('Add this number to the opt-out list? This cannot be undone from the dashboard.')) return;
        await api('/api/contacts/optout', { method: 'POST', body: { phone: optout.dataset.optout, reason: 'operator' } });
        toast('Opt-out recorded');
      } else return;
      loadContacts();
    } catch (e) { toast(e.message, true); }
  });

  // ---------- CSV ----------
  $('csv-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const out = $('csv-result');
    try {
      const data = await api('/api/contacts/import', { method: 'POST', form: new FormData(event.target) });
      out.hidden = false;
      out.textContent = JSON.stringify(data, null, 2);
      toast(`Imported ${data.created} new, ${data.updated} updated`);
    } catch (e) { out.hidden = false; out.textContent = e.message; toast(e.message, true); }
  });

  // ---------- history ----------
  async function loadHistory() {
    const status = $('history-filter').value;
    const data = await api(`/api/messages?limit=200${status ? `&status=${status}` : ''}`);
    $('history-body').innerHTML = data.items.map((m) => `
      <tr>
        <td>${m.id}</td><td>${esc(m.phone)}</td><td>${esc(m.kind)}</td>
        <td>${esc(m.media_name ? `${m.media_name}${m.body ? ' — ' + m.body : ''}` : m.body)}</td>
        <td>${badge(m.status)}</td><td>${esc(m.error || '')}</td><td>${fmtTime(m.sent_at || m.created_at)}</td>
      </tr>`).join('') || '<tr><td colspan="7" class="muted">No messages yet.</td></tr>';
  }
  $('history-filter').addEventListener('change', () => loadHistory().catch((e) => toast(e.message, true)));

  // ---------- OTP ----------
  async function loadOtp() {
    const data = await api('/api/otp?limit=100');
    $('otp-body').innerHTML = data.items.map((o) => `
      <tr><td>${esc(o.phone)}</td><td>${esc(o.purpose)}</td><td>${o.delivery_status ? badge(o.delivery_status) : '—'}</td>
      <td>${o.attempts}</td><td>${o.consumed ? 'yes' : 'no'}</td><td>${fmtTime(o.expires_at)}</td></tr>`).join('')
      || '<tr><td colspan="6" class="muted">No codes issued yet.</td></tr>';
  }

  $('otp-send-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const f = event.target;
    try {
      const data = await api('/api/otp/send', { method: 'POST', body: { phone: f.phone.value, purpose: f.purpose.value } });
      toast(`Code queued (delivery: ${data.delivery_status})`);
      loadOtp();
    } catch (e) { toast(e.message, true); }
  });

  $('otp-verify-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const f = event.target;
    try {
      const data = await api('/api/otp/verify', {
        method: 'POST',
        body: { phone: f.phone.value, code: f.code.value, purpose: f.purpose.value },
      });
      toast(data.valid ? 'Code verified' : `Not verified: ${data.reason.replace(/_/g, ' ')}`, !data.valid);
      loadOtp();
    } catch (e) { toast(e.message, true); }
  });

  // ---------- explorer ----------
  $('explorer-run').addEventListener('click', async () => {
    const path = $('explorer-endpoint').value;
    $('explorer-output').textContent = 'Running…';
    try {
      const data = await api(path);
      $('explorer-output').textContent = JSON.stringify(data, null, 2);
    } catch (e) { $('explorer-output').textContent = `Error: ${e.message}`; }
  });

  // ---------- activity ----------
  async function loadActivity() {
    const [logs, apiLogs] = await Promise.all([api('/api/logs?limit=200'), api('/api/api-logs?limit=200')]);
    $('activity-body').innerHTML = logs.items.map((l) => `
      <tr><td>${fmtTime(l.created_at)}</td><td>${badge(l.level === 'info' ? 'connected' : l.level === 'warning' ? 'warn' : 'failed')}</td>
      <td>${esc(l.category)}</td><td>${esc(l.message)}</td></tr>`).join('') || '<tr><td colspan="4" class="muted">No activity yet.</td></tr>';
    $('apilog-body').innerHTML = apiLogs.items.map((l) => `
      <tr><td>${fmtTime(l.created_at)}</td><td>${esc(l.method)}</td><td>${esc(l.path)}</td><td>${l.status}</td><td>${esc(l.auth_kind)}</td></tr>`).join('');
  }

  // ---------- settings ----------
  async function loadSettings() {
    const data = await api('/api/settings');
    const form = $('settings-form');
    Object.entries(data).forEach(([k, v]) => { if (form[k]) form[k].value = v; });
  }

  $('settings-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const body = {};
    new FormData(event.target).forEach((v, k) => (body[k] = v));
    try {
      await api('/api/settings', { method: 'PUT', body });
      toast('Settings saved');
    } catch (e) { toast(e.message, true); }
  });

  // ---------- security ----------
  $('pin-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const f = event.target;
    try {
      await api('/auth/change-pin', { method: 'POST', body: { current_pin: f.current_pin.value, new_pin: f.new_pin.value } });
      toast('PIN changed. Other sessions were signed out.');
      f.reset();
    } catch (e) { toast(e.message, true); }
  });

  $('rotate-key').addEventListener('click', async () => {
    if (!confirm('Generate a new API key? The previous key stops working immediately.')) return;
    try {
      const data = await api('/api/security/rotate-api-key', { method: 'POST' });
      const out = $('api-key-output');
      out.hidden = false;
      out.textContent = `${data.api_key}\n\n${data.note}`;
    } catch (e) { toast(e.message, true); }
  });

  // ---------- health ----------
  async function loadHealth() {
    const h = await api('/api/system/health');
    $('health-details').innerHTML = [
      ['Database', h.database],
      ['Disk free', `${h.disk_free_mb} MB of ${h.disk_total_mb} MB`],
      ['Uptime', `${Math.floor(h.uptime_seconds / 60)} min`],
      ['WhatsApp', h.whatsapp],
      ['Browser enabled', String(h.browser_enabled)],
      ['Queued', h.queue.queued],
      ['Failed', h.queue.failed],
    ].map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
  }
  $('health-refresh').addEventListener('click', () => loadHealth().catch((e) => toast(e.message, true)));

  // ---------- sign out ----------
  $('logout-btn').addEventListener('click', async () => {
    try { await api('/auth/logout', { method: 'POST' }); } catch (_) { /* ignore */ }
    window.location.href = '/login';
  });

  function debounce(fn, ms) {
    let t;
    return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
  }

  // ---------- boot ----------
  connect();
  const initial = (location.hash || '#overview').slice(1);
  show(TITLES[initial] ? initial : 'overview');
})();
