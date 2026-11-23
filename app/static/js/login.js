import { api, el } from "./common.js";

const form = document.getElementById("login-form");
const statusEl = document.getElementById("login-status");
const submit = document.getElementById("login-submit");

// Only same-site paths are accepted, so the login page cannot be used as an open redirect.
function nextPath() {
  const next = new URLSearchParams(window.location.search).get("next") || "/";
  return next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/\\") ? next : "/";
}

function setStatus(text, { error = false, busy = false } = {}) {
  statusEl.className = "status" + (error ? " error" : "");
  statusEl.replaceChildren(...(busy ? [el("span", { class: "spinner" })] : []), text);
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const username = document.getElementById("username").value.trim();
  const password = document.getElementById("password").value;
  if (!username || !password) return;
  submit.disabled = true;
  setStatus("Signing in…", { busy: true });
  try {
    await api("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
    window.location.href = nextPath();
  } catch (err) {
    setStatus(err.message, { error: true });
    submit.disabled = false;
    document.getElementById("password").select();
  }
});
