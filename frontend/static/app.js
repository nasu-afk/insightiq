const FUNNEL_STEPS = ['signup_completed', 'onboarding_step_1', 'onboarding_step_2', 'activated', 'purchased'];
const FUNNEL_LABELS = ['Signed up', 'Onboarding 1', 'Onboarding 2', 'Activated', 'Purchased'];

async function seedDemoData() {
  const btn = document.getElementById('seed-btn');
  btn.disabled = true;
  btn.textContent = 'Loading…';
  try {
    await fetch('/api/v1/demo/seed', { method: 'POST' });
    await loadAll();
    const status = await fetchJson('/api/v1/onboarding-status');
    renderOnboarding(status);
  } catch (err) {
    console.error('Seeding failed:', err);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Load sample data';
  }
}

let volumeChart = null;

function renderVolumeChart(series) {
  const canvas = document.getElementById('volume-chart');
  if (typeof Chart === 'undefined') {
    // Chart.js failed to load (e.g. CDN blocked). Don't let this break the rest of the page.
    canvas.parentElement.innerHTML =
      '<div class="empty-state">Chart could not load (Chart.js failed to fetch from the CDN — check your network/firewall).</div>';
    return;
  }

  const labels = series.map(p => p.date.slice(5)); // MM-DD
  const values = series.map(p => p.count);

  if (volumeChart) {
    volumeChart.data.labels = labels;
    volumeChart.data.datasets[0].data = values;
    volumeChart.update();
    return;
  }

  volumeChart = new Chart(canvas, {
    type: 'line',
    data: {
      labels,
      datasets: [{
        data: values,
        borderColor: '#5EEAD4',
        backgroundColor: 'rgba(94, 234, 212, 0.12)',
        fill: true,
        tension: 0.3,
        pointRadius: 0,
        borderWidth: 2,
      }]
    },
    options: {
      responsive: true,
      plugins: { legend: { display: false } },
      scales: {
        x: { grid: { display: false }, ticks: { color: '#8B90A0', maxTicksLimit: 8 } },
        y: { grid: { color: '#262A35' }, ticks: { color: '#8B90A0' }, beginAtZero: true }
      }
    }
  });
}

function renderFunnel(funnel) {
  const container = document.getElementById('funnel-container');
  const max = funnel.length ? funnel[0].count : 0;

  if (!max) {
    container.innerHTML = '<div class="empty-state">No funnel data yet. Load sample data to see this in action.</div>';
    return;
  }

  container.innerHTML = funnel.map((step, i) => {
    const pct = max > 0 ? Math.max((step.count / max) * 100, 4) : 0;
    const label = FUNNEL_LABELS[i] || escapeHtml(step.step);
    return `
      <div class="funnel-row">
        <div class="funnel-label">${label}</div>
        <div class="funnel-bar-track">
          <div class="funnel-bar-fill" style="width: ${pct}%">${step.count}</div>
        </div>
      </div>`;
  }).join('');
}

function renderTopEvents(topEvents) {
  const list = document.getElementById('top-events-list');
  if (!topEvents.length) {
    list.innerHTML = '<div class="empty-state">No events yet.</div>';
    return;
  }
  list.innerHTML = topEvents.map(e => `
    <li><span>${escapeHtml(e.name)}</span><span class="mono">${e.count}</span></li>
  `).join('');
}

function renderInsights(findings) {
  const panel = document.getElementById('insights-panel');
  const content = document.getElementById('insights-content');
  panel.style.display = 'block';

  if (!findings.length) {
    content.innerHTML = '<div class="empty-state">Nothing notable this week — no big swings in volume or funnel conversion vs. the prior period.</div>';
    return;
  }

  content.innerHTML = findings.map(f => `
    <div class="insight-item ${f.severity}">${escapeHtml(f.message)}</div>
  `).join('');
}

function getSelectedDays() {
  return document.getElementById('range-select').value;
}

function onRangeChange() {
  loadAll();
}

function renderOnboarding(status) {
  const steps = [
    { key: 'has_events', label: 'Send your first event', href: '/settings', linkLabel: 'Get your API key' },
    { key: 'has_funnel', label: 'Create a funnel', href: '/funnels', linkLabel: 'Go to Funnels' },
    { key: 'has_teammate', label: 'Invite a teammate', href: '/settings', linkLabel: 'Go to Settings' },
  ];

  const allDone = steps.every(s => status[s.key]);
  const panel = document.getElementById('onboarding-panel');

  if (allDone) {
    panel.style.display = 'none';
    return;
  }

  panel.style.display = 'block';
  document.getElementById('onboarding-content').innerHTML = steps.map(s => {
    const done = status[s.key];
    return `
      <div class="checklist-item ${done ? 'done' : ''}">
        <span class="check-mark">${done ? '✓' : ''}</span>
        <span class="check-label" style="flex: 1;">${s.label}</span>
        ${done ? '' : `<a href="${s.href}">${s.linkLabel} →</a>`}
      </div>`;
  }).join('');
}

async function loadAll() {
  const days = getSelectedDays();
  document.getElementById('volume-title').textContent = `Event volume, last ${days} days`;
  document.getElementById('kpi-events-label').textContent = `Events (${days}d)`;
  document.getElementById('kpi-users-label').textContent = `Active users (${days}d)`;

  let summary, series, funnel;
  try {
    [summary, series, funnel] = await Promise.all([
      fetchJson(`/api/v1/analytics/summary?days=${days}`),
      fetchJson(`/api/v1/analytics/timeseries?days=${days}`),
      fetchJson(`/api/v1/analytics/funnel?steps=${FUNNEL_STEPS.join(',')}&days=${days}`),
    ]);
  } catch (err) {
    // If the core data fails to load, say so clearly instead of leaving
    // KPIs stuck on "—" with no explanation, or throwing an unhandled
    // error that silently breaks the rest of the page.
    document.getElementById('kpi-events').textContent = '—';
    document.getElementById('kpi-users').textContent = '—';
    document.getElementById('kpi-conversion').textContent = '—';
    document.getElementById('funnel-container').innerHTML =
      `<div class="empty-state">Couldn't load dashboard data: ${escapeHtml(err.message)}</div>`;
    return;
  }

  document.getElementById('kpi-events').textContent = summary.total_events.toLocaleString();
  document.getElementById('kpi-users').textContent = summary.active_users.toLocaleString();

  const first = funnel.funnel[0]?.count || 0;
  const last = funnel.funnel[funnel.funnel.length - 1]?.count || 0;
  document.getElementById('kpi-conversion').textContent = first > 0 ? Math.round((last / first) * 100) + '%' : '—';

  renderTopEvents(summary.top_events);
  renderFunnel(funnel.funnel);
  renderVolumeChart(series.series);

  // Insights are supplementary — if this one call fails, don't let it
  // block the rest of the dashboard from showing. Insights are always
  // computed over a fixed 7-vs-7-day window regardless of the selected
  // range, since they're a comparison metric, not a display range.
  try {
    const insightsData = await fetchJson('/api/v1/analytics/insights');
    renderInsights(insightsData.insights);
  } catch (err) {
    console.error('Insights failed to load:', err);
  }
}

(async function init() {
  const me = await requireSession();
  if (!me) return;
  document.getElementById('api-key-box').textContent = me.api_key;

  try {
    const status = await fetchJson('/api/v1/onboarding-status');
    renderOnboarding(status);
  } catch (err) {
    console.error('Onboarding status failed to load:', err);
  }

  await loadAll();
})();
