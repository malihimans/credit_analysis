import { api, el, setupSession } from "./common.js";

const form = document.getElementById("spread-form");
const statusEl = document.getElementById("status");
const submit = document.getElementById("submit");
const listEl = document.getElementById("dashboards");
const uploadBox = document.getElementById("upload-box");
const uploadNote = document.getElementById("upload-note");
const uploadStatus = document.getElementById("upload-status");
const uploadSubmit = document.getElementById("upload-submit");
const fileInput = document.getElementById("file");
const companyInput = document.getElementById("company");
const urlInput = document.getElementById("url");

function setStatus(target, text, { error = false, busy = false } = {}) {
  target.className = "status" + (error ? " error" : "");
  target.replaceChildren(...(busy ? [el("span", { class: "spinner" })] : []), text);
}

const FALLBACK_HINTS = {
  download_failed: "The report could not be downloaded automatically.",
  no_data: "No financial statements were found at that link. It may point to a web page rather than the report itself.",
  unreadable: "The downloaded file could not be read.",
};

function showUpload(reason, url) {
  uploadBox.hidden = false;
  if (reason) {
    uploadNote.className = "upload-note warn";
    const parts = [FALLBACK_HINTS[reason] || FALLBACK_HINTS.unreadable, " "];
    if (/^https?:\/\//i.test(url || "")) {
      parts.push("Open ", el("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, "the report link"),
        " in your browser, save the file, and upload it here.");
    } else {
      parts.push("Download the report in your browser and upload it here.");
    }
    uploadNote.replaceChildren(...parts);
  } else {
    uploadNote.className = "upload-note";
    uploadNote.textContent = "Upload the report as a PDF or HTML file (max 150 MB).";
  }
  uploadBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

document.getElementById("show-upload").addEventListener("click", (event) => {
  event.preventDefault();
  showUpload(null);
  fileInput.focus();
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const company_name = companyInput.value.trim();
  const url = urlInput.value.trim();
  if (!company_name || !url) return;
  submit.disabled = true;
  setStatus(statusEl, "Downloading and spreading the report…", { busy: true });
  try {
    const res = await api("/api/spread", { method: "POST", body: JSON.stringify({ company_name, url }) });
    setStatus(statusEl, "Dashboard published. Opening…");
    window.location.href = res.dashboard_url;
  } catch (err) {
    setStatus(statusEl, err.message, { error: true });
    submit.disabled = false;
    if (err.code) showUpload(err.code, url);
  }
});

uploadSubmit.addEventListener("click", async () => {
  const company_name = companyInput.value.trim();
  const file = fileInput.files[0];
  if (!company_name) {
    setStatus(uploadStatus, "Enter the company name above.", { error: true });
    companyInput.focus();
    return;
  }
  if (!file) {
    setStatus(uploadStatus, "Choose a PDF or HTML file to upload.", { error: true });
    return;
  }
  if (file.size > 150 * 1024 * 1024) {
    setStatus(uploadStatus, "The file is larger than 150 MB.", { error: true });
    return;
  }
  const body = new FormData();
  body.append("company_name", company_name);
  body.append("file", file);
  if (urlInput.value.trim()) body.append("url", urlInput.value.trim());
  uploadSubmit.disabled = true;
  setStatus(uploadStatus, `Uploading and spreading ${file.name}…`, { busy: true });
  try {
    const res = await api("/api/spread/upload", { method: "POST", body });
    setStatus(uploadStatus, "Dashboard published. Opening…");
    window.location.href = res.dashboard_url;
  } catch (err) {
    setStatus(uploadStatus, err.message, { error: true });
    uploadSubmit.disabled = false;
  }
});

async function loadList() {
  let items;
  try {
    items = await api("/api/dashboards");
  } catch (err) {
    listEl.replaceChildren(el("div", { class: "empty" }, `Could not load dashboards: ${err.message}`));
    return;
  }
  if (!items.length) {
    listEl.replaceChildren(el("div", { class: "empty" }, "No dashboards yet. Spread a report above."));
    return;
  }
  listEl.replaceChildren(
    ...items.map((d) => {
      const source = d.source_file ? `Uploaded: ${d.source_file}` : d.url;
      return el("div", { class: "list-item" },
        el("div", { class: "grow" },
          el("a", { href: `/dashboard/${d.id}` }, d.company_name),
          el("div", { class: "meta", title: source }, `${d.periods.join(", ")} · ${source}`)),
        el("button", {
          class: "btn ghost",
          type: "button",
          onclick: async () => {
            if (!confirm(`Delete the dashboard for ${d.company_name}?`)) return;
            await api(`/api/dashboards/${d.id}`, { method: "DELETE" });
            loadList();
          },
        }, "Delete"));
    })
  );
}

setupSession();
loadList();
