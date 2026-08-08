function renderRetention(data) {
  document.getElementById('cohort-size').textContent = data.cohort_size.toLocaleString();
  const container = document.getElementById('retention-content');

  const lookbackNote = document.getElementById('lookback-note');
  if (lookbackNote && data.lookback_days) {
    lookbackNote.textContent = `Considers users first seen in the last ${data.lookback_days} days.`;
  }

  if (!data.cohort_size) {
    container.innerHTML = '<div class="empty-state">No users yet. Load sample data from the Overview page to see this in action.</div>';
    return;
  }

  container.innerHTML = data.retention.map(r => {
    if (r.pct === null) {
      return `
        <div class="funnel-row">
          <div class="funnel-label">Day ${r.day}</div>
          <div class="funnel-bar-track" style="display: flex; align-items: center; padding-left: 10px;">
            <span class="empty-state" style="padding: 0; text-align: left;">Not enough time has passed yet for any users to reach day ${r.day}</span>
          </div>
        </div>`;
    }
    const pct = Math.max(r.pct, r.pct > 0 ? 4 : 0);
    return `
      <div class="funnel-row">
        <div class="funnel-label">Day ${r.day} <span class="empty-state" style="padding:0; display:block; font-size:11px;">${r.eligible_users} eligible</span></div>
        <div class="funnel-bar-track">
          <div class="funnel-bar-fill" style="width: ${pct}%">${r.pct}%</div>
        </div>
      </div>`;
  }).join('');
}

(async function init() {
  const me = await requireSession();
  if (!me) return;
  try {
    const data = await fetchJson('/api/v1/analytics/retention');
    renderRetention(data);
  } catch (err) {
    document.getElementById('retention-content').innerHTML =
      `<div class="empty-state">Couldn't load retention: ${escapeHtml(err.message)}</div>`;
  }
})();
