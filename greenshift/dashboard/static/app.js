/* GreenShift dashboard: polls the JSON API every 5s and repaints in place. */
'use strict';

const $ = (id) => document.getElementById(id);
const hhmm = (iso) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
const colourClass = (g) => (g < 150 ? 'g' : g < 300 ? 'a' : 'r');
const colourHex = (g) => (g < 150 ? '#38d39f' : g < 300 ? '#f5b945' : '#f2615a');

let chart = null;

/* The shaded band marking the chosen window. Drawn under the line as a
   background plugin so it never hides the data. */
const windowShade = {
  id: 'windowShade',
  beforeDatasetsDraw(c, _args, opts) {
    const band = opts && opts.band;
    if (!band || band.from == null || band.to == null) return;
    const x = c.scales.x, area = c.chartArea, ctx = c.ctx;
    const x1 = x.getPixelForValue(band.from), x2 = x.getPixelForValue(band.to);
    if (!isFinite(x1) || !isFinite(x2)) return;
    ctx.save();
    ctx.fillStyle = 'rgba(56,211,159,0.16)';
    ctx.fillRect(Math.min(x1, x2), area.top, Math.max(2, Math.abs(x2 - x1)), area.bottom - area.top);
    ctx.restore();
  }
};

function drawChart(data) {
  const labels = data.points.map((p) => hhmm(p.start));
  const values = data.points.map((p) => p.g_per_kwh);
  const bw = data.best_window || {};
  let from = null, to = null;
  if (bw.start) {
    from = data.points.findIndex((p) => p.start === bw.start);
    const endMs = new Date(bw.end).getTime();
    to = data.points.findIndex((p) => new Date(p.start).getTime() >= endMs);
    if (from < 0) from = null;
    if (to < 0) to = data.points.length - 1;
  }

  if (!chart) {
    chart = new Chart($('chart'), {
      type: 'line',
      data: {
        labels,
        datasets: [{
          label: 'gCO₂/kWh',
          data: values,
          borderColor: '#5ea8ff',
          backgroundColor: 'rgba(94,168,255,0.10)',
          borderWidth: 2, pointRadius: 0, tension: 0.3, fill: true
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        animation: false,
        interaction: { intersect: false, mode: 'index' },
        plugins: {
          legend: { display: false },
          windowShade: { band: { from, to } },
          tooltip: { callbacks: { label: (c) => `${c.parsed.y.toFixed(0)} gCO₂/kWh` } }
        },
        scales: {
          x: { grid: { color: '#243049' }, ticks: { color: '#93a1bd', maxTicksLimit: 14 } },
          y: { grid: { color: '#243049' }, ticks: { color: '#93a1bd' },
               title: { display: true, text: 'gCO₂/kWh', color: '#93a1bd' } }
        }
      },
      plugins: [windowShade]
    });
  } else {
    chart.data.labels = labels;
    chart.data.datasets[0].data = values;
    chart.options.plugins.windowShade.band = { from, to };
    chart.update('none');
  }

  $('winnote').textContent = bw.start
    ? `Cleanest ${bw.duration_minutes}-minute window: ${hhmm(bw.start)}–${hhmm(bw.end)} UTC`
      + ` at ~${bw.avg_g_per_kwh} gCO₂/kWh · ${data.points.length} forecast slots`
      + ` from ${data.source} (${data.signal_type} signal).`
    : 'No complete window in the forecast horizon.';
}

async function loadForecast() {
  const r = await fetch('/api/forecast');
  const d = await r.json();
  const g = d.current.g_per_kwh;
  const cur = $('cur');
  cur.textContent = g.toFixed(0);
  cur.className = colourClass(g);
  cur.style.color = colourHex(g);
  $('src').textContent = `source ${d.source}${d.region ? ' · region ' + d.region : ''}`;
  $('sig').textContent = `${d.signal_type} signal`;
  drawChart(d);
}

async function loadJobs() {
  const d = await (await fetch('/api/jobs')).json();
  $('jobs').innerHTML = d.jobs.map((j) => {
    const dec = j.decision;
    let verdict = '<span class="reason">no decision yet</span>';
    let saving = '—';
    let why = '<span class="reason">press Decide</span>';
    if (dec) {
      verdict = dec.run_now
        ? '<span class="pill flexible">run now</span>'
        : `<b>${hhmm(dec.start_at)} UTC</b>`;
      saving = dec.run_now ? '0%' : `<span class="g">−${dec.saving_pct}%</span>`;
      why = `<span class="reason">${dec.reason}</span>`;
    }
    return `<tr>
      <td><b>${j.name}</b></td>
      <td><span class="pill ${j.urgency}">${j.urgency}</span></td>
      <td class="reason">${j.deadline ? hhmm(j.deadline) + ' UTC' : '—'}</td>
      <td>${verdict}</td><td>${saving}</td><td>${why}</td>
      <td><button class="ghost" data-job="${j.name}">Decide</button></td>
    </tr>`;
  }).join('');

  document.querySelectorAll('#jobs button[data-job]').forEach((b) => {
    b.onclick = async () => {
      b.disabled = true; b.textContent = '…';
      await fetch(`/api/decide/${encodeURIComponent(b.dataset.job)}`, { method: 'POST' });
      await Promise.all([loadJobs(), loadLedger()]);
    };
  });
}

async function loadLedger() {
  const d = await (await fetch('/api/ledger')).json();
  const t = d.totals;
  $('s-runs').textContent = t.runs;
  $('s-saved').textContent = `${t.g_saved.toFixed(0)} g`;
  $('s-range').textContent = `range ${t.g_saved_low.toFixed(0)}–${t.g_saved_high.toFixed(0)} g`;
  $('s-pct').textContent = `${t.pct_saved.toFixed(0)}%`;
  $('s-delay').textContent = `${t.urgent_delay_minutes.toFixed(0)} min`;
  $('events').innerHTML = d.events.length
    ? d.events.map((e) =>
        `<div>${hhmm(e.created_at)} <b>${e.kind}</b> ${e.job_name || ''} ${e.detail || ''}</div>`
      ).join('')
    : '<div>no events yet</div>';
  $('badge').src = `/badge.svg?t=${Date.now()}`;
}

async function loadTrainer() {
  const t = await (await fetch('/api/trainer')).json();
  const status = t.status || 'idle';
  const el = $('tstatus');
  el.textContent = status;
  el.className = 'pill ' + (status === 'paused' ? 'deadline'
    : status === 'running' ? 'flexible' : 'urgent');
  if (t.total_epochs) {
    $('tepoch').textContent =
      `epoch ${t.epoch || 0}/${t.total_epochs}`
      + (t.loss != null ? ` · loss ${Number(t.loss).toFixed(4)}` : '')
      + (t.current_g != null ? ` · grid ${Number(t.current_g).toFixed(0)} g/kWh` : '')
      + (t.pauses ? ` · ${t.pauses} pause(s)` : '');
    $('tbar').style.width = `${Math.round(100 * (t.epoch || 0) / t.total_epochs)}%`;
  } else {
    $('tepoch').textContent = 'no run yet — start with: greenshift train --epochs 30';
  }
}

$('spike').onclick = async () => {
  const btn = $('spike');
  btn.disabled = true;
  const r = await fetch('/api/spike', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ minutes: 0.75, g_per_kwh: 600 })
  });
  const d = await r.json();
  $('spikenote').textContent = d.note;
  setTimeout(() => { btn.disabled = false; }, 2000);
  refresh();
};

$('refresh').onclick = () => refresh();

async function refresh() {
  // Settled, not all: one failing endpoint must not blank the whole page.
  await Promise.allSettled([loadForecast(), loadJobs(), loadLedger(), loadTrainer()]);
}

refresh();
setInterval(() => {
  Promise.allSettled([loadForecast(), loadLedger(), loadTrainer()]);
}, 5000);
