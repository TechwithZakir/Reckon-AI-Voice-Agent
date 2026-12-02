/* Small SVG charts used by the Dashboard and Analytics pages. They draw only what they are given; an empty series shows a plain message instead of an empty frame. */
(() => {
'use strict';
const { esc } = window.App;
const niceMax = m => { if (!(m > 0)) return 1; const steps = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]; const p = Math.pow(10, Math.floor(Math.log10(m))); const n = m / p; return (steps.find(s => s >= n) || 10) * p; };
const none = msg => `<div class="empty">${esc(msg || 'No data yet.')}</div>`;

window.App.spark = (vals, w = 116, h = 34) => {
  if (!vals.length || vals.every(v => v === 0)) return '';
  const max = Math.max(...vals), min = Math.min(...vals), n = Math.max(vals.length - 1, 1);
  const x = i => 2 + i * (w - 4) / n, y = v => h - 5 - (v - min) / (max - min || 1) * (h - 11);
  const pts = vals.map((v, i) => x(i).toFixed(1) + ',' + y(v).toFixed(1)).join(' ');
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" aria-hidden="true"><polygon points="${x(0)},${h - 2} ${pts} ${x(n)},${h - 2}" style="fill:var(--accent);fill-opacity:.12"/><polyline points="${pts}" fill="none" style="stroke:var(--accent)" stroke-width="1.75" stroke-linejoin="round"/><circle cx="${x(vals.length - 1)}" cy="${y(vals[vals.length - 1])}" r="3" style="fill:var(--accent)"/></svg>`;
};

window.App.barChart = (vals, labels, label, unit = '') => {
  if (!vals.length || vals.every(v => !v)) return none('No calls in this period.');
  const W = 640, H = 210, L = 34, B = 26, T = 18, R = 8, max = niceMax(Math.max(...vals)), bw = (W - L - R) / vals.length;
  const y = v => T + (H - T - B) * (1 - v / max), pk = vals.indexOf(Math.max(...vals));
  let g = ''; for (let i = 0; i <= 4; i++) { const v = max * i / 4; g += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="gl"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end" class="axis">${Math.round(v)}</text>`; }
  const step = Math.ceil(vals.length / 13);
  const bars = vals.map((v, i) => `<rect x="${L + i * bw + bw * 0.18}" y="${y(v)}" width="${bw * 0.64}" height="${H - B - y(v)}" rx="3" class="bar${i === pk ? ' peak' : ''}"><title>${esc(labels[i])}: ${v}${unit}</title></rect>${i % step === 0 ? `<text x="${L + i * bw + bw / 2}" y="${H - 9}" text-anchor="middle" class="axis">${esc(labels[i])}</text>` : ''}`).join('');
  return `<svg viewBox="0 0 ${W} ${H}" class="chart" role="img" aria-label="${esc(label)}">${g}${bars}<text x="${L + pk * bw + bw / 2}" y="${y(vals[pk]) - 6}" text-anchor="middle" class="val">${vals[pk]}${unit}</text></svg>`;
};

/** series: [{values: [number|null], color}] ; null values leave a gap, so a day with no calls is not drawn as 0 %. */
window.App.lineChart = (sr, labels, label, o = {}) => {
  if (!sr.some(s => s.values.some(v => v != null))) return none('No calls in this period.');
  const W = 640, H = o.h || 210, L = 40, B = 26, T = 14, R = 64, min = o.min ?? 0, max = o.max ?? niceMax(Math.max(...sr.flatMap(s => s.values.filter(v => v != null))));
  const x = i => L + i * (W - L - R) / Math.max(labels.length - 1, 1), y = v => T + (H - T - B) * (1 - (v - min) / (max - min)), f = o.fmt || (v => Math.round(v));
  let g = ''; for (let i = 0; i <= 4; i++) { const v = min + (max - min) * i / 4; g += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="gl"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end" class="axis">${f(v)}</text>`; }
  const step = Math.ceil(labels.length / 7);
  const xl = labels.map((l, i) => i % step === 0 ? `<text x="${x(i)}" y="${H - 9}" text-anchor="middle" class="axis">${esc(l)}</text>` : '').join('');
  const lines = sr.map(s => {
    const segs = []; let cur = [];
    s.values.forEach((v, i) => { if (v == null) { if (cur.length) segs.push(cur); cur = []; } else cur.push([x(i), y(v)]); });
    if (cur.length) segs.push(cur);
    const last = s.values.map((v, i) => [v, i]).filter(p => p[0] != null).pop();
    return segs.map(sg => sg.length === 1 ? `<circle cx="${sg[0][0]}" cy="${sg[0][1]}" r="3" style="fill:${s.color}"/>` : `<polyline points="${sg.map(p => p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ')}" fill="none" style="stroke:${s.color}" stroke-width="2.25" stroke-linejoin="round"/>`).join('') +
      (last ? `<circle cx="${x(last[1])}" cy="${y(last[0])}" r="3.5" style="fill:${s.color}"/><text x="${x(last[1]) + 8}" y="${y(last[0]) + 4}" class="val">${f(last[0])}</text>` : '');
  }).join('');
  return `<svg viewBox="0 0 ${W} ${H}" class="chart" role="img" aria-label="${esc(label)}">${g}${xl}${lines}</svg>`;
};

window.App.hbars = (items, unit = '') => {
  if (!items.length) return none();
  const mx = Math.max(...items.map(i => i.v), 1);
  return `<div style="display:flex;flex-direction:column;gap:10px">${items.map(i => `<div class="hbar"><span>${esc(i.l)}</span><span class="track"><i style="width:${(i.v / mx * 100).toFixed(1)}%"></i></span><span class="num r">${i.v}${unit}</span></div>`).join('')}</div>`;
};
})();
