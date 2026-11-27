"use strict";

// Public API URL, not a credential. No AWS secrets belong in this folder.
const API_URL = "https://p8mtldhz88.execute-api.us-east-1.amazonaws.com/prod/triage";
const STORAGE_KEY = "coen424-triage-report-v1";
// The deployed Lambda allows 180 seconds; allow extra time for cold starts.
const REQUEST_TIMEOUT_MS = 210_000;
const MAX_FILE_BYTES = 5 * 1024 * 1024;
const $ = (id) => document.getElementById(id);
let currentReport = null;
let busy = false;

function showError(message) {
  $("error").textContent = message;
  $("error").hidden = !message;
}

function setBusy(value) {
  busy = value;
  for (const id of ["analyze", "domain", "brand", "use-example", "import-file", "clear"]) {
    $(id).disabled = value;
  }
  $("analysis-form").setAttribute("aria-busy", String(value));
  $("report-state").textContent = value ? "ANALYZING" : currentReport ? "REPORT READY" : "READY";
  $("analyze").textContent = value ? "Analyzing…" : "Analyze domain ↗";
}

function normalizeDomain(value) {
  const input = value.trim();
  const url = new URL(input.includes("://") ? input : `https://${input}`);
  const hostname = url.hostname.toLowerCase().replace(/\.$/, "");
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password ||
      hostname.length > 253 || !hostname.includes(".") ||
      !hostname.split(".").every((label) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))) {
    throw new Error("Enter a valid domain, such as example.com.");
  }
  return hostname;
}

function unpackResponse(value) {
  // Also accept the Lambda proxy envelope when importing a CLI response.
  if (value && typeof value.body === "string" && value.statusCode !== undefined) {
    return JSON.parse(value.body);
  }
  return value;
}

function renderReport(record, restored = false) {
  const data = record.data;
  if (!data || typeof data.report_markdown !== "string" || !data.report_markdown.trim()) {
    throw new Error("No Markdown report was found in this response.");
  }
  // Reports contain model output and website content. Never insert raw HTML.
  const html = DOMPurify.sanitize(marked.parse(data.report_markdown, { gfm: true }), {
    USE_PROFILES: { html: true },
    FORBID_TAGS: ["img", "style", "form", "input", "button", "textarea", "select"],
    FORBID_ATTR: ["style"],
  });
  $("report").innerHTML = html;
  for (const link of $("report").querySelectorAll("a")) {
    const href = link.getAttribute("href") || "";
    if (!/^https?:\/\//i.test(href)) link.removeAttribute("href");
    else {
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.referrerPolicy = "no-referrer";
    }
  }
  currentReport = record;
  $("empty-state").hidden = true;
  $("result").hidden = false;
  $("report-state").textContent = "REPORT READY";
  const parts = [restored ? "Restored from this tab" : record.source || "Analysis complete"];
  if (typeof data.duration_ms === "number") parts.push(`${(data.duration_ms / 1000).toFixed(1)} seconds`);
  if (data.run_id) parts.push(`Run: ${data.run_id}`);
  $("report-meta").textContent = parts.join(" · ");
  showError(record.warning || "");
  try { sessionStorage.setItem(STORAGE_KEY, JSON.stringify(record)); } catch { /* Rendering still works if storage is full or unavailable. */ }
}

function clearReport() {
  currentReport = null;
  $("report").replaceChildren();
  $("result").hidden = true;
  $("empty-state").hidden = false;
  $("report-state").textContent = "READY";
  showError("");
  try { sessionStorage.removeItem(STORAGE_KEY); } catch { /* Optional cache. */ }
}

$("use-example").addEventListener("click", () => {
  $("domain").value = "paypa1-secure.com";
  $("brand").value = "paypal.com";
  $("domain").focus();
});

$("analysis-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (busy) return;
  showError("");
  let domain, brand;
  try {
    domain = normalizeDomain($("domain").value);
    brand = normalizeDomain($("brand").value);
  } catch {
    showError("Enter a valid suspicious domain and brand domain, for example paypa1-secure.com and paypal.com.");
    return;
  }
  $("domain").value = domain;
  $("brand").value = brand;
  clearReport();
  setBusy(true);
  $("empty-state").hidden = true;
  const started = Date.now();
  const updateStatus = () => {
    const seconds = Math.floor((Date.now() - started) / 1000);
    $("status").textContent = `Investigating ${domain}… ${seconds}s elapsed. ${seconds >= 30 ? "Still working. Some investigations take over a minute." : "Gathering evidence and assessing risk."}`;
  };
  $("status").hidden = false;
  updateStatus();
  const progress = setInterval(updateStatus, 1000);
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    // One POST only: retries can launch a second billable analysis.
    const response = await fetch(API_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ domain, brand }),
      signal: controller.signal,
      credentials: "omit",
    });
    const text = await response.text();
    let data;
    try { data = unpackResponse(JSON.parse(text)); } catch { data = null; }
    if (data && typeof data.report_markdown === "string" && data.report_markdown.trim()) {
      const warning = typeof data.error === "string" && data.error
        ? data.error : !response.ok ? `The server returned HTTP ${response.status}. The available report is shown below.` : "";
      renderReport({ data, warning, source: "Analysis complete" });
      $("report").focus({ preventScroll: true });
    } else if (response.status === 504) {
      throw new Error("The API timed out before the report was ready. The analysis may still finish and save in AWS. No automatic retry was sent; wait before starting another run.");
    } else if (!response.ok) {
      const detail = data && (data.error || data.message);
      throw new Error(typeof detail === "string" ? detail : `The request failed (HTTP ${response.status}). Please try again later.`);
    } else {
      throw new Error("The API responded without a Markdown report. Please check the Lambda deployment.");
    }
  } catch (error) {
    if (error.name === "AbortError") {
      showError("The request took too long. The analysis may still finish and save in AWS. No automatic retry was sent; wait before starting another run.");
    } else if (error instanceof TypeError) {
      showError("Could not read the API response. Check your connection. If this persists, the API may need CORS configured or may have timed out. No automatic retry was sent.");
    } else showError(error.message || "The analysis could not be completed.");
  } finally {
    clearTimeout(timeout);
    clearInterval(progress);
    $("status").hidden = true;
    $("empty-state").hidden = Boolean(currentReport);
    setBusy(false);
  }
});

$("download").addEventListener("click", () => {
  if (!currentReport) return;
  const name = String(currentReport.data.domain || "triage-report").replace(/[^a-z0-9.-]/gi, "-").slice(0, 100);
  const blob = new Blob([currentReport.data.report_markdown], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${name}-report.md`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

$("print").addEventListener("click", () => window.print());
$("clear").addEventListener("click", clearReport);

$("import-file").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  if (!file || busy) return;
  try {
    if (file.size > MAX_FILE_BYTES) throw new Error("Choose a report smaller than 5 MB.");
    const text = await file.text();
    const data = /\.json$/i.test(file.name) ? unpackResponse(JSON.parse(text)) : { report_markdown: text };
    renderReport({ data, source: "Imported report", warning: typeof data?.error === "string" ? data.error : "" });
  } catch (error) {
    showError(error instanceof SyntaxError ? "This file is not valid JSON." : error.message);
  } finally { event.target.value = ""; }
});

if (!window.marked || !window.DOMPurify) {
  showError("The report renderer did not load. Reload the page or check that the vendor folder was uploaded.");
  $("analyze").disabled = true;
  $("import-file").disabled = true;
} else {
  try {
    const saved = sessionStorage.getItem(STORAGE_KEY);
    if (saved) {
      const record = JSON.parse(saved);
      renderReport(record, true);
      $("domain").value = record.data.domain || "";
      $("brand").value = record.data.brand || "";
    }
  } catch {
    try { sessionStorage.removeItem(STORAGE_KEY); } catch { /* Optional cache. */ }
  }
}
