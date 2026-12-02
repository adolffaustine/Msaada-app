import React, { useEffect, useRef, useState, useCallback } from 'react';
import { api, getSid, setSid, getClientId } from '../api.js';
import UsageChart from '../components/UsageChart.jsx';
import Modal from '../components/Modal.jsx';

const GUEST_GREETING = "Karibu! I'm Msaada, your Liquid Technologies support assistant. I can check your internet connection right now — just share your site name or CID (for example, 'Meticulous Tanzania' or 'LTZ1900201'). Unaweza pia kuandika kwa Kiswahili.";

function greetingFor(authInfo) {
  if (!authInfo?.authenticated) return GUEST_GREETING;
  const name = authInfo.identity || 'there';
  const sites = authInfo.sites || [];
  if (sites.length === 1) {
    const s = sites[0];
    return `Karibu, ${name}! I'm Msaada, your Liquid Technologies support assistant. I have your site (${s.customerName || s.cid}) ready — how can I help with your connection today? Unaweza pia kuandika kwa Kiswahili.`;
  }
  if (sites.length > 1) {
    return `Karibu, ${name}! I'm Msaada, your Liquid Technologies support assistant. You have ${sites.length} site locations on your account — let me know which location you'd like me to check, or describe the issue. Unaweza pia kuandika kwa Kiswahili.`;
  }
  return `Karibu, ${name}! I'm Msaada, your Liquid Technologies support assistant. How can I help with your connection today? Unaweza pia kuandika kwa Kiswahili.`;
}

function FormattedText({ text }) {
  const parts = []; const re = /\*\*([^*\n]+)\*\*/g; let cur = 0, m;
  while ((m = re.exec(text || '')) !== null) {
    if (m.index > cur) parts.push(text.slice(cur, m.index));
    parts.push(<strong key={parts.length}>{m[1]}</strong>);
    cur = m.index + m[0].length;
  }
  if (cur < (text || '').length) parts.push(text.slice(cur));
  return <>{parts.map((p, i) => (typeof p === 'string' ? <span key={i}>{p}</span> : p))}</>;
}

export default function Chat() {
  const [items, setItems] = useState([]);
  const [input, setInput] = useState('');
  const [typing, setTyping] = useState(false);
  const [statusText, setStatusText] = useState('');
  const [streamText, setStreamText] = useState('');
  const [convs, setConvs] = useState([]);
  const [authInfo, setAuthInfo] = useState({ authenticated: false, identity: 'Guest', sites: [] });
  const [handover, setHandover] = useState(false);
  const [modal, setModal] = useState(null);
  const sidRef = useRef(getSid());
  const authRef = useRef(authInfo);
  const clientId = getClientId();
  const lastUser = useRef('');
  const lastSeq = useRef(0);
  const endRef = useRef(null);

  const showModal = (props) => new Promise((resolve) => setModal({ props, resolve }));
  const closeModal = (val) => { modal && modal.resolve(val); setModal(null); };
  const addItem = (it) => setItems((x) => [...x, it]);

  const loadHistory = useCallback(async (sid, info) => {
    const { ok, data } = await api.history(sid);
    const msgs = ok ? (data.messages || []) : [];
    const mapped = msgs.map((m) => ({ kind: 'bubble', role: m.role === 'user' ? 'user' : 'bot', text: m.text }));
    if (!mapped.length) mapped.push({ kind: 'bubble', role: 'bot', text: greetingFor(info || authRef.current) });
    setItems(mapped);
  }, []);

  const refreshConvs = useCallback(async () => {
    if (!authRef.current?.authenticated) { setConvs([]); return; }
    const { ok, data } = await api.conversations(sidRef.current);
    if (ok && data.authenticated) setConvs(data.conversations || []);
    else setConvs([]);
  }, []);

  const pollUpdates = useCallback(async () => {
    if (!sidRef.current) return;
    const { ok, data } = await api.updates(sidRef.current, lastSeq.current);
    if (!ok) return;
    if (data.handover && !handover) { setHandover(true); addItem({ kind: 'note', text: '👤 ' + (data.agentName || 'A support agent') + ' has joined the chat' }); }
    if (!data.handover && handover) { setHandover(false); addItem({ kind: 'note', text: '— our AI assistant is back with you —' }); }
    for (const m of data.messages || []) { if (m.seq <= lastSeq.current) continue; addItem({ kind: 'agent', agentName: m.agentName, text: m.text }); lastSeq.current = m.seq; }
    if (typeof data.seq === 'number' && data.seq > lastSeq.current) lastSeq.current = data.seq;
  }, [handover]);

  useEffect(() => {
    (async () => {
      const { ok, data } = await api.startSession(clientId, sidRef.current);
      if (ok && data.sessionId) { sidRef.current = data.sessionId; setSid(data.sessionId); }
      const info = {
        authenticated: !!data?.authenticated,
        identity: data?.identity || 'Guest',
        sites: data?.sites || [],
      };
      authRef.current = info;
      setAuthInfo(info);
      await loadHistory(sidRef.current, info);
      const u = await api.updates(sidRef.current, 0);
      if (u.ok) { lastSeq.current = u.data.seq || 0; setHandover(!!u.data.handover); }
      if (info.authenticated) refreshConvs();
    })();
    const t1 = setInterval(pollUpdates, 8000);
    const t2 = setInterval(() => { if (authRef.current?.authenticated) refreshConvs(); }, 30000);
    return () => { clearInterval(t1); clearInterval(t2); };
    // eslint-disable-next-line
  }, []);

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth' }); }, [items, typing, statusText, streamText]);

  const send = async () => {
    const text = input.trim(); if (!text || typing) return;
    lastUser.current = text; setInput('');
    addItem({ kind: 'bubble', role: 'user', text });
    setTyping(true);
    setStatusText('One moment...');
    setStreamText('');
    const { ok, data } = await api.chatStream(sidRef.current, clientId, text, (evt) => {
      if (evt.type === 'status') {
        setStatusText(evt.text || 'Working...');
      } else if (evt.type === 'delta') {
        setStatusText('');
        setStreamText((prev) => prev + (evt.text || ''));
      } else if (evt.type === 'reset_stream') {
        setStreamText('');
      }
    });
    setTyping(false);
    setStatusText('');
    setStreamText('');
    if (!ok) { addItem({ kind: 'bubble', role: 'bot', text: "Pole — that didn't go through. Please tap send again." }); return; }
    if (data.sessionId && data.sessionId !== sidRef.current) { sidRef.current = data.sessionId; setSid(data.sessionId); }
    if (data.handover) { setHandover(true); pollUpdates(); return; }
    if (data.reply) addItem({ kind: 'bubble', role: 'bot', text: data.reply, feedback: true });
    if (data.card?.chart && (data.card.chart.sent_mbps?.length || data.card.chart.recv_mbps?.length)) {
      addItem({ kind: 'chart', chart: data.card.chart });
    }
    if (data.card?.ticket) addItem({ kind: 'ticket', ticket: data.card.ticket });
    if (data.card?.requiresLogin) addItem({ kind: 'login' });
    if (authRef.current?.authenticated) refreshConvs();
  };

  const newChat = async () => {
    const { ok, data } = await api.newConversation(sidRef.current, clientId);
    if (ok && data.sessionId) { sidRef.current = data.sessionId; setSid(data.sessionId); }
    lastSeq.current = 0; setHandover(false);
    setItems([{ kind: 'bubble', role: 'bot', text: greetingFor(authRef.current) }]);
    if (authRef.current?.authenticated) refreshConvs();
  };

  const signOut = async () => {
    const { ok, data } = await api.logout(clientId);
    const nextSid = ok && data.sessionId ? data.sessionId : '';
    sidRef.current = nextSid; setSid(nextSid);
    const guest = { authenticated: false, identity: 'Guest', sites: [] };
    authRef.current = guest; setAuthInfo(guest); setConvs([]);
    lastSeq.current = 0; setHandover(false);
    setItems([{ kind: 'bubble', role: 'bot', text: GUEST_GREETING }]);
  };

  const switchConv = async (sid) => {
    if (sid === sidRef.current) return;
    sidRef.current = sid; setSid(sid); lastSeq.current = 0; setHandover(false);
    await loadHistory(sid);
    const u = await api.updates(sid, 0);
    if (u.ok) { lastSeq.current = u.data.seq || 0; setHandover(!!u.data.handover); }
    refreshConvs();
  };

  const renameConv = async (c) => {
    const t = await showModal({ title: 'Rename chat', input: c.title || '', okText: 'Save' });
    if (t === null || !String(t).trim()) return;
    await api.renameConversation(sidRef.current, c.sid, String(t).trim());
    refreshConvs();
  };
  const deleteConv = async (c) => {
    const okv = await showModal({ title: 'Delete chat', message: 'Delete this chat? This cannot be undone.', okText: 'Delete' });
    if (okv === null) return;
    await api.deleteConversation(sidRef.current, c.sid);
    if (c.sid === sidRef.current) await newChat(); else refreshConvs();
  };

  const fmtTime = (ts) => { if (!ts) return ''; const d = new Date(ts * 1000), n = new Date(); return d.toDateString() === n.toDateString() ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString([], { day: '2-digit', month: 'short' }); };

  return (
    <div className="app-shell">
      {authInfo.authenticated && (
        <aside className="sidebar">
          <div className="sidebar-head"><span>Your chats</span><span className="muted sm" style={{ float: 'right', fontWeight: 400 }}>{authInfo.identity}</span></div>
          <button className="newchat-btn" onClick={newChat}>+ New chat</button>
          <div className="conv-list">
            {convs.length === 0 && <div className="conv-empty">No chats yet.</div>}
            {convs.map((c) => (
              <div key={c.sid} className={'conv-item' + (c.sid === sidRef.current ? ' active' : '')}>
                <div className="conv-main" onClick={() => switchConv(c.sid)}>
                  <div className="conv-title">{c.unread && <span className="dot">●</span>}{c.title}</div>
                  <div className="conv-time">{fmtTime(c.lastSeen)}{c.handover ? ' · live agent' : ''}</div>
                </div>
                <button className="icon" title="Rename" onClick={() => renameConv(c)}>✎</button>
                <button className="icon" title="Delete" onClick={() => deleteConv(c)}>🗑</button>
              </div>
            ))}
          </div>
        </aside>
      )}

      <main className="main">
        <header className="topbar">
          <div className="brand"><div className="logo">💬</div><div><div className="b1">Msaada</div><div className="b2">Liquid Technologies — connectivity support</div></div></div>
          <div className="spacer" />
          <button className="pill" onClick={newChat}>New chat</button>
          {authInfo.authenticated
            ? <button className="pill" onClick={signOut}>Sign out</button>
            : <>
                <a href="/login" className="pill navy" style={{ textDecoration: 'none' }}>Client sign in</a>
              </>}
        </header>

        <div className="messages">
          <div className="messages-inner">
            {items.map((it, i) => {
              if (it.kind === 'chart') return <UsageChart key={i} chart={it.chart} />;
              if (it.kind === 'note') return <div key={i} className="center-note"><span className="live-banner">{it.text}</span></div>;
              if (it.kind === 'login') return (
                <div key={i} className="ticket-card" style={{ borderColor: 'var(--navy)', background: 'var(--navy-soft)' }}>
                  <div className="t-head">Protected site</div>
                  <div className="t-hint" style={{ margin: '6px 0 10px' }}>This site requires client authentication before diagnostics or account details can be shared.</div>
                  <a href="/login" className="pill primary" style={{ textDecoration: 'none', display: 'inline-block' }}>Client sign in →</a>
                </div>
              );
              if (it.kind === 'ticket') return (
                <div key={i} className="ticket-card"><div className="t-head">Case logged <span className="t-sev">{it.ticket.severity}</span></div>
                  <div className="t-ref">Reference: <b>{it.ticket.reference || it.ticket.id}</b></div>
                  <div className="t-hint">Our team will follow up shortly.</div></div>
              );
              if (it.kind === 'agent') return (
                <div key={i} className="row left"><div className="agent-col"><div className="agent-name">{it.agentName} · Liquid NOC</div><div className="bubble agent"><FormattedText text={it.text} /></div></div></div>
              );
              return (
                <div key={i} className={'row ' + (it.role === 'user' ? 'right' : 'left')}>
                  <div className="col">
                    <div className={'bubble ' + (it.role === 'user' ? 'user' : 'bot')}>{it.role === 'bot' ? <FormattedText text={it.text} /> : it.text}</div>
                    {it.feedback && <Feedback onRate={(r) => api.feedback(sidRef.current, r, it.text, lastUser.current)} />}
                  </div>
                </div>
              );
            })}
            {typing && (
              <div className="row left">
                <div className="col">
                  {streamText
                    ? <div className="bubble bot"><FormattedText text={streamText} /><span className="stream-cursor">▍</span></div>
                    : <div className="bubble bot status-pill"><span className="dots-inline"><span></span><span></span><span></span></span><span>{statusText || 'Thinking...'}</span></div>}
                </div>
              </div>
            )}
            <div ref={endRef} />
          </div>
        </div>

        <div className="composer-wrap">
          <div className="composer">
            <textarea rows={1} value={input}
              placeholder={handover ? 'A support agent is with you — type your message…' : authInfo.authenticated ? 'Describe your issue or ask a question…' : "Type your site name or CID — e.g. 'Meticulous Tanzania' or 'LTZ1900201'"}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } }} />
            <button className="send" onClick={send}>➤</button>
          </div>
        </div>
      </main>

      <Modal open={!!modal} {...(modal?.props || {})} onClose={closeModal} />
    </div>
  );
}

function Feedback({ onRate }) {
  const [done, setDone] = useState('');
  if (done) return <div className="fb-done">{done === 'up' ? 'Asante for the feedback 👍' : 'Asante — we’ll use this to improve 🙏'}</div>;
  return (
    <div className="fb-row">
      <button className="fb" onClick={() => { onRate('up'); setDone('up'); }}>👍</button>
      <button className="fb" onClick={() => { onRate('down'); setDone('down'); }}>👎</button>
    </div>
  );
}