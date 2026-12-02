import React, { useEffect, useRef } from 'react';
import * as echarts from 'echarts';

export default function UsageChart({ chart }) {
  const ref = useRef(null);
  const hasData = !!(chart?.sent_mbps?.length || chart?.recv_mbps?.length);
  useEffect(() => {
    if (!ref.current || !hasData) return;
    const c = echarts.init(ref.current, null, { renderer: 'svg' });
    const series = [];
    if (chart.recv_mbps?.length) series.push({ name: 'Download (Mbps)', type: 'line', smooth: true, showSymbol: false, data: chart.recv_mbps, lineStyle: { width: 2, color: '#1e345e' }, areaStyle: { color: 'rgba(30,52,94,.08)' } });
    if (chart.sent_mbps?.length) series.push({ name: 'Upload (Mbps)', type: 'line', smooth: true, showSymbol: false, data: chart.sent_mbps, lineStyle: { width: 2, color: '#00b380' }, areaStyle: { color: 'rgba(0,179,128,.12)' } });
    if (chart.capacity_mbps) series.push({ name: 'Capacity', type: 'line', data: [], markLine: { symbol: 'none', silent: true, lineStyle: { type: 'dashed', color: '#b53d2e', width: 1.5 }, label: { formatter: 'Capacity', color: '#b53d2e' }, data: [{ yAxis: chart.capacity_mbps }] } });
    c.setOption({
      grid: { left: 40, right: 16, top: 30, bottom: 30 },
      legend: { top: 0, textStyle: { color: '#3d4a5c', fontSize: 11 } },
      tooltip: { trigger: 'axis', valueFormatter: (v) => (v ?? 0).toFixed(2) + ' Mbps' },
      xAxis: { type: 'time', axisLabel: { color: '#6b7a90', fontSize: 10 } },
      yAxis: { type: 'value', name: 'Mbps', axisLabel: { color: '#6b7a90', fontSize: 10 } },
      series,
    });
    const onR = () => c.resize();
    window.addEventListener('resize', onR);
    return () => { window.removeEventListener('resize', onR); c.dispose(); };
  }, [chart, hasData]);
  if (!hasData) return null;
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