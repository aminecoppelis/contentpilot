(() => {
  const prospectMenus = document.querySelectorAll('[data-prospect-menu]');
  if (prospectMenus.length && 'showPopover' in HTMLElement.prototype) {
    prospectMenus.forEach(menu => menu.addEventListener('toggle', event => {
      if (event.newState !== 'open' || !menu.previousElementSibling) return;
      const trigger = menu.previousElementSibling;
      const anchor = trigger.getBoundingClientRect();
      const { width, height } = menu.getBoundingClientRect();
      const { clientWidth, clientHeight } = document.documentElement;
      const margin = 8;
      const gap = 4;
      const rtl = getComputedStyle(trigger).direction === 'rtl';
      const left = rtl ? anchor.left : anchor.right - width;
      const below = anchor.bottom + gap;
      const above = anchor.top - height - gap;
      const top = below + height > clientHeight - margin && above >= margin ? above : below;
      menu.style.left = `${Math.max(margin, Math.min(left, clientWidth - width - margin))}px`;
      menu.style.top = `${Math.max(margin, Math.min(top, clientHeight - height - margin))}px`;
    }));
    const closeMenus = event => {
      for (const menu of prospectMenus) {
        if (menu.matches(':popover-open') && !(event.target instanceof Node && menu.contains(event.target))) {
          menu.hidePopover();
        }
      }
    };
    window.addEventListener('scroll', closeMenus, true);
    window.addEventListener('resize', closeMenus);
  }
  document.addEventListener('click', async event => {
    const button = event.target.closest('[data-message-suggestion]');
    if (!button || button.disabled) return;
    const field = button.closest('[data-message-editor]')?.querySelector('textarea');
    const csrf = button.form?.elements.namedItem('csrf')?.value;
    if (!field || field.readOnly || !csrf) return;
    const current = field.value;
    const profileSlug = button.dataset.profileSlug;
    const body = new URLSearchParams({
      csrf, current,
      profile_slug: profileSlug,
      mode: button.dataset.suggestionMode,
      tone: button.form.elements.namedItem('tone')?.value || '',
    });
    const url = new URL(button.dataset.messageSuggestion, window.location.href);
    url.searchParams.set('lang', document.documentElement.lang);
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(url, { method: 'POST', body, headers: { Accept: 'application/json' } });
      const result = await response.json();
      if (!response.ok || typeof result.text !== 'string' || result.text.length > field.maxLength) {
        window.pgToast?.(result.error || button.dataset.suggestionError, 'error');
        return;
      }
      if (field.value !== current || button.dataset.profileSlug !== profileSlug) {
        window.pgToast?.(button.dataset.suggestionEdited, 'info');
        return;
      }
      field.value = result.text;
      field.dispatchEvent(new Event('input', { bubbles: true }));
      window.pgToast?.(button.dataset.suggestionReady, 'success');
    } catch {
      window.pgToast?.(button.dataset.suggestionError, 'error');
    } finally {
      button.disabled = false;
      button.removeAttribute('aria-busy');
    }
  });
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
    brief.addEventListener('invalid', event => {
      const options = event.target.closest('details');
      if (options) options.open = true;
    }, true);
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
    const source = form.querySelector('[data-syncfusion-source]');
    const stepColumn = [...source.querySelector('[data-grid-header]').children].findIndex(cell => cell.hasAttribute('data-step-column'));
    const rows = [...source.querySelectorAll('[data-prospect-row]')].map((row, index) => ({
      key: String(index),
      checkbox: row.querySelector('input[name="slugs"]'),
      message: row.querySelector('textarea'),
      step: row.querySelector('[data-step]'),
    }));
    const selection = form.querySelector('[data-prospect-selected]');
    const bulk = form.querySelector('[data-prospect-bulk]');
    const limitNotice = bulk.querySelector('[data-prospect-limit]');
    const review = bulk.querySelector('[data-message-review]');
    const reviewButton = bulk.querySelector('[data-review-messages]');
    const draftList = review?.querySelector('[data-draft-list]');
    const counts = review?.querySelector('[data-message-counts]');
    const dialog = bulk.querySelector('[data-draft-dialog]');
    const draftText = dialog?.querySelector('[data-draft-text]');
    const applyDraft = dialog?.querySelector('[data-apply-draft]');
    let editingRow;
    let previousMissing = [];
    let grid;
    let submitPath = '';
    document.addEventListener('pg:grid-ready', event => {
      if (event.detail.source === source) grid = event.detail.grid;
    });

    function validDraft(field) {
      const length = field.value.trim().length;
      return length > 0 && length <= field.maxLength;
    }

    function updateReview(selected, exceeded) {
      const editable = selected.filter(row => row.message && !row.message.readOnly);
      const missing = editable.filter(row => !validDraft(row.message));
      const ready = editable.length - missing.length;
      const blocked = selected.length - editable.length;
      const summary = [[review.dataset.readyLabel, ready], [review.dataset.missingLabel, missing.length]];
      if (blocked) summary.push([review.dataset.blockedLabel, blocked]);
      counts.textContent = summary.map(([label, count]) => label.replace('{count}', count)).join(' · ');
      reviewButton.disabled = exceeded || !ready || missing.length > 0;
      draftList.parentElement.hidden = !missing.length;
      if (missing.length === previousMissing.length && missing.every((row, i) => row === previousMissing[i])) return;
      previousMissing = missing;
      draftList.replaceChildren(...missing.map(row => {
        const item = document.createElement('li');
        const link = document.createElement('button');
        link.type = 'button';
        link.className = 'prospectingDraftLink';
        link.textContent = row.checkbox.getAttribute('aria-label');
        link.addEventListener('click', () => {
          editingRow = row;
          dialog.querySelector('[data-draft-title]').textContent = link.textContent;
          dialog.querySelector('[data-message-suggestion]').dataset.profileSlug = row.checkbox.value;
          draftText.value = row.message.value;
          applyDraft.disabled = !validDraft(draftText);
          dialog.showModal();
        });
        item.append(link);
        return item;
      }));
    }

    function updateSelection() {
      const selected = rows.filter(row => row.checkbox.checked);
      const count = selected.length;
      selection.textContent = selection.dataset.label.replace('{count}', count);
      bulk.hidden = count === 0;
      const exceeded = limitNotice && count > Number(limitNotice.dataset.prospectLimit);
      if (limitNotice) {
        limitNotice.hidden = !exceeded;
        bulk.querySelectorAll('[data-limit-selection]').forEach(button => { button.disabled = exceeded; });
      }
      if (review) updateReview(selected, exceeded);
    }

    rows.forEach(row => row.message?.addEventListener('input', () => {
      if (row.step.dataset.draftLabel) {
        const complete = validDraft(row.message);
        const label = complete ? row.step.dataset.readyLabel : row.step.dataset.draftLabel;
        if (row.step.textContent !== label) {
          row.step.dataset.step = complete ? row.step.dataset.readyStep : 'draft';
          row.step.textContent = label;
          const record = grid?.dataSource.find(record => record.__key === row.key);
          if (record) record[`c${stepColumn}`] = label;
        }
      }
      if (row.checkbox.checked && review) updateSelection();
    }));
    if (dialog) {
      draftText.addEventListener('input', () => { applyDraft.disabled = !validDraft(draftText); });
      dialog.querySelector('[data-close-draft]').addEventListener('click', () => dialog.close());
      applyDraft.addEventListener('click', () => {
        if (!validDraft(draftText)) return;
        dialog.close();
        editingRow.message.value = draftText.value;
        editingRow.message.dispatchEvent(new Event('input', { bubbles: true }));
        const nextMissing = draftList.querySelector('button');
        if (nextMissing) nextMissing.focus();
        else if (!reviewButton.disabled) reviewButton.focus();
      });
    }

    function pickedRows(scope) {
      if (!grid) return rows;
      if (scope === 'page') return grid.getCurrentViewRecords().map(record => rows[Number(record.__key)]);
      const records = grid.filterSettings.columns.length || grid.searchSettings.key
        ? grid.getFilteredRecords() : grid.dataSource;
      return records.map(record => rows[Number(record.__key)]);
    }

    form.addEventListener('keydown', event => {
      if (event.key === 'Enter' && event.target.matches('.e-toolbar input, .e-filterbar input')) {
        event.preventDefault();
      }
    });
    form.addEventListener('submit', event => {
      submitPath = new URL(event.submitter?.getAttribute('formaction') || form.action, window.location.href).pathname;
    });
    // Syncfusion removes off-page cells from the DOM. Keep their inputs in the bulk POST.
    form.addEventListener('formdata', event => {
      const data = event.formData;
      const selected = rows.filter(row => row.checkbox.checked);
      const single = data.get('single');
      data.delete('slugs');
      rows.forEach(row => { if (row.message) data.delete(row.message.name); });
      selected.forEach(row => data.append('slugs', row.checkbox.value));
      if (/\/(send|save-message)$/.test(submitPath || new URL(form.action).pathname)) {
        const recipients = single ? rows.filter(row => row.checkbox.value === single) : selected;
        recipients.forEach(row => { if (row.message) data.append(row.message.name, row.message.value); });
      }
    });
    form.addEventListener('change', event => {
      if (event.target.name === 'slugs') updateSelection();
    });
    form.addEventListener('click', event => {
      const pick = event.target.dataset.prospectPick;
      if (!pick) return;
      if (pick !== 'page') rows.forEach(row => { row.checkbox.checked = false; });
      if (pick !== 'clear') pickedRows(pick).forEach(row => { row.checkbox.checked = true; });
      edited = true;
      updateSelection();
    });
    form.querySelector('[data-prospect-selection]').hidden = false;
    updateSelection();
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
    detail.querySelectorAll('[data-prospecting-search]').forEach(search => {
      search.addEventListener('submit', () => {
        search.querySelector('button[type="submit"]').disabled = true;
        search.querySelector('[data-prospecting-progress]').hidden = false;
      });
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
