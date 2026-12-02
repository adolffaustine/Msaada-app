import React, { useEffect, useRef, useState, useCallback } from 'react';
import { api, getStaffSid, setStaffSid, clearStaffSid } from '../api.js';

export default function Staff() {
  const [me, setMe] = useState(null);
  const [checking, setChecking] = useState(true);

  useEffect(() => {
    (async () => {
      const sid = getStaffSid();
      if (sid) {
        const { ok, data } = await api.me(sid);
        if (ok && data.authenticated && data.role === 'staff') setMe({ ...data, sid });
        else clearStaffSid();
      }
      setChecking(false);
    })();
  }, []);

  if (checking) return <div className="login-wrap"><div className="muted">Loading…</div></div>;
  if (!me) return <StaffLogin onLogin={setMe} />;
  return <Console me={me} onSignout={() => { clearStaffSid(); setMe(null); }} />;
}

function StaffLogin({ onLogin }) {
  const [identifier, setIdentifier] = useState('');
  const [password, setPassword] = useState('');
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setErr('');
    const { ok, data } = await api.staffLogin(identifier.trim(), password);
    setBusy(false);
    if (!ok || !data.ok) { setErr(data.error || 'Sign-in failed.'); return; }
    setStaffSid(data.sessionId);
    onLogin({ identity: data.identity, manager: data.manager, staffRole: data.staffRole, sid: data.sessionId });
  };
  return (
    <div className="login-wrap">
      <form className="card login-card" onSubmit={submit}>
        <div className="login-logo">N</div>
        <div className="login-title">Staff sign in</div>
        <div className="login-sub">NOC / Manager — validated against the monitoring system</div>
        <label className="lbl">Work email</label>
        <input className="field" value={identifier} onChange={(e) => setIdentifier(e.target.value)} placeholder="you@liquidtech.co.tz" required />
        <label className="lbl">Password</label>
        <input className="field" type="password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        {err && <div className="login-err">{err}</div>}
        <button className="primary login-btn" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
        <a href="/" className="staff-link" style={{ textAlign: 'center', border: 0 }}>← Customer chat</a>
      </form>
    </div>
  );
}

function Console({ me, onSignout }) {
  const S = api.staff(me.sid);
  const [view, setView] = useState('cases');
  const [queue, setQueue] = useState([]);
  const [cases, setCases] = useState([]);
  const [resolutions, setResolutions] = useState([]);
  const [meInfo, setMeInfo] = useState({});
  const [activeCase, setActiveCase] = useState(null);
  const [activeChat, setActiveChat] = useState(null);
  const [reply, setReply] = useState('');
  const [roster, setRoster] = useState(null);
  const [sensitiveSites, setSensitiveSites] = useState([]);
  const [clients, setClients] = useState([]);
  const isMgr = !!me.manager;
  const timer = useRef(null);

  const refreshCases = useCallback(async () => { const { ok, data } = await S.cases(); if (ok) { setCases(data.cases || []); setMeInfo(data.me || {}); } }, []);
  const refreshQueue = useCallback(async () => { const { ok, data } = await S.queue(); if (ok) setQueue(data.queue || []); }, []);
  const refreshResolutions = useCallback(async () => { const { ok, data } = await S.resolutions(); if (ok) setResolutions(data.resolutions || []); }, []);
  const refreshAccess = useCallback(async () => {
    const [sRes, cRes] = await Promise.all([S.sensitiveSites(), S.clients()]);
    if (sRes.ok) setSensitiveSites(sRes.data.sites || []);
    if (cRes.ok) setClients(cRes.data.clients || []);
  }, []);
  const openCase = async (ref) => { const { ok, data } = await S.case(ref); if (ok) setActiveCase(data.case); };
  const openChat = async (s) => { const { ok, data } = await S.session(s); if (ok) setActiveChat(data); };

  useEffect(() => {
    refreshCases(); refreshQueue(); refreshResolutions(); refreshAccess(); S.presence();
    timer.current = setInterval(() => {
      S.presence(); refreshQueue(); refreshCases();
      if (activeChat) openChat(activeChat.sid);
    }, 8000);
    return () => clearInterval(timer.current);
    // eslint-disable-next-line
  }, []);

  const attention = cases.filter((c) => c.followUpDue || !c.assigneeEmail).length;

  return (
    <div className="noc">
      <header className="noc-top">
        <div className="logo small">N</div>
        <div className="noc-title">NOC / Admin Console <span className="noc-agent">{me.identity}{isMgr ? ' (Manager)' : ''}</span></div>
        <nav className="noc-nav">
          <button className={view === 'cases' ? 'navbtn on' : 'navbtn'} onClick={() => setView('cases')}>Cases {cases.length}{attention > 0 && <span className="attn">⚠ {attention}</span>}</button>
          <button className={view === 'live' ? 'navbtn on' : 'navbtn'} onClick={() => setView('live')}>Live {queue.length}</button>
          <button className={view === 'resolved' ? 'navbtn on' : 'navbtn'} onClick={() => { setView('resolved'); refreshResolutions(); }}>Resolved by AI {resolutions.length}</button>
          <button className={view === 'shifts' ? 'navbtn on' : 'navbtn'} onClick={() => { setView('shifts'); S.roster().then((r) => r.ok && setRoster(r.data)); }}>Shifts</button>
          <button className={view === 'access' ? 'navbtn on' : 'navbtn'} onClick={() => { setView('access'); refreshAccess(); }}>Sensitive Sites {sensitiveSites.length}</button>
        </nav>
        <div className="spacer" />
        <a href="/" className="pill" style={{ textDecoration: 'none' }}>← Chat</a>
        <button className="pill" onClick={onSignout}>Sign out</button>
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
            {!activeCase ? <div className="muted">Select a case.</div>
              : <CaseDetail c={activeCase} me={meInfo} isMgr={isMgr} S={S}
                  onChange={() => { openCase(activeCase.reference); refreshCases(); }}
                  onOpenChat={(s) => { setView('live'); openChat(s); }} />}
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
                <div className="lc-head">{activeChat.identity}{activeChat.handover ? ' — LIVE (you are driving)' : ''}
                  <button className="pill green" onClick={() => S.takeover(activeChat.sid).then(() => openChat(activeChat.sid))}>Take over</button>
                  <button className="pill red" onClick={async () => { await S.release(activeChat.sid, ''); openChat(activeChat.sid); }}>Release to AI</button>
                </div>
                <div className="lc-thread">
                  {(activeChat.transcript || []).map((m, i) => <div key={i} className={'row ' + (m.role === 'user' ? 'left' : 'right')}><div className={'bubble ' + (m.role === 'user' ? 'cust' : 'bot')}>{m.text}</div></div>)}
                </div>
                <div className="lc-composer">
                  <input value={reply} placeholder="Reply to the customer…" onChange={(e) => setReply(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') { S.reply(activeChat.sid, reply).then(() => { setReply(''); openChat(activeChat.sid); }); } }} />
                  <button className="pill navy" onClick={() => { S.reply(activeChat.sid, reply).then(() => { setReply(''); openChat(activeChat.sid); }); }}>Send</button>
                </div>
              </div>
            )}
          </main>
        </div>
      )}

      {view === 'resolved' && (
        <div className="noc-detail" style={{ padding: 18 }}>
          <h3 style={{ marginTop: 0 }}>Resolved by AI (no ticket needed)</h3>
          <p className="muted sm">Customer-confirmed fixes the assistant handled end-to-end. Each is also saved as a knowledge lesson.</p>
          {resolutions.length === 0 && <div className="conv-empty">Nothing yet.</div>}
          {resolutions.map((r, i) => (
            <div key={i} className="card" style={{ padding: 14, marginBottom: 10, maxWidth: 760 }}>
              <div className="ci-head"><b>{r.customerName || 'Customer'}</b>{r.cid && <span className="chip">{r.cid}</span>}{r.linkType && <span className="chip">{r.linkType}</span>}
                <span className="muted sm" style={{ marginLeft: 'auto' }}>{new Date(r.at * 1000).toLocaleString()}</span></div>
              <div className="sm"><b>Symptom:</b> {r.symptom}</div>
              <div className="sm"><b>Fix:</b> {r.resolution}</div>
              {r.sessionId && <button className="pill" style={{ marginTop: 8 }} onClick={() => { setView('live'); openChat(r.sessionId); }}>Open chat</button>}
            </div>
          ))}
        </div>
      )}

      {view === 'shifts' && <Shifts roster={roster} S={S} canEdit={isMgr} reload={() => S.roster().then((r) => r.ok && setRoster(r.data))} />}
      {view === 'access' && <AccessControl S={S} sensitiveSites={sensitiveSites} clients={clients} reload={refreshAccess} />}
    </div>
  );
}

function CaseDetail({ c, me, isMgr, S, onChange, onOpenChat }) {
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
        {!isMgr && <button className="pill" onClick={() => S.assign(c.reference, me.email, me.agentName).then(onChange)}>Assign to me</button>}
        {c.sessionId && <button className="pill green" onClick={() => onOpenChat(c.sessionId)}>Open customer chat</button>}
      </div>
      <div className="d-row">
        <select value={status} onChange={(e) => setStatus(e.target.value)}>{statuses.map((s) => <option key={s}>{s}</option>)}</select>
        <input value={note} placeholder="Update note (on Resolved/Closed it becomes a lesson)" onChange={(e) => setNote(e.target.value)} />
        <button className="pill navy" onClick={() => S.status(c.reference, status, note.trim()).then(() => { setNote(''); onChange(); })}>Update</button>
      </div>
      <div className="hist"><div className="hist-h">History</div>
        {(c.statusHistory || []).map((h, i) => <div key={i} className="hist-row"><span className="muted">{new Date(h.at * 1000).toLocaleString()} · {h.by}</span> — <b>{h.status}</b>{h.note ? ': ' + h.note : ''}</div>)}
      </div>
    </div>
  );
}

function Shifts({ roster, S, canEdit, reload }) {
  const days = [['mon', 'Mon'], ['tue', 'Tue'], ['wed', 'Wed'], ['thu', 'Thu'], ['fri', 'Fri'], ['sat', 'Sat'], ['sun', 'Sun']];
  const [vals, setVals] = useState({});
  const [status, setStatus] = useState('');
  useEffect(() => {
    if (!roster) return;
    const r = roster.roster || { days: {}, members: {} };
    const v = {};
    for (const [k] of days) v[k] = (r.days[k] || []).map((e) => e + (r.members[e] && r.members[e] !== e ? ' — ' + r.members[e] : '')).join(', ');
    setVals(v);
    // eslint-disable-next-line
  }, [roster]);
  const save = async () => {
    const out = {};
    for (const [k] of days) out[k] = (vals[k] || '').split(',').map((s) => s.trim()).filter(Boolean).map((tok) => { const p = tok.split(/\s[—-]\s/); return p[1] ? { email: p[0].trim(), name: p[1].trim() } : { email: p[0].trim() }; });
    setStatus('Saving…'); const { ok } = await S.setRoster(out); setStatus(ok ? 'Saved ✓' : 'Failed'); reload();
  };
  const upload = async (e) => {
    const f = e.target.files[0]; if (!f) return;
    const b64 = await new Promise((res) => { const fr = new FileReader(); fr.onload = () => res(fr.result); fr.readAsDataURL(f); });
    const { ok } = await S.uploadSchedule(f.name, b64); setStatus(ok ? 'Schedule uploaded ✓' : 'Upload failed');
  };
  return (
    <div className="shifts">
      <h3>Weekly shift roster</h3>
      <p className="muted sm">Cases auto-assign (round-robin) to whoever is on shift; managers are excluded. Enter <b>email — Name</b>, comma-separated. {!canEdit && '(view only — managers edit)'}</p>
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
      <div className="d-row"><span className="muted sm">{status}</span></div>
    </div>
  );
}

function AccessControl({ S, sensitiveSites, clients, reload }) {
  const [pattern, setPattern] = useState('');
  const [note, setNote] = useState('');
  const [cName, setCName] = useState('');
  const [cEmail, setCEmail] = useState('');
  const [cPhone, setCPhone] = useState('');
  const [cPass, setCPass] = useState('');
  const [cSites, setCSites] = useState('');
  const [msg, setMsg] = useState('');

  const addSite = async (e) => {
    e.preventDefault();
    if (!pattern.trim()) return;
    const { ok } = await S.addSensitiveSite(pattern.trim(), note.trim());
    if (ok) { setPattern(''); setNote(''); setMsg('Sensitive site rule added ✓'); reload(); }
  };

  const addClient = async (e) => {
    e.preventDefault();
    setMsg('');
    const { ok, data } = await S.addClient({
      name: cName.trim(),
      email: cEmail.trim(),
      phone: cPhone.trim(),
      password: cPass,
      siteQuery: cSites.trim(),
    });
    if (ok) {
      setCName(''); setCEmail(''); setCPhone(''); setCPass(''); setCSites('');
      setMsg('Client account added ✓');
      reload();
    } else {
      setMsg(data?.detail || 'Could not add client account');
    }
  };

  return (
    <div className="noc-detail" style={{ padding: 18, maxWidth: 860 }}>
      <h3 style={{ marginTop: 0 }}>Sensitive sites (require client login)</h3>
      <p className="muted sm">
        By default, all clients can chat with Msaada without signing in. Any CID or site/customer name listed below will be protected — anonymous visitors will be asked to sign in at <code>/login</code> to view diagnostics or log tickets for it.
      </p>
      <form className="d-row" onSubmit={addSite} style={{ marginBottom: 14 }}>
        <input value={pattern} onChange={(e) => setPattern(e.target.value)} placeholder="CID or site name (e.g. LTZ1900201 or Bank of Tanzania)" required />
        <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Reason / note (optional)" />
        <button className="pill primary">Add protected site</button>
      </form>
      {sensitiveSites.length === 0 && <div className="conv-empty">No sensitive sites configured — all sites are accessible without login.</div>}
      {sensitiveSites.map((s) => (
        <div key={s.id} className="card" style={{ padding: '10px 14px', marginBottom: 8, display: 'flex', alignItems: 'center', gap: 10 }}>
          <b className="mono">{s.pattern}</b>
          {s.note && <span className="muted sm">{s.note}</span>}
          <span className="muted sm" style={{ marginLeft: 'auto' }}>by {s.addedBy}</span>
          <button className="pill red" onClick={() => S.removeSensitiveSite(s.id).then(reload)}>Remove</button>
        </div>
      ))}

      <h3 style={{ marginTop: 26 }}>Client login accounts</h3>
      <p className="muted sm">
        Logged-in clients see their chat history sidebar and Msaada automatically knows their site(s) without asking (only asking which location if they have multiple sites).
      </p>
      <form className="card" style={{ padding: 14, marginBottom: 14, display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }} onSubmit={addClient}>
        <input className="field" value={cName} onChange={(e) => setCName(e.target.value)} placeholder="Company / client name" required />
        <input className="field" value={cSites} onChange={(e) => setCSites(e.target.value)} placeholder="Site search or CIDs (comma-separated)" required />
        <input className="field" value={cEmail} onChange={(e) => setCEmail(e.target.value)} placeholder="Email (e.g. noc@client.co.tz)" required />
        <input className="field" value={cPhone} onChange={(e) => setCPhone(e.target.value)} placeholder="Phone (optional)" />
        <input className="field" type="password" value={cPass} onChange={(e) => setCPass(e.target.value)} placeholder="Password" required />
        <button className="primary">Create client login</button>
      </form>
      {msg && <div className="sm" style={{ marginBottom: 10, color: 'var(--green)' }}>{msg}</div>}
      {clients.map((c) => (
        <div key={c.id} className="card" style={{ padding: '10px 14px', marginBottom: 8, display: 'flex', alignItems: 'center', gap: 10 }}>
          <div>
            <b>{c.name}</b> <span className="muted sm">({c.email || c.phone})</span>
            <div className="muted sm">Sites query: <span className="mono">{c.siteQuery}</span></div>
          </div>
          <button className="pill red" style={{ marginLeft: 'auto' }} onClick={() => S.removeClient(c.id).then(reload)}>Remove</button>
        </div>
      ))}
    </div>
  );
}