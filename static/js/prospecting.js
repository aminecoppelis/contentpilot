(() => {
  document.addEventListener('submit', event => {
    const text = event.submitter?.dataset.outreachConfirm;
    if (text && !window.confirm(text)) event.preventDefault();
  });
  document.querySelectorAll('[data-prospecting-avatar]').forEach(image => {
    const fallback = new URL(image.dataset.photoFallback, window.location.href).href;
    function recoverPhoto() {
      if (image.src === fallback) image.hidden = true;
      else image.src = fallback;
    }
    image.addEventListener('error', recoverPhoto);
    if (image.complete && !image.naturalWidth) recoverPhoto();
  });
  const detail = document.querySelector('[data-prospecting-detail]');
  const dashboard = document.querySelector('[data-prospecting-dashboard]');
  const editor = document.querySelector('[data-prospect-editor]');
  if (editor) {
    editor.querySelectorAll('[data-prospect-message]').forEach(field => {
      const count = editor.querySelector(`[for="${field.id}"][data-prospect-count]`);
      field.addEventListener('input', () => { count.textContent = `${field.value.length} / ${field.maxLength}`; });
    });
    const copy = editor.querySelector('[data-prospect-copy]');
    if (copy && navigator.clipboard) {
      copy.hidden = false;
      copy.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(editor.querySelector('#prospect-message').value);
          window.pgToast?.(copy.dataset.copied, 'success');
        } catch {
          window.pgToast?.(copy.dataset.failed, 'error');
        }
      });
    }
  }
  const active = status => status === 'queued' || status === 'running';
  const trackingKey = 'pg.prospecting.activeSearches';
  const tracked = new Set();
  try {
    const saved = JSON.parse(sessionStorage.getItem(trackingKey) || '[]');
    if (Array.isArray(saved)) saved.filter(id => typeof id === 'string').forEach(id => tracked.add(id));
  } catch {
    // The progress view also works in browsers that block session storage.
  }
  document.querySelectorAll('[data-prospecting-id]').forEach(row => {
    if (active(row.dataset.searchStatus)) tracked.add(row.dataset.prospectingId);
  });
  function rememberSearches() {
    try { sessionStorage.setItem(trackingKey, JSON.stringify([...tracked])); } catch {}
  }
  if (tracked.size) rememberSearches();
  let latest = new Map();
  let edited = false;

  const brief = document.querySelector('[data-prospecting-brief]');
  if (brief) {
    const draft = brief.querySelector('[data-draft-button]');
    const progress = brief.querySelector('[data-draft-progress]');
    let confirming = false;
    let confirmed = false;
    brief.addEventListener('submit', async event => {
      if (!progress.hidden || confirming) {
        event.preventDefault();
        return;
      }
      const button = event.submitter;
      if (button === draft) progress.hidden = false;
      if (!button?.dataset.launchConfirm || confirmed) return;
      event.preventDefault();
      const values = new FormData(brief);
      const summary = [values.get('name'), values.get('target'), values.get('keywords')]
        .map(value => value.trim()).filter(Boolean).join('\n');
      const message = `${button.dataset.launchConfirm.replace('{count}', values.get('search_max_profiles'))}\n\n${summary}`;
      confirming = true;
      try {
        confirmed = await (window.pgConfirm ? window.pgConfirm(message, { confirmText: button.textContent.trim() }) : window.confirm(message));
      } finally {
        confirming = false;
      }
      if (confirmed) {
        brief.requestSubmit(button);
        confirmed = false;
      }
    });
    brief.addEventListener('input', event => {
      brief.querySelectorAll('[data-ai-field]').forEach(label => {
        if (label.dataset.aiField === event.target.name) label.hidden = true;
      });
    });
    window.addEventListener('pageshow', () => { progress.hidden = true; });
  }

  document.querySelectorAll('[data-prospect-table]').forEach(form => {
    const body = form.querySelector('tbody');
    const rows = [...body.querySelectorAll('[data-prospect-row]')];
    const filters = form.querySelector('[data-prospect-filters]');
    const categoryFilters = [...filters.querySelectorAll('[data-prospect-filter]')];
    const query = filters.querySelector('[data-prospect-query]');
    const score = filters.querySelector('[data-prospect-score]');
    const sort = filters.querySelector('[data-prospect-sort]');
    const selection = form.querySelector('[data-prospect-selected]');
    const bulk = form.querySelector('[data-prospect-bulk]');
    const previous = form.querySelector('[data-prospect-page="-1"]');
    const next = form.querySelector('[data-prospect-page="1"]');
    const pageLabel = form.querySelector('[data-prospect-page-label]');
    const pageSize = 10;
    const locale = document.documentElement.lang || undefined;
    const normalize = value => value.normalize('NFD').replace(/\p{M}/gu, '').toLocaleLowerCase(locale);
    const checkbox = row => row.querySelector('input[name="slugs"]');
    let page = 0;
    let filtered = rows;

    for (const select of categoryFilters) {
      const options = new Set(rows.map(row => row.dataset[select.dataset.prospectFilter]).filter(Boolean));
      [...options].sort((a, b) => a.localeCompare(b, locale)).forEach(value => select.add(new Option(value, value)));
    }

    function updateSelection() {
      const count = rows.filter(row => checkbox(row).checked).length;
      selection.textContent = selection.dataset.label.replace('{count}', count);
      bulk.hidden = count === 0;
    }

    function render() {
      const term = normalize(query.value.trim());
      filtered = rows.filter(row => normalize(row.dataset.query).includes(term)
        && (!score.value || (row.dataset.score !== '' && Number(row.dataset.score) >= Number(score.value)))
        && categoryFilters.every(select => !select.value || select.value === row.dataset[select.dataset.prospectFilter]));
      filtered.sort((a, b) => {
        if (sort.value === 'date') return b.dataset.date.localeCompare(a.dataset.date);
        if (sort.value === 'name') return a.dataset.name.localeCompare(b.dataset.name, locale);
        return (b.dataset.score === '' ? -1 : Number(b.dataset.score))
          - (a.dataset.score === '' ? -1 : Number(a.dataset.score));
      });
      const total = Math.max(1, Math.ceil(filtered.length / pageSize));
      const visible = new Set(filtered.slice(page * pageSize, (page + 1) * pageSize));
      rows.forEach(row => { row.hidden = !visible.has(row); });
      visible.forEach(row => body.appendChild(row));
      form.querySelector('[data-prospect-empty]').hidden = filtered.length !== 0;
      form.querySelector('[data-prospect-paging]').hidden = total <= 1;
      pageLabel.textContent = pageLabel.dataset.label.replace('{page}', page + 1).replace('{total}', total);
      previous.disabled = page === 0;
      next.disabled = page + 1 >= total;
      updateSelection();
    }

    filters.addEventListener('input', () => { page = 0; render(); });
    filters.addEventListener('keydown', event => { if (event.key === 'Enter') event.preventDefault(); });
    form.addEventListener('change', event => {
      if (event.target.name === 'slugs') updateSelection();
    });
    form.addEventListener('click', event => {
      const pick = event.target.dataset.prospectPick;
      const step = event.target.dataset.prospectPage;
      if (step) { page += Number(step); render(); }
      if (!pick) return;
      const picked = pick === 'filtered' ? filtered : filtered.slice(page * pageSize, (page + 1) * pageSize);
      if (pick !== 'page') rows.forEach(row => { checkbox(row).checked = false; });
      if (pick !== 'clear') picked.forEach(row => { checkbox(row).checked = true; });
      edited = true;
      updateSelection();
    });
    filters.hidden = false;
    form.querySelector('[data-prospect-selection]').hidden = false;
    render();
  });

  function renderStats() {
    document.querySelectorAll('[data-prospecting-id]').forEach(row => {
      const stats = latest.get(row.dataset.prospectingId);
      if (!stats) return;
      const wasActive = active(row.dataset.searchStatus);
      row.dataset.searchStatus = stats.search_status;
      const values = { ...stats, status: stats.status_label, progress: `${stats.search_progress}%` };
      row.querySelectorAll('[data-stat]').forEach(cell => {
        const value = values[cell.dataset.stat];
        if (value !== undefined) cell.textContent = value;
      });
      const meter = row.querySelector('[data-meter]');
      if (meter) meter.value = stats.search_progress;
      if (row !== detail || detail.dataset.section !== 'suggestions') return;
      detail.querySelector('[data-search-result]').textContent = stats.result_label;
      detail.querySelector('[data-stop-search]').hidden = !active(stats.search_status);
      if (wasActive && !active(stats.search_status)) {
        if (!edited) window.location.replace(detail.querySelector('[data-prospecting-refresh]').href);
        else detail.querySelector('[data-prospecting-refresh]').hidden = false;
      }
    });
  }

  if (detail) {
    document.querySelector('main')?.addEventListener('input', () => { edited = true; });
    const search = detail.querySelector('[data-prospecting-search]');
    search?.addEventListener('submit', () => {
      search.querySelector('button[type="submit"]').disabled = true;
      search.querySelector('[data-prospecting-progress]').hidden = false;
    });
  }
  if (!detail && !dashboard && !tracked.size) return;
  document.addEventListener('pg:grid-data-bound', renderStats);
  const query = new URLSearchParams({ lang: document.documentElement.lang });
  if (detail && ![...tracked].some(id => id !== detail.dataset.prospectingId)) {
    query.set('campaign_id', detail.dataset.prospectingId);
  }
  const url = `/app/prospecting/progress?${query}`;
  async function poll() {
    try {
      const response = await fetch(url, { headers: { Accept: 'application/json' }, cache: 'no-store' });
      if ([401, 403, 404].includes(response.status)) return;
      if (!response.ok) throw new Error('Progress unavailable');
      const rows = await response.json();
      latest = new Map(rows.map(row => [row.id, row]));
      for (const id of tracked) {
        const row = latest.get(id);
        if (row && active(row.search_status)) continue;
        tracked.delete(id);
        if (row && detail?.dataset.prospectingId !== id) {
          window.pgToast?.(`${row.name} · ${row.status_label}`, row.search_status === 'failed' ? 'error' : 'info');
        }
      }
      for (const row of rows) {
        if (active(row.search_status) && (detail || dashboard)) tracked.add(row.id);
      }
      rememberSearches();
      renderStats();
      if (!tracked.size) return;
    } catch {
      // Keep polling if a transient network error interrupted an active search.
      if (!tracked.size) return;
    }
    window.setTimeout(poll, detail || dashboard ? 3000 : 10000);
  }
  poll();
})();
