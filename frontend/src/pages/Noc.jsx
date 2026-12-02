import React, { useEffect, useRef, useState, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { api, getSid } from '../api.js';

export default function Noc() {
  const nav = useNavigate();
  const sid = getSid();
  const N = api.noc(sid);
  const [me, setMe] = useState(null);
  const [view, setView] = useState('cases');
  const [queue, setQueue] = useState([]);
  const [cases, setCases] = useState([]);
  const [meInfo, setMeInfo] = useState({});
  const [activeCase, setActiveCase] = useState(null);
  const [activeChat, setActiveChat] = useState(null);   // {sid, transcript, ...}
  const [reply, setReply] = useState('');
  const [roster, setRoster] = useState(null);
  const isMgr = !!me?.manager;
  const timer = useRef(null);

  const refreshCases = useCallback(async () => { const { ok, data } = await N.cases(); if (ok) { setCases(data.cases || []); setMeInfo(data.me || {}); } }, []);
  const refreshQueue = useCallback(async () => { const { ok, data } = await N.queue(); if (ok) setQueue(data.queue || []); }, []);

  useEffect(() => {
    (async () => {
      const { ok, data } = await api.me(sid);
      if (!ok || !data.authenticated || data.role !== 'staff') { nav('/login'); return; }
      setMe(data);
      refreshCases(); refreshQueue(); N.presence();
    })();
    timer.current = setInterval(() => { N.presence(); refreshQueue(); refreshCases(); if (activeChat) openChat(activeChat.sid); }, 8000);
    return () => clearInterval(timer.current);
    // eslint-disable-next-line
  }, []);

  const openCase = async (ref) => { const { ok, data } = await N.case(ref); if (ok) setActiveCase(data.case); };
  const openChat = async (s) => { const { ok, data } = await N.session(s); if (ok) setActiveChat(data); };

  const attention = cases.filter((c) => c.followUpDue || !c.assigneeEmail).length;

  return (
    <div className="noc">
      <header className="noc-top">
        <div className="logo small">N</div>
        <div className="noc-title">NOC Console <span className="noc-agent">{me?.identity}{isMgr ? ' (Manager)' : ''}</span></div>
        <nav className="noc-nav">
          <button className={view === 'cases' ? 'navbtn on' : 'navbtn'} onClick={() => setView('cases')}>Cases {cases.length}{attention > 0 && <span className="attn">⚠ {attention}</span>}</button>
          <button className={view === 'live' ? 'navbtn on' : 'navbtn'} onClick={() => setView('live')}>Live {queue.length}</button>
          <button className={view === 'shifts' ? 'navbtn on' : 'navbtn'} onClick={() => { setView('shifts'); N.roster().then((r) => r.ok && setRoster(r.data)); }}>Shifts</button>
        </nav>
        <div className="spacer" />
        <button className="pill" onClick={() => nav('/')}>← Chat</button>
      </header>

      {view === 'cases' && (
        <div className="noc-body">
          <aside className="noc-list">
            {cases.length === 0 && <div className="conv-empty">No cases yet.</div>}
            {cases.map((c) => (
              <button key={c.reference} className={'case-item' + (activeCase?.reference === c.reference ? ' active' : '')} onClick={() => openCase(c.reference)}>
                <div className="ci-head"><b>{c.reference}</b><span className="chip">{c.status}</span>{c.followUpDue && <span className="chip red">follow-up</span>}</div>
                <div className="ci-name">{c.customerName || c.cid}</div>
                <div className="ci-sum">{(c.summary || '').slice(0, 90)}</div>
                <div className={'ci-assign' + (c.assigneeName ? '' : ' un')}>{c.assigneeName ? 'Assigned: ' + c.assigneeName : 'Unassigned'}</div>
              </button>
            ))}
          </aside>
          <main className="noc-detail">
            {!activeCase ? <div className="muted">Select a case.</div> : <CaseDetail c={activeCase} me={meInfo} isMgr={isMgr} N={N} onChange={() => { openCase(activeCase.reference); refreshCases(); }} onOpenChat={(s) => { setView('live'); openChat(s); }} />}
          </main>
        </div>
      )}

      {view === 'live' && (
        <div className="noc-body">
          <aside className="noc-list">
            {queue.length === 0 && <div className="conv-empty">No chats need attention.</div>}
            {queue.map((q) => (
              <button key={q.sid} className={'case-item' + (activeChat?.sid === q.sid ? ' active' : '')} onClick={() => openChat(q.sid)}>
                <div className="ci-head"><b>{q.identity}</b><span className={'chip' + (q.handover ? ' green' : ' amber')}>{q.handover ? 'LIVE' : 'WAITING'}</span></div>
                {q.reason && <div className="ci-sum">{q.reason}</div>}
                {q.lastPreview && <div className="ci-sum muted">{q.lastPreview}</div>}
              </button>
            ))}
          </aside>
          <main className="noc-detail">
            {!activeChat ? <div className="muted">Select a conversation.</div> : (
              <div className="livechat">
                <div className="lc-head">{activeChat.identity} · {activeChat.role}{activeChat.handover ? ' — LIVE (you are driving)' : ''}
                  <button className="pill green" onClick={() => N.takeover(activeChat.sid).then(() => openChat(activeChat.sid))}>Take over</button>
                  <button className="pill red" onClick={async () => { await N.release(activeChat.sid, ''); openChat(activeChat.sid); }}>Release to AI</button>
                </div>
                <div className="lc-thread">
                  {(activeChat.transcript || []).map((m, i) => <div key={i} className={'row ' + (m.role === 'user' ? 'left' : 'right')}><div className={'bubble ' + (m.role === 'user' ? 'cust' : 'bot')}>{m.text}</div></div>)}
                </div>
                <div className="lc-composer">
                  <input value={reply} placeholder="Reply to the customer…" onChange={(e) => setReply(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') { N.reply(activeChat.sid, reply).then(() => { setReply(''); openChat(activeChat.sid); }); } }} />
                  <button className="pill navy" onClick={() => { N.reply(activeChat.sid, reply).then(() => { setReply(''); openChat(activeChat.sid); }); }}>Send</button>
                </div>
              </div>
            )}
          </main>
        </div>
      )}

      {view === 'shifts' && <Shifts roster={roster} N={N} canEdit={isMgr} reload={() => N.roster().then((r) => r.ok && setRoster(r.data))} />}
    </div>
  );
}

function CaseDetail({ c, me, isMgr, N, onChange, onOpenChat }) {
  const [status, setStatus] = useState(c.status);
  const [note, setNote] = useState('');
  const statuses = ['New', 'Assigned', 'In Progress', 'Pending', 'Resolved', 'Closed', 'Cancelled'];
  return (
    <div className="card detail">
      <div className="d-head"><b className="mono">{c.reference}</b> <span className="chip">{c.opco} · {c.assignedGroup}</span>{c.followUpDue && <span className="chip red">follow-up due</span>}</div>
      <div className="d-name">{c.customerName}{c.cid ? ' — CID ' + c.cid : ''}</div>
      {c.interface && <div className="muted sm">Interface: {c.interface}</div>}
      {c.contact && <div className="muted sm">Contact: {c.contact}</div>}
      <div className="d-sum">{c.summary}</div>
      {c.preEscalationChecks && <div className="muted sm"><b>Already checked:</b> {c.preEscalationChecks}</div>}
      <div className="d-row">
        <span className="muted sm">Assignee: <b>{c.assigneeName || 'unassigned'}</b></span>
        {!isMgr && <button className="pill" onClick={() => N.assign(c.reference, me.email, me.agentName).then(onChange)}>Assign to me</button>}
        {c.sessionId && <button className="pill green" onClick={() => onOpenChat(c.sessionId)}>Open customer chat</button>}
      </div>
      <div className="d-row">
        <select value={status} onChange={(e) => setStatus(e.target.value)}>{statuses.map((s) => <option key={s}>{s}</option>)}</select>
        <input value={note} placeholder="Update note (on Resolved/Closed it becomes a lesson)" onChange={(e) => setNote(e.target.value)} />
        <button className="pill navy" onClick={() => N.status(c.reference, status, note.trim()).then(() => { setNote(''); onChange(); })}>Update</button>
      </div>
      <div className="hist"><div className="hist-h">History</div>
        {(c.statusHistory || []).map((h, i) => <div key={i} className="hist-row"><span className="muted">{new Date(h.at * 1000).toLocaleString()} · {h.by}</span> — <b>{h.status}</b>{h.note ? ': ' + h.note : ''}</div>)}
      </div>
    </div>
  );
}

function Shifts({ roster, N, canEdit, reload }) {
  const days = [['mon', 'Mon'], ['tue', 'Tue'], ['wed', 'Wed'], ['thu', 'Thu'], ['fri', 'Fri'], ['sat', 'Sat'], ['sun', 'Sun']];
  const [vals, setVals] = useState({});
  const [status, setStatus] = useState('');
  useEffect(() => {
    if (!roster) return;
    const r = roster.roster || { days: {}, members: {} };
    const v = {};
    for (const [k] of days) v[k] = (r.days[k] || []).map((e) => e + (r.members[e] && r.members[e] !== e ? ' — ' + r.members[e] : '')).join(', ');
    setVals(v);
  }, [roster]);
  const save = async () => {
    const out = {};
    for (const [k] of days) out[k] = (vals[k] || '').split(',').map((s) => s.trim()).filter(Boolean).map((tok) => { const p = tok.split(/\s[—-]\s/); return p[1] ? { email: p[0].trim(), name: p[1].trim() } : { email: p[0].trim() }; });
    setStatus('Saving…'); const { ok } = await N.setRoster(out); setStatus(ok ? 'Saved ✓' : 'Failed'); reload();
  };
  const upload = async (e) => {
    const f = e.target.files[0]; if (!f) return;
    const b64 = await new Promise((res) => { const fr = new FileReader(); fr.onload = () => res(fr.result); fr.readAsDataURL(f); });
    const { ok } = await N.uploadSchedule(f.name, b64); setStatus(ok ? 'Schedule uploaded ✓' : 'Upload failed');
  };
  return (
    <div className="shifts">
      <h3>Weekly shift roster</h3>
      <p className="muted sm">Cases auto-assign (round-robin) to whoever is on shift. Enter <b>email — Name</b>, comma-separated. {!canEdit && '(view only — managers edit)'}</p>
      {days.map(([k, label]) => (
        <div className="roster-row" key={k}>
          <div className="rd" style={{ color: roster?.today === k ? 'var(--green)' : 'var(--text-2)' }}>{label}{roster?.today === k ? ' •' : ''}</div>
          <input disabled={!canEdit} value={vals[k] || ''} onChange={(e) => setVals({ ...vals, [k]: e.target.value })} placeholder="email — Name, email — Name" />
        </div>
      ))}
      {canEdit && <div className="d-row"><button className="pill green" onClick={save}>Save roster</button><span className="muted sm">{status}</span></div>}
      <h3 style={{ marginTop: 18 }}>Schedule file</h3>
      <p className="muted sm">Upload the weekly timetable (image/doc) for reference.</p>
      {canEdit && <input type="file" onChange={upload} />}
    </div>
  );
}