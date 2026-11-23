import { api, el, formatNumber, formatPct, setupSession, UNITS } from "./common.js";

const dashboardId = window.location.pathname.split("/").filter(Boolean).pop();
const state = { data: null, unit: "auto", charts: {} };

const PL_ROWS = ["revenue", "cost_of_sales", "gross_profit", "operating_income", "net_income"];
const BS_ROWS = ["total_assets", "total_liabilities", "total_equity", "current_assets", "current_liabilities", "cash"];

function valueOf(item, year) {
  if (!item) return null;
  const v = item.values[String(year)];
  return v === undefined ? null : v;
}

function resolvedUnit() {
  if (state.unit !== "auto") return state.unit;
  const items = state.data.items;
  const max = Math.max(0, ...Object.values(items).flatMap((it) => Object.values(it.values).map(Math.abs)));
  if (max >= 1e11) return "millions";
  if (max >= 1e10) return "thousands";
  return "actual";
}

function cagr(first, last, steps) {
  if (first === null || last === null || steps < 1 || first <= 0 || last <= 0) return null;
  return Math.pow(last / first, 1 / steps) - 1;
}

// Draws the value above each bar, like the reference dashboard.
const barLabels = {
  id: "barLabels",
  afterDatasetsDraw(chart) {
    const { ctx } = chart;
    const unit = chart.options.plugins.barLabels.unit;
    ctx.save();
    ctx.font = "bold 11px Segoe UI, Arial, sans-serif";
    ctx.fillStyle = "#ffffff";
    ctx.textAlign = "center";
    chart.getDatasetMeta(0).data.forEach((bar, i) => {
      const raw = chart.data.datasets[0].data[i];
      if (raw === null || raw === undefined) return;
      const y = raw >= 0 ? bar.y - 6 : bar.y + 14;
      ctx.fillText(formatNumber(raw * UNITS[unit].div, unit), bar.x, y);
    });
    ctx.restore();
  },
};

function renderChart(key, canvasId, hintId, unit) {
  const { periods, items } = state.data;
  const item = items[key];
  const canvas = document.getElementById(canvasId);
  const wrap = canvas.parentElement;
  if (state.charts[key]) { state.charts[key].destroy(); delete state.charts[key]; }
  wrap.querySelector(".empty")?.remove();
  const points = periods.map((p) => ({ label: p.label, value: valueOf(item, p.year) })).filter((p) => p.value !== null);
  const hint = document.getElementById(hintId);
  hint.textContent = item && item.derived ? "derived" : "";
  if (!points.length) {
    canvas.hidden = true;
    wrap.append(el("div", { class: "empty" }, "Not reported in this document"));
    return;
  }
  canvas.hidden = false;
  const div = UNITS[unit].div;
  const revenue = items.revenue;
  state.charts[key] = new Chart(canvas, {
    type: "bar",
    data: {
      labels: points.map((p) => p.label),
      datasets: [{
        label: key === "revenue" ? "Financial Spreading - Sales" : "Financial Spreading - Gross Margin",
        data: points.map((p) => p.value / div),
        backgroundColor: "#1e88e5",
        borderColor: "#9fd0ff",
        borderWidth: 1,
        maxBarThickness: 90,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      layout: { padding: { top: 22 } },
      plugins: {
        legend: { display: false },
        barLabels: { unit },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const lines = [`${formatNumber(ctx.raw * div, unit)} ${state.data.metadata.currency || ""}`.trim()];
              if (key === "gross_profit") {
                const period = periods.find((p) => p.label === ctx.label);
                const rev = valueOf(revenue, period.year);
                if (rev) lines.push(`Margin: ${((ctx.raw * div / rev) * 100).toFixed(1)}% of sales`);
              }
              return lines;
            },
          },
        },
      },
      scales: {
        x: { ticks: { color: "#e6e8eb", font: { weight: "bold" } }, grid: { display: false } },
        y: {
          beginAtZero: true,
          ticks: { color: "#e6e8eb", callback: (v) => formatNumber(v * div, unit) },
          grid: { color: "rgba(255,255,255,0.08)" },
        },
      },
    },
    plugins: [barLabels],
  });
}

function renderSnapshot() {
  const m = state.data.metadata;
  const rows = [
    ["Full Legal Name", m.full_legal_name],
    ["Company Name From Source", m.company_name_from_source],
    ["RCT ID", m.rct_id],
    ["Data Source", m.data_source],
    ["Accounting Type", m.accounting_type],
    ["Confidential", m.confidential],
    ["State Jurisdiction Of Incorporation", m.jurisdiction],
    ["Financial Year End Date", m.financial_year_end],
    ["Reporting Currency", m.currency || "Not stated"],
    ["Reported In", m.reported_units],
    ["Periods Spread", state.data.periods.map((p) => p.label).join(", ")],
  ];
  document.getElementById("snapshot").replaceChildren(
    ...rows.map(([k, v]) => el("div", { class: "kv" }, el("div", { class: "k" }, k), el("div", { class: "v" }, v ?? "–")))
  );
}

function pctCell(v) {
  if (v === null || !Number.isFinite(v)) return el("td", { class: "na" }, "n/a");
  return el("td", { class: v >= 0 ? "up" : "down" }, `${v >= 0 ? "▲" : "▼"} ${formatPct(v, 1)}`);
}

function renderHighlights(unit) {
  const { periods, items } = state.data;
  const table = document.getElementById("highlights");
  const head = el("tr", {}, el("th", {}, ""), ...periods.map((p) => el("th", {}, p.label)), el("th", {}, "CAGR"));
  const body = [];
  const colspan = periods.length + 2;

  const addSection = (title, keys, isPL) => {
    const present = keys.filter((k) => items[k]);
    if (!present.length) return;
    body.push(el("tr", { class: "section" }, el("td", { colspan }, title)));
    for (const key of present) {
      const item = items[key];
      const vals = periods.map((p) => valueOf(item, p.year));
      const known = vals.map((v, i) => [v, i]).filter(([v]) => v !== null);
      const growth = known.length >= 2
        ? cagr(known[0][0], known[known.length - 1][0], known[known.length - 1][1] - known[0][1])
        : null;
      const subRows = [];
      const yoy = vals.map((v, i) => (i > 0 && v !== null && vals[i - 1] ? (v - vals[i - 1]) / Math.abs(vals[i - 1]) : null));
      subRows.push(el("tr", { class: "sub", hidden: true }, el("td", {}, "YoY growth"),
        ...yoy.map((g) => el("td", {}, g === null ? "–" : formatPct(g, 1))), el("td", {}, "")));
      if (isPL && key !== "revenue" && items.revenue) {
        subRows.push(el("tr", { class: "sub", hidden: true }, el("td", {}, "% of Sales"),
          ...periods.map((p, i) => {
            const rev = valueOf(items.revenue, p.year);
            return el("td", {}, rev && vals[i] !== null ? `${((vals[i] / rev) * 100).toFixed(1)}%` : "–");
          }), el("td", {}, "")));
      }
      const src = item.source;
      subRows.push(el("tr", { class: "sub", hidden: true }, el("td", { colspan },
        item.derived ? src.label : `Source: page ${src.page}, "${src.label}" (${src.confidence} confidence)`)));
      const toggle = el("span", { class: "toggle" }, "+");
      const flip = () => {
        const open = toggle.textContent === "+";
        toggle.textContent = open ? "−" : "+";
        subRows.forEach((r) => { r.hidden = !open; });
      };
      body.push(el("tr", { class: "main" },
        el("td", {}, toggle, " ", el("span", { class: "label", onclick: flip }, item.name),
          item.derived ? el("span", { class: "derived" }, "derived") : null),
        ...vals.map((v) => el("td", {}, formatNumber(v, unit))),
        pctCell(growth)));
      toggle.addEventListener("click", flip);
      body.push(...subRows);
    }
  };
  addSection("Profit & Loss", PL_ROWS, true);
  addSection("Balance Sheet", BS_ROWS, false);
  table.replaceChildren(el("thead", {}, head), el("tbody", {}, body));
  const m = state.data.metadata;
  document.getElementById("units-hint").textContent =
    `${m.currency || ""} ${unit === "actual" ? "" : `in ${unit}`}`.trim();
}

function renderSpreading(unit) {
  const { periods, items, statements } = state.data;
  const head = (extra) => el("thead", {}, el("tr", {}, el("th", {}, "Line item"),
    ...periods.map((p) => el("th", {}, p.label)), ...extra.map((x) => el("th", {}, x))));
  const order = [...PL_ROWS, ...BS_ROWS].filter((k) => items[k]);
  document.getElementById("items-table").replaceChildren(
    head(["Source", "Confidence"]),
    el("tbody", {}, order.map((k) => {
      const it = items[k];
      return el("tr", {},
        el("td", {}, it.name),
        ...periods.map((p) => el("td", {}, formatNumber(valueOf(it, p.year), unit))),
        el("td", {}, it.derived ? it.source.label : `p.${it.source.page}: ${it.source.label}`),
        el("td", {}, el("span", { class: `badge ${it.source.confidence}` }, it.source.confidence)));
    })));
  const fill = (id, rows) => {
    const table = document.getElementById(id);
    if (!rows || !rows.length) {
      table.replaceChildren(el("tbody", {}, el("tr", {}, el("td", { class: "na" }, "Statement not located"))));
      return;
    }
    table.replaceChildren(head(["Page"]), el("tbody", {}, rows.map((r) =>
      el("tr", {}, el("td", {}, r.label),
        ...periods.map((p) => el("td", {}, formatNumber(r.values[String(p.year)] ?? null, unit))),
        el("td", {}, String(r.page))))));
  };
  fill("is-table", statements.income_statement);
  fill("bs-table", statements.balance_sheet);
}

function renderSource() {
  const d = state.data;
  const rows = [];
  if (d.url) {
    rows.push(el("div", { class: "kv" }, el("div", { class: "k" }, "Report URL"),
      el("div", { class: "v" }, /^https?:\/\//i.test(d.url)
        ? el("a", { href: d.url, target: "_blank", rel: "noopener noreferrer" }, d.url)
        : d.url)));
  }
  if (d.source_file) {
    rows.push(el("div", { class: "kv" }, el("div", { class: "k" }, "Uploaded file"), el("div", { class: "v" }, d.source_file)));
  }
  document.getElementById("source-body").replaceChildren(
    ...rows,
    el("div", { class: "kv" }, el("div", { class: "k" }, "Document type"), el("div", { class: "v" }, d.document_type.toUpperCase())),
    el("div", { class: "kv" }, el("div", { class: "k" }, "Pages read"), el("div", { class: "v" }, String(d.metadata.pages))),
    el("div", { class: "kv" }, el("div", { class: "k" }, "Spread on"), el("div", { class: "v" }, d.created_at)),
  );
}

function renderAll() {
  const unit = resolvedUnit();
  renderSnapshot();
  renderChart("revenue", "sales-chart", "sales-hint", unit);
  renderChart("gross_profit", "gm-chart", "gm-hint", unit);
  renderHighlights(unit);
  renderSpreading(unit);
  renderSource();
}

function setupTabs() {
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
      for (const name of ["overview", "spreading", "source"]) {
        document.getElementById(`tab-${name}`).hidden = name !== tab.dataset.tab;
      }
      document.getElementById("view-title").textContent = tab.textContent.toUpperCase();
    });
  });
}

async function setupCompanySelect() {
  const select = document.getElementById("company-select");
  const list = await api("/api/dashboards").catch(() => []);
  select.replaceChildren(...list.map((d) =>
    el("option", { value: d.id, selected: d.id === dashboardId }, `${d.company_name} (${d.periods.at(-1) || "–"})`)));
  select.addEventListener("change", () => { window.location.href = `/dashboard/${select.value}`; });
}

async function main() {
  setupSession();
  setupTabs();
  try {
    state.data = await api(`/api/dashboards/${dashboardId}`);
  } catch (err) {
    document.getElementById("company-title").textContent = "Dashboard not found";
    document.getElementById("tab-overview").replaceChildren(el("div", { class: "empty" }, err.message));
    return;
  }
  const m = state.data.metadata;
  document.getElementById("company-title").textContent = `${m.full_legal_name} (${m.rct_id})`;
  document.title = `${state.data.company_name} · Overview`;
  document.getElementById("currency-badge").textContent = m.currency || "N/A";
  document.getElementById("csv-link").href = `/api/dashboards/${dashboardId}/csv`;
  document.getElementById("unit-select").addEventListener("change", (e) => {
    state.unit = e.target.value;
    renderAll();
  });
  renderAll();
  setupCompanySelect();
}

main();
