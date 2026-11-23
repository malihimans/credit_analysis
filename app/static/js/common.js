// Shared helpers for building DOM safely (scraped text is never injected as HTML).
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

export async function api(path, options = {}) {
  // FormData bodies need the browser to set the multipart boundary itself.
  const headers = typeof options.body === "string" ? { "Content-Type": "application/json" } : {};
  const res = await fetch(path, { headers, ...options });
  let body = null;
  try { body = await res.json(); } catch { /* non-JSON response */ }
  if (!res.ok) {
    const detail = body && body.detail;
    let msg = detail;
    if (Array.isArray(detail)) msg = detail.map((d) => d.msg).join("; ");
    else if (detail && typeof detail === "object") msg = detail.message;
    const err = new Error(msg || `Request failed (HTTP ${res.status})`);
    err.code = detail && detail.code;
    err.status = res.status;
    throw err;
  }
  return body;
}

export const UNITS = {
  actual: { div: 1, suffix: "" },
  thousands: { div: 1e3, suffix: "K" },
  millions: { div: 1e6, suffix: "M" },
  billions: { div: 1e9, suffix: "B" },
};

export function formatNumber(value, unit = "actual", digits = 1) {
  if (value === null || value === undefined || Number.isNaN(value)) return "–";
  const v = value / UNITS[unit].div;
  return v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function formatPct(v, digits = 0) {
  if (v === null || v === undefined || !Number.isFinite(v)) return "n/a";
  const s = (v * 100).toFixed(digits);
  return `${v > 0 ? "+" : ""}${s}%`;
}
