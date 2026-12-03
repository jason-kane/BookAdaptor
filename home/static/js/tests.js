(() => {
  const active = state => ['starting', 'running'].includes(state);
  const time = value => value ? new Date(value).toLocaleString() : '';
  for (const card of document.querySelectorAll('[data-suite]')) {
    const runButton = card.querySelector('[data-run]');
    const profile = card.querySelector('[data-profile]');
    const error = card.querySelector('[data-error]');
    let polling = false;
    let submitting = false;
    let profileInitialized = false;
    let submissionError = '';
    async function refresh() {
      if (polling) return;
      polling = true;
      try {
        const response = await fetch(card.dataset.statusUrl, { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Could not check test status.');
        const current = data.current;
        if (profile && !profileInitialized) {
          if (current) profile.value = current.profile;
          profileInitialized = true;
        }
        const busy = active(current?.state);
        card.dataset.state = current?.state || 'never';
        card.querySelector('[data-state]').textContent = current?.state || 'Not run yet';
        runButton.disabled = submitting || busy;
        runButton.loading = submitting || busy;
        if (profile) profile.disabled = submitting || busy;
        card.querySelector('[data-current]').textContent = current
          ? `${current.state === 'starting' ? 'Starting' : current.state === 'running' ? 'Running' : 'Last run: ' + current.state} · ${current.profile} · ${time(current.started_at)}`
          : 'No runs yet.';
        const latest = data.latest;
        const latestLink = card.querySelector('[data-latest]');
        if (latest) latestLink.href = latest.result_url;
        card.querySelector('[data-completed]').textContent = latest
          ? `Latest completed: ${latest.state} · ${time(latest.finished_at)}` : 'No completed results yet.';
        error.textContent = submissionError || current?.status_error || current?.error || '';
        error.hidden = !error.textContent;
        const output = card.querySelector('[data-log]');
        const atBottom = output.scrollHeight - output.scrollTop - output.clientHeight < 40;
        output.textContent = data.log || 'No output yet.';
        if (atBottom) output.scrollTop = output.scrollHeight;
      } catch (failure) {
        error.textContent = failure.message || 'Could not check test status.';
        error.hidden = false;
      } finally { polling = false; }
    }
    runButton.addEventListener('click', async () => {
      if (submitting) return;
      submitting = true;
      submissionError = '';
      runButton.disabled = true;
      runButton.loading = true;
      error.hidden = true;
      try {
        const response = await fetch(card.dataset.runUrl, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ profile: profile?.value || 'full' }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Could not start tests.');
        card.querySelector('[data-log-details]').open = true;
      } catch (failure) {
        submissionError = failure.message || 'Could not start tests.';
        error.textContent = submissionError;
        error.hidden = false;
      } finally {
        submitting = false;
        await refresh();
      }
    });
    refresh();
    window.setInterval(() => { if (!document.hidden) refresh(); }, 3000);
  }
})();
