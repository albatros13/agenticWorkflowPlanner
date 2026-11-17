export async function request(user, path, method = 'GET', body) {
  let response;
  try {
    response = await fetch(path + '?user_id=' + encodeURIComponent(user), {
      method, headers: {'Content-Type': 'application/json'}, ...(body === undefined ? {} : {body: JSON.stringify(body)})
    });
  } catch (_) {
    throw new Error('Connection lost. The operation may have completed. Refresh saved inputs before retrying.');
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `Request failed (${response.status}).`);
  return data;
}
export const projectPath = id => '/coordinator/projects/' + encodeURIComponent(id);
export function download(name, source) {
  const url = URL.createObjectURL(new Blob([source], {type:'text/plain;charset=utf-8'}));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export function node(tag, text, cls) {
  const el = document.createElement(tag); if (text != null) el.textContent = text; if (cls) el.className = cls; return el;
}
export function details(title, value) {
  const el = node('details'); el.append(node('summary', title), node('pre', typeof value === 'string' ? value : JSON.stringify(value, null, 2))); return el;
}
export function status(text, type = '') { return node('span', text, 'status ' + type); }
