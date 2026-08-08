let stepCount = 0;
let filterCount = 0;

function addStepInput(value) {
  stepCount += 1;
  const container = document.getElementById('step-inputs');
  const row = document.createElement('div');
  row.className = 'step-input-row';
  row.innerHTML = `
    <input type="text" class="input-inline step-input" list="event-names-datalist" placeholder="event_name, e.g. signup_completed" value="${value ? escapeAttr(value) : ''}" />
    <button class="step-remove" onclick="this.parentElement.remove()" title="Remove step" aria-label="Remove step">×</button>
  `;
  container.appendChild(row);
}

function addFilterInput() {
  filterCount += 1;
  const container = document.getElementById('filter-inputs');
  const row = document.createElement('div');
  row.className = 'filter-input-row';
  row.innerHTML = `
    <input type="text" class="input-inline filter-key" list="property-keys-datalist" placeholder="property key, e.g. plan" />
    <span class="filter-eq">=</span>
    <input type="text" class="input-inline filter-value" placeholder="value, e.g. enterprise" />
    <button class="step-remove" onclick="this.parentElement.remove()" title="Remove filter" aria-label="Remove filter">×</button>
  `;
  container.appendChild(row);
}

async function loadEventNamesForAutocomplete() {
  try {
    const { event_names } = await fetchJson('/api/v1/events/event-names');
    const datalist = document.getElementById('event-names-datalist');
    datalist.innerHTML = event_names.map(name => `<option value="${escapeAttr(name)}"></option>`).join('');
  } catch (err) {
    // Autocomplete is a convenience, not a requirement — fail silently.
    console.error('Could not load event names for autocomplete:', err);
  }
}

async function loadPropertyKeysForAutocomplete() {
  try {
    const { keys } = await fetchJson('/api/v1/events/property-keys');
    const datalist = document.getElementById('property-keys-datalist');
    datalist.innerHTML = keys.map(key => `<option value="${escapeAttr(key)}"></option>`).join('');
  } catch (err) {
    console.error('Could not load property keys for autocomplete:', err);
  }
}

function toggleCreateForm() {
  const form = document.getElementById('create-form');
  const isHidden = form.style.display === 'none';
  form.style.display = isHidden ? 'block' : 'none';
  if (isHidden && document.getElementById('step-inputs').children.length === 0) {
    addStepInput();
    addStepInput();
  }
}

async function submitFunnel() {
  const errEl = document.getElementById('create-error');
  errEl.textContent = '';

  const name = document.getElementById('funnel-name').value.trim();
  const steps = Array.from(document.querySelectorAll('.step-input'))
    .map(el => el.value.trim())
    .filter(Boolean);

  const filters = [];
  document.querySelectorAll('.filter-input-row').forEach(row => {
    const key = row.querySelector('.filter-key').value.trim();
    const value = row.querySelector('.filter-value').value.trim();
    if (key && value) filters.push({ key, value });
  });

  if (!name) { errEl.textContent = 'Give the funnel a name.'; return; }
  if (steps.length === 0) { errEl.textContent = 'Add at least one step.'; return; }

  try {
    await fetchJson('/api/v1/funnels', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, steps, filters }),
    });
    document.getElementById('funnel-name').value = '';
    document.getElementById('step-inputs').innerHTML = '';
    document.getElementById('filter-inputs').innerHTML = '';
    toggleCreateForm();
    await loadFunnels();
  } catch (err) {
    errEl.textContent = err.message;
  }
}

async function deleteFunnel(id) {
  if (!confirm('Delete this funnel? This cannot be undone.')) return;
  try {
    await fetchJson(`/api/v1/funnels/${id}`, { method: 'DELETE' });
    await loadFunnels();
  } catch (err) {
    alert(`Couldn't delete funnel: ${err.message}`);
  }
}

function renderFunnelBars(steps) {
  const max = steps.length ? steps[0].count : 0;
  if (!max) return '<div class="empty-state">No matching events yet for this funnel.</div>';

  return steps.map(step => {
    const pct = Math.max((step.count / max) * 100, 4);
    return `
      <div class="funnel-row">
        <div class="funnel-label">${escapeHtml(step.step)}</div>
        <div class="funnel-bar-track">
          <div class="funnel-bar-fill" style="width: ${pct}%">${step.count}</div>
        </div>
      </div>`;
  }).join('');
}

async function loadFunnels() {
  const listEl = document.getElementById('funnels-list');
  const days = document.getElementById('range-select').value;

  let funnels;
  try {
    ({ funnels } = await fetchJson('/api/v1/funnels'));
  } catch (err) {
    listEl.innerHTML = `<div class="panel"><div class="empty-state">Couldn't load funnels: ${escapeHtml(err.message)}</div></div>`;
    return;
  }

  if (!funnels.length) {
    listEl.innerHTML = '<div class="panel"><div class="empty-state">No funnels yet. Create one to see how users move through your product.</div></div>';
    return;
  }

  listEl.innerHTML = funnels.map(f => `
    <div class="funnel-card" id="funnel-${f.id}">
      <div class="funnel-card-header">
        <h3>${escapeHtml(f.name)}</h3>
        <div style="display: flex; gap: 8px;">
          <button class="btn-outline" onclick="window.location.href='/api/v1/funnels/${f.id}/export?days=${days}'">Export CSV</button>
          <button class="btn-danger" onclick="deleteFunnel(${jsAttr(f.id)})">Delete</button>
        </div>
      </div>
      <div style="margin-bottom: 8px;">
        ${f.steps.map(s => `<span class="step-chip">${escapeHtml(s)}</span>`).join('')}
      </div>
      ${f.filters && f.filters.length ? `
        <div style="margin-bottom: 14px;">
          ${f.filters.map(flt => `<span class="segment-chip">${escapeHtml(flt.key)} = ${escapeHtml(flt.value)}</span>`).join('')}
        </div>
      ` : '<div style="margin-bottom: 14px;"></div>'}
      <div id="funnel-results-${f.id}"><div class="empty-state">Loading results…</div></div>
    </div>
  `).join('');

  // Load each funnel's results independently so one slow/failed query
  // doesn't block the others from rendering.
  funnels.forEach(async f => {
    try {
      const data = await fetchJson(`/api/v1/funnels/${f.id}/results?days=${days}`);
      document.getElementById(`funnel-results-${f.id}`).innerHTML = renderFunnelBars(data.funnel);
    } catch (err) {
      document.getElementById(`funnel-results-${f.id}`).innerHTML =
        `<div class="empty-state">Couldn't load results: ${escapeHtml(err.message)}</div>`;
    }
  });
}

(async function init() {
  const me = await requireSession();
  if (!me) return;
  loadEventNamesForAutocomplete();
  loadPropertyKeysForAutocomplete();
  await loadFunnels();
})();
