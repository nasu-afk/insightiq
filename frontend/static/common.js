// Shared across all app pages (dashboard, funnels, users, settings).

async function requireSession() {
  const res = await fetch('/api/v1/me');
  if (!res.ok) {
    window.location.href = '/';
    return null;
  }
  const me = await res.json();
  const nameEl = document.getElementById('tenant-name');
  if (nameEl) nameEl.textContent = me.tenant_name;
  return me;
}

async function doLogout() {
  await fetch('/auth/logout', { method: 'POST' });
  window.location.href = '/';
}

// Event names / end_user_ids come from data the tenant's own backend sends
// us — never trust them as HTML when rendering into innerHTML.
function escapeHtml(str) {
  const div = document.createElement('div');
  div.textContent = str == null ? '' : String(str);
  return div.innerHTML;
}

// escapeHtml is only safe for HTML TEXT CONTENT — it does not escape quote
// characters, since quotes have no special meaning there. It is NOT safe
// for embedding a value inside an HTML attribute (title="...", value="...",
// onclick="..."), where an unescaped quote can break out of the attribute.
// Use this instead for attribute values.
function escapeAttr(str) {
  if (str == null) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

// Safely embed `str` as a JS string-literal argument inside an inline HTML
// event handler, e.g. `onclick="fn(${jsAttr(x)})"`. JSON.stringify supplies
// correct JS-level escaping (backslashes, embedded quotes); escapeAttr on
// top of that protects the surrounding double-quoted HTML attribute itself.
function jsAttr(str) {
  return escapeAttr(JSON.stringify(str == null ? '' : String(str)));
}

async function fetchJson(url, options) {
  const res = await fetch(url, options);
  let data = null;
  try { data = await res.json(); } catch (e) { /* no body */ }
  if (!res.ok) {
    const message = (data && data.detail) ? data.detail : `Request failed (${res.status})`;
    throw new Error(message);
  }
  return data;
}
