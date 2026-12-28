const $ = (id) => document.getElementById(id);
let importId = null;
let contacts = [];
let headers = [];
let previewCursor = 0;
let activeCampaignId = null;
let eventCursor = 0;
let pollTimer = null;
let campaignStartedAt = 0;
let uploadedSharedPdf = "";

function toast(message) {
  const node = $("toast");
  node.textContent = message;
  node.classList.add("show");
  window.setTimeout(() => node.classList.remove("show"), 3200);
}
async function api(url, options = {}) {
  const response = await fetch(url, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body;
}
function setOptions(select, values, desired = "") {
  select.replaceChildren();
  for (const value of values) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = value;
    select.append(option);
  }
  if (desired && values.includes(desired)) select.value = desired;
}
function visibleContacts() {
  const group = $("groupFilter").value;
  const query = $("contactSearch").value.trim().toLocaleLowerCase();
  return contacts.filter((contact) => {
    const groupMatch = !group || groupOf(contact) === group;
    const queryMatch = !query || `${contact.Name} ${contact.Phone}`.toLocaleLowerCase().includes(query);
    return groupMatch && queryMatch;
  });
}
function groupOf(contact) {
  const field = Object.keys(contact).find((key) => ["batch", "group"].includes(key.toLocaleLowerCase()));
  return field ? String(contact[field] || "") : "";
}
function renderContacts() {
  const shown = visibleContacts();
  $("contactsBody").replaceChildren();
  for (const contact of shown) {
    const row = document.createElement("tr");
    if (!contact._valid) row.classList.add("invalid");
    const choose = document.createElement("td");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = Boolean(contact._selected);
    checkbox.disabled = !contact._valid;
    checkbox.setAttribute("aria-label", `Select ${contact.Name}`);
    checkbox.addEventListener("change", () => { contact._selected = checkbox.checked; updateCount(); });
    choose.append(checkbox); row.append(choose);
    for (const field of ["Name", "Phone", ...headers.filter((header) => !["Name", "Phone"].includes(header)).slice(0, 4)]) {
      if (row.children.length >= 6) break;
      const cell = document.createElement("td");
      cell.title = String(contact[field] || "");
      cell.textContent = String(contact[field] || "");
      if (field === "Phone" && !contact._valid) cell.textContent += ` — ${contact._validation_error}`;
      row.append(cell);
    }
    $("contactsBody").append(row);
  }
  $("contactsTableWrap").classList.toggle("hidden", !contacts.length);
  $("filterRow").classList.toggle("hidden", !contacts.length);
  updateCount();
}
function updateCount() {
  const picked = contacts.filter((contact) => contact._selected).length;
  $("contactCount").textContent = `${picked} selected / ${contacts.length} contacts`;
}
function currentMessage(contact) {
  return $("template").value.replace(/\{([^{}]+)\}/g, (whole, key) =>
    Object.prototype.hasOwnProperty.call(contact, key.trim()) ? contact[key.trim()] : whole);
}
function updatePreview() {
  if (!contacts.length) {
    $("previewText").textContent = "Import contacts to see a personalized preview.";
    $("previewIndex").textContent = "0 / 0";
    return;
  }
  previewCursor = (previewCursor + contacts.length) % contacts.length;
  $("previewText").textContent = currentMessage(contacts[previewCursor]);
  $("previewIndex").textContent = `${previewCursor + 1} / ${contacts.length}`;
}
function selectedPdfMode() {
  return document.querySelector('input[name="pdfMode"]:checked').value;
}
function settings() {
  return {
    pdf_mode: selectedPdfMode(),
    shared_pdf: uploadedSharedPdf,
    pdf_folder: $("pdfFolder").value.trim(),
    pdf_column: $("pdfColumn").value,
    caption_mode: $("captionMode").checked,
    send_text_without_pdf: $("sendTextWithoutPdf").checked,
    delay_min: Number($("delayMin").value),
    delay_max: Number($("delayMax").value),
    batch_size: Number($("batchSize").value),
    cooldown_seconds: Number($("cooldown").value),
    daily_warning_limit: Number($("dailyLimit").value),
    upload_timeout: Number($("uploadTimeout").value),
    dry_run: $("dryRun").checked
  };
}
function updatePdfOptions() {
  const mode = selectedPdfMode();
  $("sharedPdfFields").classList.toggle("hidden", mode !== "shared");
  $("individualPdfFields").classList.toggle("hidden", mode !== "individual");
  $("captionOption").classList.toggle("hidden", mode === "none");
  $("textOnlyFallback").classList.toggle("hidden", mode !== "individual");
}
async function importFile(file) {
  $("importName").textContent = "Uploading and reading…";
  const form = new FormData(); form.append("file", file);
  const result = await api("/api/import/upload", { method: "POST", body: form });
  importId = result.import_id;
  headers = result.headers;
  setOptions($("phoneColumn"), headers, result.suggested.phone);
  setOptions($("nameColumn"), headers, result.suggested.name);
  setOptions($("pdfColumn"), headers, headers.find((column) => column.toLowerCase() === "pdf_file") || "");
  $("mapping").classList.remove("hidden");
  $("importName").textContent = `${file.name} · ${result.rows.length} rows`;
  $("filterRow").classList.add("hidden");
  $("contactsTableWrap").classList.add("hidden");
  contacts = [];
}
async function normalizeContacts() {
  if (!importId) throw new Error("Choose a contact file first.");
  const result = await api("/api/import/normalize", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      import_id: importId, phone_column: $("phoneColumn").value, name_column: $("nameColumn").value,
      country_code: $("countryCode").value
    })
  });
  headers = result.headers;
  contacts = result.contacts;
  previewCursor = 0;
  const groups = [...new Set(contacts.map(groupOf).filter(Boolean))];
  setOptions($("groupFilter"), ["", ...groups]);
  $("groupFilter").options[0].textContent = "All groups";
  renderContacts();
  updatePreview();
}
async function uploadPdf(file) {
  const form = new FormData(); form.append("file", file);
  const result = await api("/api/pdf/upload", { method: "POST", body: form });
  uploadedSharedPdf = result.path;
  $("sharedPdfName").textContent = `${result.name} · saved locally`;
}
async function preflight() {
  const result = await api("/api/preflight", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ contacts, settings: settings(), template: $("template").value })
  });
  $("preflightSummary").textContent = `${result.ready} ready of ${result.selected} selected`;
  const details = $("preflightDetails"); details.replaceChildren();
  for (const row of result.results.filter((item) => item.status !== "Ready" || item.warning)) {
    const line = document.createElement("div");
    line.textContent = `${row.name}: ${row.error || row.warning}`;
    details.append(line);
  }
  if (!result.results.length) details.textContent = "Select at least one valid contact.";
  if (result.warnings.length) toast(`${result.warnings.length} large-file warning(s).`);
}
function appendLog(event) {
  const node = document.createElement("div");
  node.className = `log-entry ${event.level || "info"}`;
  node.textContent = `${new Date(event.timestamp).toLocaleTimeString()}  ${event.message}`;
  $("logConsole").append(node);
  $("logConsole").scrollTop = $("logConsole").scrollHeight;
}
function updateControls(status, summary, campaignId) {
  $("campaignStatus").textContent = status;
  $("progressBar").style.width = `${summary.progress || 0}%`;
  const completed = summary.completed || 0;
  $("progressText").textContent = `${completed} of ${summary.total || 0} contacts completed · ${JSON.stringify(summary.counts || {})}`;
  const remaining = Math.max(0, (summary.total || 0) - completed);
  const elapsed = campaignStartedAt ? (Date.now() - campaignStartedAt) / 1000 : 0;
  const average = completed ? elapsed / completed : 0;
  $("etaText").textContent = remaining && average
    ? `Estimated time remaining: ${formatDuration(remaining * average)}`
    : `ETA: ${remaining ? "calculating…" : "complete"}`;
  const running = ["Running", "Pending"].includes(status);
  $("pauseCampaign").disabled = !running || status === "Paused";
  $("stopCampaign").disabled = !running && status !== "Paused";
  $("resumeCampaign").disabled = !["Paused", "Interrupted", "Stopped", "Failed"].includes(status);
  $("reportLinks").replaceChildren();
  for (const extension of ["csv", "xlsx"]) {
    const link = document.createElement("a");
    link.href = `/api/campaign/${campaignId}/report.${extension}`;
    link.textContent = `Download ${extension.toUpperCase()} report`;
    link.download = "";
    $("reportLinks").append(link);
  }
  function formatDuration(seconds) {
    const minutes = Math.ceil(seconds / 60);
    if (minutes < 60) return `about ${minutes} min`;
    const hours = Math.floor(minutes / 60);
    const remainder = minutes % 60;
    return remainder ? `about ${hours} hr ${remainder} min` : `about ${hours} hr`;
  }
}
async function pollCampaign() {
  if (!activeCampaignId) return;
  try {
    const status = await api(`/api/campaign/${activeCampaignId}`);
    updateControls(status.status, status.summary, activeCampaignId);
    const events = await api(`/api/campaign/${activeCampaignId}/events?after=${eventCursor}`);
    for (const event of events) { appendLog(event); eventCursor = Math.max(eventCursor, event.id); }
    if (["Completed", "Stopped", "Failed", "Interrupted"].includes(status.status)) {
      clearInterval(pollTimer); pollTimer = null; refreshCampaigns();
    }
  } catch (error) { toast(error.message); clearInterval(pollTimer); }
}
function beginPolling(campaignId) {
  activeCampaignId = campaignId; eventCursor = 0;
  campaignStartedAt = Date.now();
  $("logConsole").replaceChildren();
  if (pollTimer) clearInterval(pollTimer);
  pollCampaign(); pollTimer = setInterval(pollCampaign, 1000);
}
async function startCampaign() {
  if (!$("optInConfirmed").checked) throw new Error("Confirm recipient opt-in before starting.");
  const result = await api("/api/campaign/start", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ contacts, settings: settings(), template: $("template").value, opt_in_confirmed: true })
  });
  beginPolling(result.campaign_id);
}
async function sendTest() {
  if (!contacts.length) throw new Error("Import contacts first so the test uses a real personalized preview.");
  const result = await api("/api/test-send", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      phone: $("testPhone").value, country_code: $("countryCode").value,
      contact: contacts[previewCursor], settings: settings(), template: $("template").value
    })
  });
  toast(result.message);
}
async function refreshCampaigns() {
  const campaigns = await api("/api/campaigns");
  const list = $("campaignList"); list.replaceChildren();
  for (const campaign of campaigns) {
    const item = document.createElement("div"); item.className = "campaign-item";
    const title = document.createElement("span"); title.textContent = campaign.id.slice(0, 8);
    const detail = document.createElement("span"); detail.textContent = campaign.status;
    const progress = document.createElement("span"); progress.className = "muted";
    progress.textContent = `${campaign.summary.completed}/${campaign.summary.total} · ${new Date(campaign.created_at).toLocaleString()}`;
    const open = document.createElement("button"); open.className = "button ghost"; open.textContent = "Open";
    open.addEventListener("click", () => beginPolling(campaign.id));
    item.append(title, detail, progress, open);
    if (campaign.status !== "Running" && campaign.summary.counts?.Pending) {
      const resume = document.createElement("button"); resume.className = "button secondary"; resume.textContent = "Resume";
      resume.addEventListener("click", async () => {
        await api(`/api/campaign/${campaign.id}/resume`, { method: "POST" }); beginPolling(campaign.id);
      });
      item.append(resume);
    }
    list.append(item);
  }
}
function bindButton(id, handler) {
  $(id).addEventListener("click", async () => {
    try { await handler(); } catch (error) { toast(error.message); }
  });
}
document.addEventListener("DOMContentLoaded", async () => {
  try {
    const config = await api("/api/config");
    for (const [field, key] of [["countryCode", "country_code"], ["delayMin", "delay_min"], ["delayMax", "delay_max"],
      ["batchSize", "batch_size"], ["cooldown", "cooldown_seconds"], ["dailyLimit", "daily_warning_limit"],
      ["uploadTimeout", "upload_timeout"]]) $(field).value = config[key];
    $("dailyCount").textContent = config.daily_sent;
    await refreshCampaigns();
  } catch (error) { toast(error.message); }
  $("contactsFile").addEventListener("change", async (event) => {
    try { if (event.target.files[0]) await importFile(event.target.files[0]); } catch (error) { toast(error.message); }
  });
  bindButton("normalizeButton", normalizeContacts);
  bindButton("preflightButton", preflight);
  bindButton("startCampaign", startCampaign);
  bindButton("testSend", sendTest);
  bindButton("refreshCampaigns", refreshCampaigns);
  bindButton("pauseCampaign", async () => { await api(`/api/campaign/${activeCampaignId}/pause`, { method: "POST" }); });
  bindButton("resumeCampaign", async () => { await api(`/api/campaign/${activeCampaignId}/resume`, { method: "POST" }); });
  bindButton("stopCampaign", async () => { await api(`/api/campaign/${activeCampaignId}/stop`, { method: "POST" }); });
  $("sharedPdfFile").addEventListener("change", async (event) => {
    try { if (event.target.files[0]) await uploadPdf(event.target.files[0]); } catch (error) { toast(error.message); }
  });
  document.querySelectorAll('input[name="pdfMode"]').forEach((input) => input.addEventListener("change", updatePdfOptions));
  $("template").addEventListener("input", updatePreview);
  $("previewPrev").addEventListener("click", () => { previewCursor -= 1; updatePreview(); });
  $("previewNext").addEventListener("click", () => { previewCursor += 1; updatePreview(); });
  $("groupFilter").addEventListener("change", renderContacts);
  $("contactSearch").addEventListener("input", renderContacts);
  $("selectVisible").addEventListener("click", () => { visibleContacts().forEach((contact) => { if (contact._valid) contact._selected = true; }); renderContacts(); });
  $("clearVisible").addEventListener("click", () => { visibleContacts().forEach((contact) => { contact._selected = false; }); renderContacts(); });
  updatePdfOptions();
});
