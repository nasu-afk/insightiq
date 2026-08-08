const PAGE_SIZE = 50;
let currentOffset = 0;
let currentSearch = '';
let currentTotal = 0;
let searchDebounceTimer = null;

function formatDate(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }) +
    ' ' + d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
}

function onSearchInput() {
  clearTimeout(searchDebounceTimer);
  searchDebounceTimer = setTimeout(() => {
    currentSearch = document.getElementById('search-input').value.trim();
    currentOffset = 0;
    loadUsers();
  }, 300);
}

function changePage(direction) {
  const next = currentOffset + direction * PAGE_SIZE;
  if (next < 0 || next >= currentTotal) return;
  currentOffset = next;
  loadUsers();
}

function exportCsv() {
  const params = new URLSearchParams({ search: currentSearch });
  window.location.href = `/api/v1/users/export?${params}`;
}

async function loadUsers() {
  const tbody = document.getElementById('users-tbody');
  const emptyEl = document.getElementById('users-empty');
  const countEl = document.getElementById('result-count');

  let data;
  try {
    const params = new URLSearchParams({ limit: PAGE_SIZE, offset: currentOffset, search: currentSearch });
    data = await fetchJson(`/api/v1/users?${params}`);
  } catch (err) {
    emptyEl.innerHTML = `<div class="empty-state">Couldn't load users: ${escapeHtml(err.message)}</div>`;
    return;
  }

  currentTotal = data.total;
  countEl.textContent = data.total ? `${data.total} user${data.total === 1 ? '' : 's'}` : '';

  if (!data.users.length) {
    tbody.innerHTML = '';
    emptyEl.innerHTML = '<div class="empty-state">No users found. Try loading sample data from the Overview page.</div>';
  } else {
    emptyEl.innerHTML = '';
    tbody.innerHTML = data.users.map(u => `
      <tr class="clickable" tabindex="0" role="button" aria-label="View activity timeline for ${escapeAttr(u.end_user_id)}" onclick="openTimeline(${jsAttr(u.end_user_id)})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();openTimeline(${jsAttr(u.end_user_id)})}">
        <td class="mono">${escapeHtml(u.end_user_id)}</td>
        <td class="mono">${u.event_count}</td>
        <td>${formatDate(u.first_seen)}</td>
        <td>${formatDate(u.last_seen)}</td>
      </tr>
    `).join('');
  }

  const paginationRow = document.getElementById('pagination-row');
  const totalPages = Math.ceil(currentTotal / PAGE_SIZE);
  const currentPage = Math.floor(currentOffset / PAGE_SIZE) + 1;
  if (currentTotal > PAGE_SIZE) {
    paginationRow.style.display = 'flex';
    document.getElementById('page-label').textContent = `Page ${currentPage} of ${totalPages}`;
    document.getElementById('prev-btn').disabled = currentOffset === 0;
    document.getElementById('next-btn').disabled = currentOffset + PAGE_SIZE >= currentTotal;
  } else {
    paginationRow.style.display = 'none';
  }
}

let lastFocusedElement = null;

async function openTimeline(endUserId) {
  lastFocusedElement = document.activeElement;
  const modal = document.getElementById('timeline-modal');
  const body = document.getElementById('timeline-body');
  document.getElementById('timeline-user-id').textContent = endUserId;
  body.innerHTML = '<div class="empty-state">Loading…</div>';
  modal.style.display = 'flex';
  document.addEventListener('keydown', handleModalKeydown);
  modal.querySelector('.btn-outline')?.focus();

  try {
    const data = await fetchJson(`/api/v1/users/${encodeURIComponent(endUserId)}/timeline?limit=50`);
    body.innerHTML = data.events.map(e => {
      const hasProps = e.properties && Object.keys(e.properties).length > 0;
      const propsLine = hasProps
        ? `<div class="mono" style="font-size: 11px; color: var(--text-muted); margin-top: 2px;">${escapeHtml(JSON.stringify(e.properties))}</div>`
        : '';
      return `
        <div class="timeline-item" style="flex-direction: column; align-items: stretch;">
          <div style="display: flex; justify-content: space-between;">
            <span>${escapeHtml(e.event_name)}</span>
            <span class="ts mono">${formatDate(e.occurred_at)}</span>
          </div>
          ${propsLine}
        </div>`;
    }).join('');
  } catch (err) {
    body.innerHTML = `<div class="empty-state">Couldn't load timeline: ${escapeHtml(err.message)}</div>`;
  }
}

function handleModalKeydown(event) {
  if (event.key === 'Escape') closeTimeline();
}

function closeTimeline() {
  document.getElementById('timeline-modal').style.display = 'none';
  document.removeEventListener('keydown', handleModalKeydown);
  // Return focus to whatever row/element opened the modal — a keyboard
  // user shouldn't lose their place in the page when a modal closes.
  lastFocusedElement?.focus();
}

(async function init() {
  const me = await requireSession();
  if (!me) return;
  await loadUsers();
})();
