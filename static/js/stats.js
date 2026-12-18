// stats.js — Statistics tab: KPIs + Chart.js visuals on the dark theme.
import { api } from "./api.js";

let root = null;
let range = "30d";
let charts = [];
let unmounted = false;

const COLORS = {
  gold:     "#C9962B",
  danger:   "#B3472B",
  ok:       "#3A7D5C",
  ice:      "#4FA3C7",
  slate:    "#5B6478",
  text:     "#E2E8F0",
  grid:     "rgba(255,255,255,0.06)",
  panel:    "#121C33",
};

const COMMON_OPTS = {
  responsive: true,
  maintainAspectRatio: false,
  plugins: {
    legend: { labels: { color: COLORS.text, font: { family: "Inter", size: 11 } } },
    tooltip: {
      backgroundColor: "#0B1220",
      borderColor: COLORS.gold,
      borderWidth: 1,
      titleColor: COLORS.text,
      bodyColor: COLORS.text,
      titleFont: { family: "JetBrains Mono" },
      bodyFont: { family: "JetBrains Mono" },
    },
  },
  scales: {
    x: { ticks: { color: COLORS.slate, font: { family: "JetBrains Mono", size: 10 } },
         grid: { color: COLORS.grid } },
    y: { ticks: { color: COLORS.slate, font: { family: "JetBrains Mono", size: 10 } },
         grid: { color: COLORS.grid } },
  },
};

export async function mountStats(el) {
  root = el;
  unmounted = false;

  el.innerHTML = `
    <div class="flex flex-wrap items-center gap-3 mb-5">
      <h2 class="text-sm uppercase tracking-wider text-gold font-semibold">Statistics</h2>
      <div class="flex-1"></div>
      <div id="rangePicker" class="flex rounded-lg overflow-hidden border border-white/10">
        ${["7d","30d","90d","all"].map(r => `
          <button data-range="${r}"
                  class="px-3 py-2 text-xs min-h-[40px]
                         ${r === range ? "bg-gold text-ink font-semibold" : "bg-white/5 hover:bg-white/10 text-slate-300"}">
            ${r}
          </button>`).join("")}
      </div>
    </div>

    <div id="kpis" class="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-8 gap-3 mb-6"></div>

    <div class="grid grid-cols-1 lg:grid-cols-2 gap-5">
      <div class="bg-panel border border-white/5 rounded-2xl p-4">
        <h3 class="text-xs uppercase tracking-wider text-gold font-semibold mb-3">Reports by channel</h3>
        <div class="h-56"><canvas id="ch-channel"></canvas></div>
      </div>
      <div class="bg-panel border border-white/5 rounded-2xl p-4">
        <h3 class="text-xs uppercase tracking-wider text-gold font-semibold mb-3">Cases per week</h3>
        <div class="h-56"><canvas id="ch-cases"></canvas></div>
      </div>
      <div class="bg-panel border border-white/5 rounded-2xl p-4">
        <h3 class="text-xs uppercase tracking-wider text-gold font-semibold mb-3">Disputed vs secured per week</h3>
        <div class="h-56"><canvas id="ch-amounts"></canvas></div>
      </div>
      <div class="bg-panel border border-white/5 rounded-2xl p-4">
        <h3 class="text-xs uppercase tracking-wider text-gold font-semibold mb-3">Risk distribution</h3>
        <div class="h-56"><canvas id="ch-risk"></canvas></div>
      </div>
      <div class="bg-panel border border-white/5 rounded-2xl p-4">
        <h3 class="text-xs uppercase tracking-wider text-gold font-semibold mb-3">Detection-rule hits</h3>
        <div class="h-56"><canvas id="ch-rules"></canvas></div>
      </div>
      <div class="bg-panel border border-white/5 rounded-2xl p-4">
        <h3 class="text-xs uppercase tracking-wider text-gold font-semibold mb-3">Cases by branch</h3>
        <div class="h-56"><canvas id="ch-branch"></canvas></div>
      </div>
      <div class="bg-panel border border-white/5 rounded-2xl p-4 lg:col-span-2">
        <h3 class="text-xs uppercase tracking-wider text-gold font-semibold mb-3">Median time to first freeze (minutes)</h3>
        <div class="h-56"><canvas id="ch-ftf"></canvas></div>
      </div>
    </div>

    <p class="text-[11px] text-slate-500 mt-4">Includes simulated historical data.</p>
  `;

  el.querySelectorAll("[data-range]").forEach(b => b.addEventListener("click", () => {
    range = b.dataset.range;
    el.querySelectorAll("[data-range]").forEach(x => {
      const on = x.dataset.range === range;
      x.className = `px-3 py-2 text-xs min-h-[40px] ${on ? "bg-gold text-ink font-semibold" : "bg-white/5 hover:bg-white/10 text-slate-300"}`;
    });
    load();
  }));

  await load();
}

export function unmountStats() {
  unmounted = true;
  charts.forEach(c => c.destroy());
  charts = [];
  root = null;
}

async function load() {
  const data = await api(`/api/stats?range=${range}`);
  if (unmounted || !data) return;
  renderKpis(data.kpis);
  renderCharts(data);
}

function renderKpis(k) {
  const el = document.getElementById("kpis");
  const tiles = [
    ["Cases",         k.total_cases,                         ""],
    ["USSD reports",  k.ussd_reports ?? 0,                    "text-ice"],
    ["Branch reports",k.branch_reports ?? 0,                  "text-amber"],
    ["Disputed",      "GHS " + fmt(k.total_disputed),         ""],
    ["Secured",       "GHS " + fmt(k.total_secured),          "text-ok"],
    ["Secured rate",  k.secured_rate + "%",                   "text-gold"],
    ["Median to 1st freeze", k.median_minutes_to_first_freeze == null ? "—" : k.median_minutes_to_first_freeze + "m", ""],
    ["FP suppressed", k.false_positives_suppressed,           "text-ok"],
  ];
  el.innerHTML = tiles.map(([label, val, cls]) => `
    <div class="bg-panel border border-white/5 rounded-2xl p-3">
      <div class="text-[10px] uppercase tracking-wider text-slate-500">${label}</div>
      <div class="mt-1 font-mono text-base ${cls || "text-slate-100"}">${val}</div>
    </div>
  `).join("");
}

function renderCharts(d) {
  charts.forEach(c => c.destroy());
  charts = [];

  // reports by channel (doughnut)
  const ch = d.reports_by_channel || { staff: 0, ussd: 0, branch: 0 };
  charts.push(new Chart(document.getElementById("ch-channel"), {
    type: "doughnut",
    data: {
      labels: ["Staff", "USSD", "Branch"],
      datasets: [{
        data: [ch.staff || 0, ch.ussd || 0, ch.branch || 0],
        backgroundColor: [COLORS.gold, COLORS.ice, "#C9962B"],
        borderColor: COLORS.panel, borderWidth: 2,
      }],
    },
    options: { ...COMMON_OPTS, cutout: "60%" },
  }));

  charts.push(new Chart(document.getElementById("ch-cases"), {
    type: "bar",
    data: {
      labels: d.cases_per_week.map(w => w.week_start.slice(5)),
      datasets: [{ label: "Cases", data: d.cases_per_week.map(w => w.count),
        backgroundColor: COLORS.gold, borderRadius: 4 }],
    },
    options: COMMON_OPTS,
  }));

  charts.push(new Chart(document.getElementById("ch-amounts"), {
    type: "bar",
    data: {
      labels: d.amounts_per_week.map(w => w.week_start.slice(5)),
      datasets: [
        { label: "Disputed", data: d.amounts_per_week.map(w => w.disputed),
          backgroundColor: COLORS.danger, borderRadius: 4 },
        { label: "Secured",  data: d.amounts_per_week.map(w => w.secured),
          backgroundColor: COLORS.ok, borderRadius: 4 },
      ],
    },
    options: COMMON_OPTS,
  }));

  charts.push(new Chart(document.getElementById("ch-risk"), {
    type: "doughnut",
    data: {
      labels: ["HIGH", "MEDIUM", "SUPPRESSED"],
      datasets: [{
        data: [d.risk_distribution.high, d.risk_distribution.medium, d.risk_distribution.suppressed],
        backgroundColor: [COLORS.danger, COLORS.gold, COLORS.ok],
        borderColor: COLORS.panel, borderWidth: 2,
      }],
    },
    options: { ...COMMON_OPTS, cutout: "60%" },
  }));

  charts.push(new Chart(document.getElementById("ch-rules"), {
    type: "bar",
    data: {
      labels: ["Rapid cash-out", "Repeat mule", "New account", "FP suppressed"],
      datasets: [{
        data: [d.rule_hits.rapid_cash_out, d.rule_hits.repeat_mule,
               d.rule_hits.new_account, d.rule_hits.suppressed_false_positives],
        backgroundColor: [COLORS.danger, COLORS.danger, COLORS.gold, COLORS.ok],
        borderRadius: 4,
      }],
    },
    options: { ...COMMON_OPTS, indexAxis: "y",
      plugins: { ...COMMON_OPTS.plugins, legend: { display: false } } },
  }));

  charts.push(new Chart(document.getElementById("ch-branch"), {
    type: "bar",
    data: {
      labels: d.by_branch.map(b => b.branch_name || b.branch_code),
      datasets: [{ label: "Cases", data: d.by_branch.map(b => b.cases),
        backgroundColor: COLORS.ice, borderRadius: 4 }],
    },
    options: COMMON_OPTS,
  }));

  charts.push(new Chart(document.getElementById("ch-ftf"), {
    type: "line",
    data: {
      labels: d.time_to_first_freeze.map(w => w.week_start.slice(5)),
      datasets: [{
        label: "Median minutes",
        data: d.time_to_first_freeze.map(w => w.median_minutes),
        borderColor: COLORS.gold,
        backgroundColor: "rgba(201,150,43,0.15)",
        fill: true, tension: 0.3, pointBackgroundColor: COLORS.gold,
      }],
    },
    options: COMMON_OPTS,
  }));
}

function fmt(n) { return Number(n || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
