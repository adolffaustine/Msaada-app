const SID_KEY = 'msaada_session_v2';
const CLIENT_KEY = 'msaada_client_v1';
const STAFF_SID_KEY = 'msaada_staff_sid';

export const getSid = () => localStorage.getItem(SID_KEY) || '';
export const setSid = (s) => localStorage.setItem(SID_KEY, s);
export const getStaffSid = () => localStorage.getItem(STAFF_SID_KEY) || '';
export const setStaffSid = (s) => localStorage.setItem(STAFF_SID_KEY, s);
export const clearStaffSid = () => localStorage.removeItem(STAFF_SID_KEY);

export function getClientId() {
  let c = localStorage.getItem(CLIENT_KEY);
  if (!c) { c = crypto.randomUUID().replace(/-/g, '').slice(0, 24); localStorage.setItem(CLIENT_KEY, c); }
  return c;
}

async function jpost(path, body, headers = {}) {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify(body) });
  return { status: r.status, ok: r.ok, data: await r.json().catch(() => ({})) };
}
async function jget(path, headers = {}) {
  const r = await fetch(path, { headers });
  return { status: r.status, ok: r.ok, data: await r.json().catch(() => ({})) };
}
async function jdel(path, headers = {}) {
  const r = await fetch(path, { method: 'DELETE', headers });
  return { status: r.status, ok: r.ok, data: await r.json().catch(() => ({})) };
}

async function streamPost(path, body, onEvent) {
  const r = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok || !r.body) {
    const data = await r.json().catch(() => ({}));
    return { status: r.status, ok: false, data };
  }
  const reader = r.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  let finalPayload = null;
  let errorPayload = null;
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf('\n\n')) !== -1) {
      const rawEvt = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      for (const line of rawEvt.split('\n')) {
        if (!line.startsWith('data:')) continue;
        const jsonStr = line.slice(5).trim();
        if (!jsonStr) continue;
        try {
          const evt = JSON.parse(jsonStr);
          if (evt.type === 'done') finalPayload = evt;
          else if (evt.type === 'error') errorPayload = evt;
          onEvent && onEvent(evt);
        } catch {
          // ignore malformed chunk
        }
      }
    }
  }
  if (errorPayload) return { status: 500, ok: false, data: errorPayload };
  if (finalPayload) return { status: 200, ok: true, data: finalPayload };
  return { status: 500, ok: false, data: { error: 'Stream ended unexpectedly' } };
}

export const api = {
  // customer (no login by default; optional login for sensitive sites & history)
  startSession: (clientId, sessionId) => jpost('/api/session/start', { clientId, sessionId }),
  login: (identifier, password) => jpost('/api/auth/login', { identifier, password }),
  logout: (clientId) => jpost('/api/auth/logout', { clientId }),
  chat: (sessionId, clientId, message) => jpost('/api/chat', { sessionId, clientId, message }),
  chatStream: (sessionId, clientId, message, onEvent) => streamPost('/api/chat/stream', { sessionId, clientId, message }, onEvent),
  history: (sid) => jget('/api/history?sessionId=' + encodeURIComponent(sid)),
  updates: (sid, after) => jget(`/api/updates?sessionId=${encodeURIComponent(sid)}&after=${after}`),
  conversations: (sid) => jget('/api/conversations?sessionId=' + encodeURIComponent(sid)),
  newConversation: (sid, clientId) => jpost('/api/conversations/new', { sessionId: sid, clientId }),
  renameConversation: (sid, target, title) => jpost('/api/conversations/rename', { sessionId: sid, sid: target, title }),
  deleteConversation: (sid, target) => jpost('/api/conversations/delete', { sessionId: sid, sid: target }),
  feedback: (sid, rating, botText, userText) => jpost('/api/feedback', { sessionId: sid, rating, botText, userText }),
  // staff / noc
  staffLogin: (identifier, password) => jpost('/api/auth/staff-login', { identifier, password }),
  me: (sid) => jget('/api/auth/me?sessionId=' + encodeURIComponent(sid)),
  staff: (sid) => {
    const H = { 'X-Session-Id': sid };
    return {
      queue: () => jget('/api/noc/queue', H),
      cases: () => jget('/api/noc/cases', H),
      case: (ref) => jget('/api/noc/case/' + encodeURIComponent(ref), H),
      session: (s) => jget('/api/noc/session/' + encodeURIComponent(s), H),
      presence: () => jpost('/api/noc/presence', {}, H),
      takeover: (s) => jpost('/api/noc/takeover', { sid: s }, H),
      reply: (s, text) => jpost('/api/noc/reply', { sid: s, text }, H),
      release: (s, note) => jpost('/api/noc/release', { sid: s, note }, H),
      suggestLesson: (s) => jpost('/api/noc/suggest-lesson', { sid: s }, H),
      assign: (reference, email, name) => jpost('/api/noc/assign', { reference, email, name }, H),
      status: (ref, status, note) => jpost('/api/noc/case/' + encodeURIComponent(ref) + '/status', { status, note }, H),
      resolutions: () => jget('/api/noc/resolutions', H),
      addKnowledge: (payload) => jpost('/api/noc/knowledge', payload, H),
      roster: () => jget('/api/noc/roster', H),
      setRoster: (days) => jpost('/api/noc/roster', { days }, H),
      uploadSchedule: (filename, dataBase64) => jpost('/api/noc/schedule', { filename, dataBase64 }, H),
      sensitiveSites: () => jget('/api/noc/sensitive-sites', H),
      addSensitiveSite: (pattern, note) => jpost('/api/noc/sensitive-sites', { pattern, note }, H),
      removeSensitiveSite: (id) => jdel('/api/noc/sensitive-sites/' + encodeURIComponent(id), H),
      clients: () => jget('/api/noc/clients', H),
      addClient: (payload) => jpost('/api/noc/clients', payload, H),
      removeClient: (id) => jdel('/api/noc/clients/' + encodeURIComponent(id), H),
    };
  },
};