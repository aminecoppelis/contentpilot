document.querySelectorAll('.scheduleEdit').forEach(panel => {
  const form = panel.querySelector('form'), time = panel.querySelector('time');
  const select = form.elements.account, date = form.elements.when;
  const save = form.querySelector('button'), status = form.querySelector('[role=alert]');
  const job = panel.dataset, instant = new Date(time.dateTime);
  time.textContent = instant.toLocaleString(document.documentElement.lang || undefined);
  date.value = new Date(instant.getTime() - instant.getTimezoneOffset()*60000).toISOString().slice(0,19);
  const originalDate = date.value;
  let loading = false;
  const youtube = document.getElementById('youtubeFields').cloneNode(true);
  youtube.removeAttribute('id');
  youtube.querySelectorAll('[id]').forEach(el => {
    el.name = el.id;
    el.id += '-' + job.job;
  });
  youtube.querySelectorAll('label').forEach(el => el.htmlFor += '-' + job.job);
  form.insertBefore(youtube, status);
  select.onchange = () => {
    youtube.hidden = select.selectedOptions[0]?.dataset.platform !== 'youtube' || job.platform === 'youtube';
  };
  panel.addEventListener('toggle', async () => {
    if (!panel.open || loading || select.options.length) return;
    loading = true;
    status.textContent = window.t('pm.pub.accounts.loading');
    try {
      const response = await fetch('/app/networks/publishable',{cache:'no-store'});
      const body = await response.json();
      if (!response.ok || !body.success) throw Error(body.message || window.t('js.pub.failed'));
      select.add(new Option(window.t('pm.pub.accounts.err'), ''));
      for (const account of body.data.accounts) {
        if (!['linkedin','instagram','facebook','youtube'].includes(account.platform)) continue;
        const option = new Option(account.platform + ' · ' + account.label, account.id);
        option.dataset.platform = account.platform;
        select.add(option);
      }
      select.value = job.account;
      if (!select.value) select.selectedIndex = 0;
      select.onchange();
      save.disabled = select.options.length === 1;
      status.textContent = save.disabled ? window.t('pm.pub.accounts.err') : '';
    } catch (error) { status.textContent = error.message; }
    finally { loading = false; }
  });
  form.onsubmit = async event => {
    event.preventDefault();
    if (save.disabled) return;
    const when = date.value === originalDate ? instant : new Date(date.value);
    if (!(when > new Date())) { status.textContent = window.t('js.strat.future_datetime'); return; }
    const payload = {account_id: select.value, scheduled_at: when.toISOString(), revision: job.revision};
    if (!youtube.hidden) {
      const fields = form.elements;
      if (!fields.youtubeKids.value || !fields.youtubeTitle.value.trim()) {
        status.textContent = window.t('yt.required'); return;
      }
      payload.youtube = {title: fields.youtubeTitle.value, description: fields.youtubeDescription.value,
        tags: fields.youtubeTags.value.split(/[,;\n]+/).filter(Boolean), privacy: fields.youtubePrivacy.value,
        made_for_kids: fields.youtubeKids.value === 'yes'};
    }
    save.disabled = true;
    status.textContent = window.t('js.saving');
    try {
      const response = await fetch('/app/post-publications/'+job.job+'/schedule', {
        method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)
      });
      const body = await response.json();
      if (!response.ok || !body.success) throw Error(body.message || window.t('js.cons.save_failed'));
      status.textContent = window.t('js.saved');
      location.reload();
    } catch (error) { status.textContent = error.message; save.disabled = false; }
  };
});
