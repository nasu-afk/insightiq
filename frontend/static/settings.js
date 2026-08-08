let currentUserId = null;
let currentUserIsAdmin = false;
let currentApiKey = '';
let activeQuickstartTab = 'curl';

function buildQuickstartSnippets(apiKey) {
  const key = apiKey || 'YOUR_API_KEY';
  return {
    curl: `curl -X POST http://localhost:8000/api/v1/events \\
  -H "X-API-Key: ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "event_name": "signup_completed",
    "end_user_id": "user_123",
    "properties": { "plan": "pro" }
  }'`,
    js: `await fetch("http://localhost:8000/api/v1/events", {
  method: "POST",
  headers: {
    "X-API-Key": "${key}",
    "Content-Type": "application/json"
  },
  body: JSON.stringify({
    event_name: "signup_completed",
    end_user_id: "user_123",
    properties: { plan: "pro" }
  })
});`,
    py: `import requests

requests.post(
    "http://localhost:8000/api/v1/events",
    headers={"X-API-Key": "${key}"},
    json={
        "event_name": "signup_completed",
        "end_user_id": "user_123",
        "properties": {"plan": "pro"},
    },
)`,
  };
}

function showQuickstartTab(tab) {
  activeQuickstartTab = tab;
  ['curl', 'js', 'py'].forEach(t => {
    document.getElementById(`qs-tab-${t}`).classList.toggle('active', t === tab);
  });
  const snippets = buildQuickstartSnippets(currentApiKey);
  document.getElementById('quickstart-code').textContent = snippets[tab];
  document.getElementById('copy-confirm').textContent = '';
}

function copyQuickstart() {
  const code = document.getElementById('quickstart-code').textContent;
  navigator.clipboard.writeText(code).then(() => {
    document.getElementById('copy-confirm').textContent = 'Copied.';
  }).catch(() => {
    document.getElementById('copy-confirm').textContent = "Couldn't copy — select and copy the text manually.";
  });
}

function formatDate(iso) {
  if (!iso) return '—';
  return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
}

function formatDateTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) +
    ' ' + d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
}

const AUDIT_ACTION_LABELS = {
  'api_key.regenerate': 'Regenerated API key',
  'team.add_member': 'Added team member',
  'team.remove_member': 'Removed team member',
  'team.reset_password': 'Reset password for',
  'funnel.create': 'Created funnel',
  'funnel.delete': 'Deleted funnel',
};

async function loadAuditLog() {
  const panel = document.getElementById('audit-log-panel');
  if (!currentUserIsAdmin) {
    panel.style.display = 'none';
    return;
  }
  panel.style.display = 'block';

  const tbody = document.getElementById('audit-log-tbody');
  try {
    const { entries } = await fetchJson('/api/v1/audit-log?limit=50');
    if (!entries.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="empty-state">No admin actions logged yet.</td></tr>';
      return;
    }
    tbody.innerHTML = entries.map(e => `
      <tr>
        <td class="empty-state" style="padding: 12px 8px; text-align: left;">${formatDateTime(e.created_at)}</td>
        <td>${escapeHtml(e.actor_email)}</td>
        <td>${escapeHtml(AUDIT_ACTION_LABELS[e.action] || e.action)}</td>
        <td class="mono" style="font-size: 12px;">${escapeHtml(e.target || '—')}</td>
      </tr>
    `).join('');
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="4" class="empty-state">Couldn't load audit log: ${escapeHtml(err.message)}</td></tr>`;
  }
}

async function regenerateKey() {
  const errEl = document.getElementById('regen-error');
  errEl.textContent = '';

  if (!confirm('Regenerate the API key? The old key will stop working immediately.')) return;

  const btn = document.getElementById('regen-btn');
  btn.disabled = true;
  try {
    const data = await fetchJson('/api/v1/api-key/regenerate', { method: 'POST' });
    document.getElementById('api-key-box').textContent = data.api_key;
    currentApiKey = data.api_key;
    showQuickstartTab(activeQuickstartTab);
    await loadAuditLog();
  } catch (err) {
    errEl.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}

function toggleAddMemberForm() {
  const form = document.getElementById('add-member-form');
  form.style.display = form.style.display === 'none' ? 'block' : 'none';
}

async function submitAddMember() {
  const errEl = document.getElementById('add-member-error');
  errEl.textContent = '';

  const email = document.getElementById('member-email').value.trim();
  const password = document.getElementById('member-password').value;
  const role = document.getElementById('member-role').value;

  try {
    await fetchJson('/api/v1/team', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password, role }),
    });
    document.getElementById('member-email').value = '';
    document.getElementById('member-password').value = '';
    toggleAddMemberForm();
    await loadTeam();
    await loadAuditLog();
  } catch (err) {
    errEl.textContent = err.message;
  }
}

async function removeMember(id) {
  if (!confirm('Remove this team member? They will lose access immediately.')) return;
  try {
    await fetchJson(`/api/v1/team/${id}`, { method: 'DELETE' });
    await loadTeam();
    await loadAuditLog();
  } catch (err) {
    alert(err.message);
  }
}

async function resetMemberPassword(id, email) {
  if (!confirm(`Reset the password for ${email}? Their current password will stop working immediately.`)) return;
  try {
    const data = await fetchJson(`/api/v1/team/${id}/reset-password`, { method: 'POST' });
    alert(`New temporary password for ${email}:\n\n${data.temporary_password}\n\nThere's no email provider connected yet, so copy this now and share it with them directly — it won't be shown again.`);
    await loadAuditLog();
  } catch (err) {
    alert(err.message);
  }
}

async function loadTeam() {
  const tbody = document.getElementById('team-tbody');

  let members;
  try {
    ({ members } = await fetchJson('/api/v1/team'));
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="4" class="empty-state">Couldn't load team: ${escapeHtml(err.message)}</td></tr>`;
    return;
  }

  tbody.innerHTML = members.map(m => `
    <tr>
      <td>${escapeHtml(m.email)}</td>
      <td><span class="role-badge ${m.role}">${escapeHtml(m.role)}</span></td>
      <td>${formatDate(m.created_at)}</td>
      <td style="display: flex; gap: 6px; justify-content: flex-end;">
        ${currentUserIsAdmin
          ? `<button class="btn-outline" style="padding: 6px 10px; font-size: 12px;" onclick="resetMemberPassword(${jsAttr(m.id)}, ${jsAttr(m.email)})">Reset password</button>`
          : ''}
        ${currentUserIsAdmin && m.id !== currentUserId
          ? `<button class="btn-danger" onclick="removeMember(${jsAttr(m.id)})">Remove</button>`
          : ''}
      </td>
    </tr>
  `).join('');

  // Only admins can manage the team — hide the controls for everyone else
  // rather than showing them and failing server-side on click.
  document.getElementById('add-member-btn').style.display = currentUserIsAdmin ? 'inline-block' : 'none';
  document.getElementById('regen-btn').style.display = currentUserIsAdmin ? 'inline-block' : 'none';
}

(async function init() {
  const me = await requireSession();
  if (!me) return;
  currentUserId = me.user_id;
  currentUserIsAdmin = me.role === 'admin';
  currentApiKey = me.api_key || '';
  document.getElementById('api-key-box').textContent = me.api_key || 'No active key';
  document.getElementById('workspace-name').textContent = `${me.tenant_name} · you're signed in as ${me.email} (${me.role})`;
  showQuickstartTab('curl');
  await loadTeam();
  await loadAuditLog();
})();
