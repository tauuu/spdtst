(() => {
  const state = {
    config: null,
    summary: null,
    status: null,
    results: [],
    loading: false,
  };

  const el = (id) => document.getElementById(id);

  function fmtTime(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    // Show local time, but label UTC in table header; keep readable.
    return d.toLocaleString('ru-RU', { hour12: false });
  }

  function fmtTimeUtc(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toISOString().replace('T', ' ').replace(/\.\d+Z$/, 'Z');
  }

  function fmtMbps(v) {
    if (v === null || v === undefined || v === '') return '—';
    const n = Number(v);
    if (!Number.isFinite(n)) return '—';
    return n.toFixed(2);
  }

  function fmtLatency(v) {
    if (v === null || v === undefined || v === '') return '—';
    const n = Number(v);
    if (!Number.isFinite(n)) return '—';
    return `${Math.round(n)} ms`;
  }

  function fmtBytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n <= 0) return '—';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function escapeHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function setStatus(id, msg, kind) {
    const node = el(id);
    node.textContent = msg || '';
    node.className = `status-text ${kind || ''}`.trim();
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
      ...opts,
    });
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = text; }
    if (!res.ok) {
      const detail = data && data.detail ? data.detail : (typeof data === 'string' ? data : res.statusText);
      throw new Error(detail || `HTTP ${res.status}`);
    }
    return data;
  }

  function getProxiesFromForm() {
    const rows = Array.from(document.querySelectorAll('#proxiesBody tr[data-row]'));
    return rows.map((row) => {
      const name = row.querySelector('[data-field="name"]').value.trim();
      const host = row.querySelector('[data-field="host"]').value.trim();
      const portRaw = row.querySelector('[data-field="port"]').value;
      const enabled = row.querySelector('[data-field="enabled"]').checked;
      return { name, host, port: portRaw === '' ? '' : Number(portRaw), enabled };
    }).filter((p) => p.host || p.name || p.port !== '');
  }

  function renderProxyRows(proxies) {
    const body = el('proxiesBody');
    body.innerHTML = '';
    const list = (proxies && proxies.length) ? proxies : [{ name: '', host: '', port: 1080, enabled: true }];
    for (const p of list) {
      const tr = document.createElement('tr');
      tr.setAttribute('data-row', '1');
      tr.innerHTML = `
        <td><input type="text" data-field="name" placeholder="Напр. nl-vpn" value="${escapeHtml(p.name ?? '')}" /></td>
        <td><input type="text" data-field="host" placeholder="10.0.0.5 или proxy.example.com" value="${escapeHtml(p.host ?? '')}" /></td>
        <td><input type="number" data-field="port" min="1" max="65535" step="1" placeholder="1080" value="${escapeHtml(p.port ?? '')}" /></td>
        <td class="center"><input type="checkbox" data-field="enabled" ${p.enabled !== false ? 'checked' : ''} /></td>
        <td class="center"><button class="btn danger small" data-action="delete" title="Удалить">Удалить</button></td>
      `;
      tr.querySelector('[data-action="delete"]').addEventListener('click', () => {
        tr.remove();
        if (!document.querySelector('#proxiesBody tr[data-row]')) {
          renderProxyRows([]);
        }
        syncFilterOptions();
      });
      body.appendChild(tr);
    }
  }

  function collectConfigFromForm() {
    const intervalHours = Number(el('intervalHours').value);
    const testMb = Number(el('testMb').value);
    const timeoutSeconds = Number(el('timeoutSeconds').value);
    const historyLimit = Number(el('historyLimit').value);
    const testUrl = el('testUrl').value.trim();
    const proxies = getProxiesFromForm()
      .filter((p) => p.host && p.port)
      .map((p) => ({
        name: p.name || `${p.host}:${p.port}`,
        host: p.host,
        port: Number(p.port),
        enabled: !!p.enabled,
      }));

    return {
      interval_hours: intervalHours,
      test_url: testUrl,
      test_bytes: Math.round(testMb * 1_000_000),
      timeout_seconds: timeoutSeconds,
      history_limit: Math.round(historyLimit),
      proxies,
    };
  }

  function applyConfigToForm(cfg) {
    el('intervalHours').value = cfg.interval_hours ?? 6;
    el('testMb').value = Math.max(1, Math.round((cfg.test_bytes || 10000000) / 1_000_000));
    el('timeoutSeconds').value = cfg.timeout_seconds ?? 30;
    el('historyLimit').value = cfg.history_limit ?? 2000;
    el('testUrl').value = cfg.test_url || 'https://speed.cloudflare.com/__down';
    renderProxyRows(cfg.proxies || []);
    syncFilterOptions();
  }

  function syncFilterOptions() {
    const select = el('historyFilter');
    const current = select.value;
    const namesFromForm = getProxiesFromForm()
      .map((p) => p.name || (p.host && p.port ? `${p.host}:${p.port}` : ''))
      .filter(Boolean);
    const namesFromResults = (state.results || []).map((r) => r.proxy_name).filter(Boolean);
    const namesFromSummary = state.summary && state.summary.proxies ? Object.keys(state.summary.proxies) : [];
    const uniq = Array.from(new Set([...namesFromForm, ...namesFromSummary, ...namesFromResults]))
      .sort((a, b) => a.localeCompare(b, 'ru'));
    select.innerHTML = '<option value="">Все</option>' + uniq.map((n) => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join('');
    if (uniq.includes(current)) select.value = current;
    else select.value = '';
  }

  function renderStatus() {
    const st = state.status || {};
    const running = !!st.running;
    const pill = el('runState');
    pill.textContent = running ? 'Тест выполняется...' : 'Ожидание';
    pill.className = `pill ${running ? 'warn' : 'muted'}`;
    el('runNowBtn').disabled = running;

    el('nextRun').textContent = fmtTime(st.next_run_at);
    el('lastRun').textContent = fmtTime(st.last_run_finished_at || st.last_run_started_at);

    if (st.last_error) {
      setStatus('globalStatus', `Ошибка последнего запуска: ${st.last_error}`, 'err');
    } else {
      setStatus('globalStatus', '', '');
    }
  }

  function renderSummary() {
    const container = el('summaryCards');
    const summary = state.summary;
    const proxies = summary && summary.proxies ? summary.proxies : {};
    const entries = Object.values(proxies);
    if (!entries.length) {
      container.innerHTML = '<div class="muted-note">Прокси пока не настроены. Добавьте их выше и сохраните настройки.</div>';
      return;
    }
    entries.sort((a, b) => String(a.name).localeCompare(String(b.name), 'ru'));
    container.innerHTML = entries.map((p) => {
      const statusBadge = p.success === true
        ? '<span class="badge good">OK</span>'
        : (p.success === false ? '<span class="badge bad">Ошибка</span>' : '<span class="badge muted">Нет данных</span>');
      const speed = fmtMbps(p.download_mbps);
      return `
        <div class="proxy-card">
          <div class="proxy-card-top">
            <div>
              <div class="proxy-name">${escapeHtml(p.name)}</div>
              <div class="proxy-addr">${escapeHtml(p.host)}:${escapeHtml(p.port)}</div>
            </div>
            ${statusBadge}
          </div>
          <div class="metric">
            <div class="metric-value num">${speed}</div>
            <div class="metric-unit">Mbps</div>
          </div>
          <div class="metric-sub">
            <span><span class="k">Задержка:</span><span class="num">${escapeHtml(fmtLatency(p.latency_ms))}</span></span>
            <span><span class="k">Включён:</span>${p.enabled === false ? 'нет' : 'да'}</span>
            <span style="grid-column: span 2;"><span class="k">Последний тест:</span>${escapeHtml(fmtTime(p.last_test))}</span>
          </div>
          ${p.error ? `<div class="proxy-error">${escapeHtml(p.error)}</div>` : ''}
        </div>
      `;
    }).join('');
  }

  function renderHistory() {
    const tbody = el('historyBody');
    const rows = state.results || [];
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="empty">Нет данных</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map((r) => {
      const ok = !!r.success;
      const status = ok ? '<span class="ok-text">OK</span>' : '<span class="err-text">Ошибка</span>';
      const speed = ok ? `<span class="speed num">${fmtMbps(r.download_mbps)}</span> <span class="muted-note">Mbps</span>` : '—';
      return `
        <tr>
          <td class="mono">${escapeHtml(fmtTimeUtc(r.ts))}</td>
          <td>${escapeHtml(r.proxy_name)}</td>
          <td class="mono">${escapeHtml(r.proxy_host)}:${escapeHtml(r.proxy_port)}</td>
          <td>${status}</td>
          <td>${speed}</td>
          <td class="num">${escapeHtml(fmtLatency(r.latency_ms))}</td>
          <td class="num">${escapeHtml(fmtBytes(r.bytes_downloaded))}</td>
          <td class="err-text">${escapeHtml(r.error || '')}</td>
        </tr>
      `;
    }).join('');
  }

  function renderHaInfo() {
    const origin = window.location.origin;
    el('haSummaryUrl').textContent = `${origin}/api/ha/summary`;
    el('haProxyUrl').textContent = `${origin}/api/ha/proxy/<NAME>`;

    const exampleName = (state.config && state.config.proxies && state.config.proxies[0] && state.config.proxies[0].name) || 'my-vpn';
    const encoded = encodeURIComponent(exampleName);
    const example = `# configuration.yaml
rest:
  - resource: ${origin}/api/ha/summary
    scan_interval: 300
    sensor:
      - name: "VPN ${exampleName} speed"
        value_template: "{{ value_json.proxies['${exampleName}'].download_mbps }}"
        unit_of_measurement: "Mbps"
        json_attributes_path: "$.proxies['${exampleName}']"
        json_attributes:
          - name
          - host
          - port
          - success
          - latency_ms
          - last_test
          - error

# Либо отдельный эндпоинт для одного прокси:
# ${origin}/api/ha/proxy/${encoded}`;
    el('haExample').textContent = example;
  }

  async function loadConfig() {
    const cfg = await api('/api/config');
    state.config = cfg;
    applyConfigToForm(cfg);
    renderHaInfo();
  }

  async function loadStatus() {
    state.status = await api('/api/status');
    renderStatus();
  }

  async function loadSummary() {
    state.summary = await api('/api/ha/summary');
    // Prefer summary's next_run/running for freshness
    state.status = { ...(state.status || {}), running: state.summary.running, next_run_at: state.summary.next_run_at };
    renderStatus();
    renderSummary();
  }

  async function loadHistory() {
    const proxy = el('historyFilter').value;
    const q = new URLSearchParams({ limit: '200' });
    if (proxy) q.set('proxy_name', proxy);
    state.results = await api(`/api/results?${q.toString()}`);
    renderHistory();
    syncFilterOptions();
  }

  async function refreshAll() {
    await Promise.all([loadConfig(), loadStatus(), loadSummary(), loadHistory()]);
  }

  async function saveConfig() {
    const cfg = collectConfigFromForm();
    // basic client-side validation
    if (!Number.isFinite(cfg.interval_hours) || cfg.interval_hours <= 0) {
      setStatus('configStatus', 'Периодичность должна быть больше 0.', 'err');
      return;
    }
    if (!Number.isFinite(cfg.test_bytes) || cfg.test_bytes < 100000) {
      setStatus('configStatus', 'Размер теста слишком маленький.', 'err');
      return;
    }
    if (!cfg.test_url) {
      setStatus('configStatus', 'Укажите URL теста.', 'err');
      return;
    }
    if (!Number.isFinite(cfg.history_limit) || cfg.history_limit < 100 || cfg.history_limit > 20000) {
      setStatus('configStatus', 'Лимит истории должен быть от 100 до 20000.', 'err');
      return;
    }
    for (const p of cfg.proxies) {
      if (!p.host || !Number.isInteger(p.port) || p.port < 1 || p.port > 65535) {
        setStatus('configStatus', `Некорректный прокси: ${p.name || p.host}`, 'err');
        return;
      }
    }

    const btn = el('saveConfigBtn');
    btn.disabled = true;
    setStatus('configStatus', 'Сохранение...', '');
    try {
      const saved = await api('/api/config', { method: 'PUT', body: JSON.stringify(cfg) });
      state.config = saved;
      applyConfigToForm(saved);
      renderHaInfo();
      setStatus('configStatus', 'Настройки сохранены. Расписание обновлено.', 'ok');
      await Promise.all([loadStatus(), loadSummary(), loadHistory()]);
    } catch (e) {
      setStatus('configStatus', `Ошибка: ${e.message}`, 'err');
    } finally {
      btn.disabled = false;
    }
  }

  async function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function runNow() {
    const btn = el('runNowBtn');
    btn.disabled = true;
    setStatus('globalStatus', 'Запуск теста...', '');
    try {
      await api('/api/test', { method: 'POST' });
      setStatus('globalStatus', 'Тест запущен. Ожидаю завершения...', 'ok');

      // Poll while the backend is running the test.
      for (let i = 0; i < 600; i++) { // up to ~10 minutes
        await sleep(2000);
        await Promise.all([loadStatus(), loadSummary(), loadHistory()]);
        if (!state.status || !state.status.running) break;
      }

      if (state.status && state.status.last_error) {
        setStatus('globalStatus', `Тест завершён с ошибкой: ${state.status.last_error}`, 'err');
      } else {
        setStatus('globalStatus', 'Тест завершён. Данные обновлены.', 'ok');
      }
    } catch (e) {
      setStatus('globalStatus', `Не удалось запустить тест: ${e.message}`, 'err');
    } finally {
      btn.disabled = false;
      await loadStatus().catch(() => {});
    }
  }

  async function deleteProxyHistory() {
    const proxy = el('historyFilter').value;
    if (!proxy) {
      setStatus('globalStatus', 'Выберите прокси в фильтре истории, чтобы удалить его историю.', 'err');
      return;
    }
    if (!confirm(`Удалить всю историю для прокси "${proxy}"? Это также уберёт его карточку, если он не настроен в списке прокси.`)) {
      return;
    }
    try {
      const q = new URLSearchParams({ proxy_name: proxy });
      const res = await api(`/api/results?${q.toString()}`, { method: 'DELETE' });
      setStatus('globalStatus', `История прокси "${proxy}" удалена (записей: ${res.deleted ?? 0}).`, 'ok');
      el('historyFilter').value = '';
      await Promise.all([loadSummary(), loadHistory()]);
    } catch (e) {
      setStatus('globalStatus', `Не удалось удалить историю прокси: ${e.message}`, 'err');
    }
  }

  async function clearHistory() {
    if (!confirm('Очистить всю историю измерений? Настройки прокси останутся.')) {
      return;
    }
    try {
      const res = await api('/api/results', { method: 'DELETE' });
      setStatus('globalStatus', `История очищена (записей: ${res.deleted ?? 0}).`, 'ok');
      el('historyFilter').value = '';
      await Promise.all([loadSummary(), loadHistory()]);
    } catch (e) {
      setStatus('globalStatus', `Не удалось очистить историю: ${e.message}`, 'err');
    }
  }

  function bindEvents() {
    el('addProxyBtn').addEventListener('click', () => {
      const body = el('proxiesBody');
      // if only an empty placeholder row exists, keep it but focus; else append
      const hasReal = Array.from(body.querySelectorAll('tr[data-row]')).some((tr) =>
        tr.querySelector('[data-field="host"]').value.trim() || tr.querySelector('[data-field="name"]').value.trim()
      );
      if (!hasReal && body.querySelectorAll('tr[data-row]').length === 1) {
        body.querySelector('[data-field="name"]').focus();
        return;
      }
      const current = getProxiesFromForm();
      current.push({ name: '', host: '', port: 1080, enabled: true });
      renderProxyRows(current);
      const rows = body.querySelectorAll('tr[data-row]');
      rows[rows.length - 1].querySelector('[data-field="name"]').focus();
      syncFilterOptions();
    });

    el('saveConfigBtn').addEventListener('click', saveConfig);
    el('runNowBtn').addEventListener('click', runNow);
    el('refreshHistoryBtn').addEventListener('click', () => loadHistory().catch((e) => setStatus('globalStatus', e.message, 'err')));
    el('deleteProxyHistoryBtn').addEventListener('click', () => deleteProxyHistory());
    el('clearHistoryBtn').addEventListener('click', () => clearHistory());
    el('historyFilter').addEventListener('change', () => loadHistory().catch((e) => setStatus('globalStatus', e.message, 'err')));

    // keep filter in sync when editing names
    el('proxiesBody').addEventListener('input', (e) => {
      if (e.target && e.target.getAttribute('data-field') === 'name') {
        syncFilterOptions();
      }
    });
  }

  async function boot() {
    bindEvents();
    try {
      await refreshAll();
    } catch (e) {
      setStatus('globalStatus', `Ошибка загрузки: ${e.message}`, 'err');
      // still render something sensible
      renderProxyRows([]);
      renderStatus();
      renderSummary();
      renderHistory();
      renderHaInfo();
    }

    // Periodic refresh for status/summary/history
    setInterval(() => {
      loadStatus().catch(() => {});
      loadSummary().catch(() => {});
    }, 10000);
    setInterval(() => {
      // refresh history less often
      loadHistory().catch(() => {});
    }, 30000);
  }

  document.addEventListener('DOMContentLoaded', boot);
})();
