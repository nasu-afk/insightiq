let pollTimer = null;
let paused = false;

function formatRelativeTime(iso) {
  const diffMs = Date.now() - new Date(iso).getTime();
  const diffSec = Math.max(0, Math.round(diffMs / 1000));
  if (diffSec < 5) return 'just now';
  if (diffSec < 60) return `${diffSec}s ago`;
  const diffMin = Math.round(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.round(diffMin / 60);
  return `${diffHr}h ago`;
}

function formatProperties(props) {
  if (!props || Object.keys(props).length === 0) return '<span class="empty-state" style="padding:0;">—</span>';
  const text = JSON.stringify(props);
  const truncated = text.length > 60 ? text.slice(0, 57) + '…' : text;
  return `<span class="mono" title="${escapeAttr(text)}" style="font-size: 12px;">${escapeHtml(truncated)}</span>`;
}

async function pollOnce() {
  try {
    const data = await fetchJson('/api/v1/events/recent?limit=25');
    const tbody = document.getElementById('live-tbody');
    const emptyEl = document.getElementById('live-empty');

    if (!data.events.length) {
      tbody.innerHTML = '';
      emptyEl.innerHTML = '<div class="empty-state">No events received yet. Send one to your API key to see it appear here, or load sample data from Overview.</div>';
      return;
    }

    emptyEl.innerHTML = '';
    tbody.innerHTML = data.events.map(e => `
      <tr>
        <td class="mono">${escapeHtml(e.event_name)}</td>
        <td class="mono">${escapeHtml(e.end_user_id)}</td>
        <td>${formatProperties(e.properties)}</td>
        <td class="empty-state" style="padding: 12px 8px; text-align: left;">${formatRelativeTime(e.received_at)}</td>
      </tr>
    `).join('');
  } catch (err) {
    document.getElementById('live-empty').innerHTML =
      `<div class="empty-state">Couldn't load live events: ${escapeHtml(err.message)}</div>`;
  }
}

function togglePause() {
  paused = !paused;
  const btn = document.getElementById('pause-btn');
  const indicator = document.getElementById('live-indicator');
  btn.textContent = paused ? 'Resume' : 'Pause';
  indicator.style.opacity = paused ? '0.4' : '1';
}

function startPolling() {
  pollOnce();
  pollTimer = setInterval(() => {
    if (!paused) pollOnce();
  }, 5000);
}

(async function init() {
  const me = await requireSession();
  if (!me) return;
  startPolling();
})();
