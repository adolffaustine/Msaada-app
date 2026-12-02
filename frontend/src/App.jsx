<<<<<<< Updated upstream
import React, { useEffect, useRef, useState, useCallback } from 'react';
import * as echarts from 'echarts';
import { streamChat, getHistory, postReset } from './api.js';

const SESSION_KEY = 'msaada_session_v1';

function getOrCreateSessionId() {
  let sid = localStorage.getItem(SESSION_KEY);
  if (!sid) {
    sid = crypto.randomUUID();
    localStorage.setItem(SESSION_KEY, sid);
  }
  return sid;
}

// Render a small subset of markdown (**bold**) safely without innerHTML.
function FormattedText({ text }) {
  const parts = [];
  const re = /\*\*([^*\n]+)\*\*/g;
  let cursor = 0;
  for (const m of (text || '').matchAll(re)) {
    if (m.index > cursor) parts.push(text.slice(cursor, m.index));
    parts.push(<strong key={parts.length}>{m[1]}</strong>);
    cursor = m.index + m[0].length;
  }
  if (cursor < (text || '').length) parts.push(text.slice(cursor));
  return <>{parts.map((p, i) => typeof p === 'string' ? <span key={i}>{p}</span> : p)}</>;
}

function ChartCard({ chart }) {
  const ref = useRef(null);
  useEffect(() => {
    if (!ref.current) return;
    const c = echarts.init(ref.current, null, { renderer: 'svg' });
    const series = [];
    if (chart.recv_mbps?.length) series.push({
      name: 'Download (Mbps)', type: 'line', smooth: true, showSymbol: false,
      data: chart.recv_mbps, lineStyle: { width: 2, color: '#1e345e' },
      areaStyle: { color: 'rgba(30,52,94,.08)' },
    });
    if (chart.sent_mbps?.length) series.push({
      name: 'Upload (Mbps)', type: 'line', smooth: true, showSymbol: false,
      data: chart.sent_mbps, lineStyle: { width: 2, color: '#00b380' },
      areaStyle: { color: 'rgba(0,179,128,.12)' },
    });
    if (chart.capacity_mbps) series.push({
      name: 'Capacity', type: 'line', data: [],
      markLine: {
        symbol: 'none', silent: true,
        lineStyle: { type: 'dashed', color: '#b53d2e', width: 1.5 },
        label: { formatter: 'Capacity', color: '#b53d2e' },
        data: [{ yAxis: chart.capacity_mbps }],
      },
    });
    c.setOption({
      grid: { left: '10%', right: '4%', top: 40, bottom: 30, containLabel: true },
      legend: { top: 0, textStyle: { color: '#334155', fontSize: 11 } },
      tooltip: { trigger: 'axis', valueFormatter: v => (v ?? 0).toFixed(2) + ' Mbps' },
      xAxis: { type: 'time', axisLabel: { color: '#64748b', fontSize: 10 } },
      yAxis: {
        type: 'value', name: 'Mbps',
        axisLabel: { color: '#64748b', fontSize: 10, overflow: 'truncate' },
      },
      series,
    });
    const onResize = () => c.resize();
    window.addEventListener('resize', onResize);
    return () => { window.removeEventListener('resize', onResize); c.dispose(); };
  }, [chart]);

  return (
    <div className="chart-card">
      <div className="chart-head">
        <span className="chart-title">Recent usage on {chart.interface || 'your link'}</span>
        {chart.capacity_mbps ? <span className="chart-cap">Capacity: {chart.capacity_mbps} Mbps</span> : null}
      </div>
      <div ref={ref} style={{ width: '100%', height: 240 }} />
    </div>
  );
}

function TicketCard({ ticket }) {
  const sev = ticket.severity || 'medium';
  return (
    <div className="ticket-card">
      <div className="ticket-head">
        <span className="ticket-icon">🎫</span>
        <span className="ticket-title">Support ticket logged</span>
        <span className={`ticket-sev ${sev}`}>{sev}</span>
      </div>
      <div className="ticket-ref">Reference: <span className="mono">#{ticket.id}</span></div>
      <div className="ticket-hint">Our team will follow up with you shortly.</div>
    </div>
  );
}
=======
import React from 'react';
import { Routes, Route } from 'react-router-dom';
import Chat from './pages/Chat.jsx';
import Staff from './pages/Staff.jsx';
import Login from './pages/Login.jsx';
>>>>>>> Stashed changes

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/staff" element={<Staff />} />
      <Route path="/noc" element={<Staff />} />
      <Route path="/admin" element={<Staff />} />
      <Route path="/*" element={<Chat />} />
    </Routes>
  );
}