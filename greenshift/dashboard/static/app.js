/* GreenShift dashboard: polls the JSON API every 5s and repaints in place. */
'use strict';

const $ = (id) => document.getElementById(id);
const d2 = (n) => String(n).padStart(2, '0');
/* Everything on this page is UTC, like the CLI, the ledger and the cron the PR
   bot rewrites. Rendering local time under a "UTC" label was the old bug. */
const hhmm = (iso) => {
  const d = new Date(iso);
  return `${d2(d.getUTCHours())}:${d2(d.getUTCMinutes())}`;
};
const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

/* One scale for the whole page: clean / mixed / dirty. */
const colourClass = (g) => (g < 150 ? 'g' : g < 300 ? 'a' : 'r');
const colourHex = (g) => (g < 150 ? '#38d39f' : g < 300 ? '#f5b945' : '#f2615a');

let chart = null;

/* Background decoration drawn under the line: the chosen window and a faint
   divider at each midnight, so a 48-hour axis still reads as two days. */
const chartDecor = {
  id: 'chartDecor',
  beforeDatasetsDraw(c, _args, opts) {
    const x = c.scales.x, area = c.chartArea, ctx = c.ctx;
    if (!x || !area) return;
    ctx.save();

    const days = (opts && opts.dayBreaks) || [];
    ctx.strokeStyle = 'rgba(147,161,189,0.28)';
    ctx.setLineDash([4, 4]);
    ctx.lineWidth = 1;
    for (const i of days) {
      const px = x.getPixelForValue(i);
      if (!isFinite(px)) continue;
      ctx.beginPath();
      ctx.moveTo(px, area.top);
      ctx.lineTo(px, area.bottom);
      ctx.stroke();
    }
    ctx.setLineDash([]);

    const band = opts && opts.band;
    if (band && band.from != null && band.to != null) {
      const x1 = x.getPixelForValue(band.from), x2 = x.getPixelForValue(band.to);
      if (isFinite(x1) && isFinite(x2)) {
        const left = Math.min(x1, x2), w = Math.max(3, Math.abs(x2 - x1));
        ctx.fillStyle = 'rgba(56,211,159,0.16)';
        ctx.fillRect(left, area.top, w, area.bottom - area.top);
        ctx.strokeStyle = 'rgba(56,211,159,0.55)';
        ctx.setLineDash([3, 3]);
        ctx.strokeRect(left + .5, area.top + .5, w - 1, area.bottom - area.top - 1);
        ctx.setLineDash([]);
      }
    }
    ctx.restore();
  }
};

/* Vertical gradient under the line, rebuilt whenever the plot area changes. */
function fillGradient(c) {
  const { ctx, chartArea } = c;
  if (!chartArea) return 'rgba(94,168,255,0.10)';
  const grad = ctx.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
  grad.addColorStop(0, 'rgba(94,168,255,0.26)');
  grad.addColorStop(1, 'rgba(94,168,255,0.01)');
  return grad;
}

function drawChart(data) {
  const pts = data.points || [];
  if (!pts.length) { $('winnote').textContent = 'No forecast available.'; return; }

  const labels = pts.map((p) => {
    const d = new Date(p.start);
    return d.getUTCHours() === 0 && d.getUTCMinutes() === 0
      ? `${DAYS[d.getUTCDay()]} 00:00` : hhmm(p.start);
  });
  const values = pts.map((p) => p.g_per_kwh);

  // Indices where a new UTC day starts -- used for the dashed dividers.
  const dayBreaks = [];
  pts.forEach((p, i) => {
    if (i === 0) return;
    if (new Date(p.start).getUTCDate() !== new Date(pts[i - 1].start).getUTCDate()) {
      dayBreaks.push(i);
    }
  });

  // The shaded band: first slot of the chosen window to the first slot past it.
  const bw = data.best_window || {};
  let from = null, to = null;
  if (bw.start) {
    from = pts.findIndex((p) => p.start === bw.start);
    if (from < 0) {
      const startMs = new Date(bw.start).getTime();
      from = pts.findIndex((p) => new Date(p.start).getTime() >= startMs);
    }
    const endMs = new Date(bw.end).getTime();
    to = pts.findIndex((p) => new Date(p.start).getTime() >= endMs);
    if (from < 0) { from = null; to = null; }
    else if (to < 0) to = pts.length - 1;
  }

  const dataset = {
    label: 'gCO₂/kWh',
    data: values,
    borderColor: '#5ea8ff',
    borderWidth: 2,
    pointRadius: 0,
    pointHoverRadius: 4,
    pointHoverBackgroundColor: '#e8edf6',
    tension: 0.35,
    fill: true,
    backgroundColor: (c) => fillGradient(c.chart),
    // Colour each span by how dirty the grid is there: the chart then says
    // "when is it clean" at a glance, which is the whole point of the page.
    segment: {
      borderColor: (c) => colourHex((c.p0.parsed.y + c.p1.parsed.y) / 2)
    }
  };

  if (!chart) {
    chart = new Chart($('chart'), {
      type: 'line',
      data: { labels, datasets: [dataset] },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        resizeDelay: 100,
        animation: false,
        interaction: { intersect: false, mode: 'index' },
        layout: { padding: { top: 4, right: 4 } },
        plugins: {
          legend: { display: false },
          chartDecor: { band: { from, to }, dayBreaks },
          tooltip: {
            displayColors: false,
            callbacks: {
              title: (items) => items[0].label,
              label: (c) => `${c.parsed.y.toFixed(0)} gCO₂/kWh`
            }
          }
        },
        scales: {
          x: {
            grid: { color: 'rgba(36,48,73,0.7)', drawTicks: false },
            ticks: {
              color: '#93a1bd', font: { size: 10 }, autoSkip: true,
              maxTicksLimit: 12, maxRotation: 0, minRotation: 0, padding: 6
            }
          },
          y: {
            grace: '8%',
            grid: { color: 'rgba(36,48,73,0.7)', drawTicks: false },
            ticks: { color: '#93a1bd', font: { size: 10 }, padding: 6, maxTicksLimit: 6 },
            title: { display: true, text: 'gCO₂/kWh', color: '#93a1bd', font: { size: 10 } }
          }
        }
      },
      plugins: [chartDecor]
    });
  } else {
    chart.data.labels = labels;
    chart.data.datasets[0] = dataset;
    chart.options.plugins.chartDecor = { band: { from, to }, dayBreaks };
    chart.update('none');
  }

  $('winnote').textContent = bw.start
    ? `Cleanest ${bw.duration_minutes}-minute window: ${hhmm(bw.start)}–${hhmm(bw.end)} UTC`
      + ` at ~${bw.avg_g_per_kwh} gCO₂/kWh · ${pts.length} forecast slots`
      + ` from ${data.source} (${data.signal_type} signal).`
    : 'No complete window in the forecast horizon.';
}

async function loadForecast() {
  const d = await (await fetch('/api/forecast')).json();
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
  const decided = d.jobs.filter((j) => j.decision).length;
  $('jobcount').textContent = `${d.jobs.length} jobs · ${decided} decided` +
    (d.jobs.length > 6 ? ' · scroll for more' : '');
  $('jobs').innerHTML = d.jobs.map((j) => {
    const dec = j.decision;
    let verdict = '<span class="reason">not decided</span>';
    let saving = '—';
    let why = '<span class="reason">press Decide</span>';
    if (dec) {
      verdict = dec.run_now
        ? '<span class="pill flexible">run now</span>'
        : `<b>${hhmm(dec.start_at)} UTC</b>`;
      saving = dec.run_now ? '0%' : `<span class="g">−${dec.saving_pct}%</span>`;
      why = `<span class="reason" title="${dec.reason}">${dec.reason}</span>`;
    }
    return `<tr>
      <td><b>${j.name}</b></td>
      <td><span class="pill ${j.urgency}">${j.urgency}</span></td>
      <td class="reason">${j.deadline ? hhmm(j.deadline) + ' UTC' : '—'}</td>
      <td>${verdict}</td><td>${saving}</td><td class="why">${why}</td>
      <td style="white-space:nowrap">
        ${dec ? `<button class="ghost tiny" data-undo="${j.name}">Undo</button> ` : ''}
        <button class="ghost tiny" data-job="${j.name}">Decide</button></td>
    </tr>`;
  }).join('');

  document.querySelectorAll('#jobs button[data-undo]').forEach((b) => {
    b.onclick = async () => {
      b.disabled = true;
      await fetch(`/api/undecide/${encodeURIComponent(b.dataset.undo)}`, { method: 'POST' });
      await Promise.all([loadJobs(), loadLedger()]);
    };
  });

  document.querySelectorAll('#jobs button[data-job]').forEach((b) => {
    b.onclick = async () => {
      b.disabled = true; b.textContent = '…';
      await fetch(`/api/decide/${encodeURIComponent(b.dataset.job)}`, { method: 'POST' });
      await Promise.all([loadJobs(), loadLedger()]);
    };
  });
}

// Grams below 1 kg, kilograms above, so big training jobs stay readable.
const fmtG = (g) => (g >= 1000 ? `${(g / 1000).toFixed(2)} kg`
  : `${g.toFixed(g < 10 ? 1 : 0)} g`);

const pct = (v) => (v >= 0.5 ? `−${v.toFixed(0)}%` : '0%');

async function loadLedger() {
  const d = await (await fetch('/api/ledger')).json();
  const t = d.totals, p = d.planned;

  // Planned: updates the moment a job is decided.
  $('p-jobs').textContent = p.jobs;
  $('p-split').textContent = p.jobs
    ? `${p.shifted} shifted · ${p.run_now} run now` : 'press Decide';
  $('p-saved').textContent = fmtG(p.g_saved);
  $('p-sub').textContent = p.jobs
    ? `${pct(p.pct_saved)} · range ${fmtG(p.g_saved_low)}–${fmtG(p.g_saved_high)}`
    : '—';

  // Verified: completed runs only.
  $('s-saved').textContent = fmtG(t.g_saved);
  $('s-sub').textContent =
    `${t.runs} completed run${t.runs === 1 ? '' : 's'} · ${pct(t.pct_saved)}`;
  $('s-delay').textContent = `${t.urgent_delay_minutes.toFixed(0)} min`;

  // Run-now vs scheduled, as two bars. Scaled to the larger of the two so the
  // comparison is honest even when GreenShift came out behind.
  const base = p.g_baseline || 0, act = p.g_planned || 0;
  const max = Math.max(base, act);
  $('cmp-base').style.width = max > 0 ? `${(base / max) * 100}%` : '0%';
  $('cmp-act').style.width = max > 0 ? `${(act / max) * 100}%` : '0%';
  $('cmp-base-v').textContent = `~${fmtG(base)}`;
  $('cmp-act-v').textContent = `~${fmtG(act)}`;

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
  $('spikenote').textContent = (await r.json()).note;
  setTimeout(() => { btn.disabled = false; }, 2000);
  refresh();
};

$('refresh').onclick = () => refresh();

$('undecideall').onclick = async () => {
  const btn = $('undecideall');
  btn.disabled = true;
  await fetch('/api/undecide', { method: 'POST' });
  btn.disabled = false;
  await Promise.all([loadJobs(), loadLedger()]);
};

// Decide every job in one go, one after another so the ledger order is stable.
$('decideall').onclick = async () => {
  const btn = $('decideall');
  btn.disabled = true;
  const { jobs } = await (await fetch('/api/jobs')).json();
  for (const [i, j] of jobs.entries()) {
    btn.textContent = `Deciding ${i + 1}/${jobs.length}…`;
    await fetch(`/api/decide/${encodeURIComponent(j.name)}`, { method: 'POST' });
  }
  btn.textContent = 'Decide all';
  btn.disabled = false;
  await Promise.all([loadJobs(), loadLedger()]);
};

async function refresh() {
  // Settled, not all: one failing endpoint must not blank the whole page.
  await Promise.allSettled([loadForecast(), loadJobs(), loadLedger(), loadTrainer()]);
}

refresh();
setInterval(() => {
  Promise.allSettled([loadForecast(), loadLedger(), loadTrainer()]);
}, 5000);
