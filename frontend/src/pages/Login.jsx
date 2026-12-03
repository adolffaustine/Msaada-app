import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api, setSid } from '../api.js';

export default function Login() {
  const [identifier, setIdentifier] = useState('');
  const [password, setPassword] = useState('');
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const nav = useNavigate();

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setErr('');
    const { ok, data } = await api.login(identifier.trim(), password);
    setBusy(false);
    if (!ok || !data.ok) { setErr(data.error || 'Sign-in failed.'); return; }
    setSid(data.sessionId);
    nav('/');
  };

  return (
    <div className="login-wrap">
      <form className="card login-card" onSubmit={submit}>
        <div className="login-logo">💬</div>
        <div className="login-title">Sign in to Msaada</div>
        <div className="login-sub">Liquid Technologies — connectivity support</div>
        <label className="lbl">Email or phone number</label>
        <input className="field" autoComplete="username" value={identifier} onChange={(e) => setIdentifier(e.target.value)} placeholder="e.g. demo@meticulous.co.tz or 0700123456" required />
        <label className="lbl">Password</label>
        <input className="field" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        {err && <div className="login-err">{err}</div>}
        <button className="primary login-btn" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
        <a href="/" className="staff-link" style={{ textAlign: 'center', border: 0 }}>← Continue without signing in</a>
      </form>
    </div>
  );
}