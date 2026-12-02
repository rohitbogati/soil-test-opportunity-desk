const main = document.querySelector("#main");
const teams = "https://github.com/rohitbogati/soil-test-tender-intelligence-system";
const stages = ["Open", "Upcoming", "Pipeline", "Subconsulting", "Review queue", "Archive"];
const tabs = {Open: ["OPEN"], Upcoming: ["UPCOMING PACKAGE"], Pipeline: ["PROJECT PIPELINE"],
  Subconsulting: ["SUBCONSULTING LEAD"], "Review queue": ["UNVERIFIED LEAD"],
  Archive: ["CLOSED", "CANCELLED", "AWARDED"]};
const filters = {tab: "Open", q: "", market: "", sector: "", route: "", tor: ""};
const nepalDate = new Intl.DateTimeFormat("en-GB", {
  dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kathmandu"
});
const nepalDay = new Intl.DateTimeFormat("en-GB", {
  dateStyle: "medium", timeZone: "Asia/Kathmandu"
});
const escapes = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"};
const e = value => String(value ?? "").replace(/[&<>"']/g, token => escapes[token]);
const klass = value => String(value).toLowerCase().replace(/[^a-z0-9]+/g, "-");
const date = value => value && !Number.isNaN(Date.parse(value)) ? nepalDate.format(new Date(value)) + " NPT" : "Not recorded";
const badge = value => '<span class="badge ' + klass(value) + '">' + e(value) + '</span>';
let data;

function link(label, value, css = "") {
  try {
    const uri = new URL(value);
    if (uri.protocol !== "https:") return "";
    return '<a class="' + e(css) + '" href="' + e(uri.href) + '" rel="noopener noreferrer" target="_blank">' + e(label) + '</a>';
  } catch {
    return "";
  }
}

function hero(category, title, description, metadata = "") {
  return '<section class="hero"><div><p class="eyebrow">' + e(category) + '</p><h1>' + e(title) +
    '</h1><p>' + e(description) + '</p></div>' + metadata + '</section>';
}

function metric(number, label, href) {
  return '<a class="metric" href="' + href + '"><strong>' + e(number) + '</strong><span>' + e(label) + '</span></a>';
}

function status(record) {
  if (record.status === "OPEN" && Date.parse(record.deadline) <= Date.now()) return "CLOSED";
  return record.status;
}

function country(code) {
  return data.countries[code] ?? "Multiple / unclear";
}

function options(label, entries, value) {
  return '<option value="">' + e(label) + '</option>' + entries.map(([key, text]) =>
    '<option value="' + e(key) + '"' + (key === value ? " selected" : "") + '>' + e(text) + '</option>').join("");
}

function select(label, key, entries) {
  return '<label>' + e(label) + '<select name="' + key + '">' + options("All", entries, filters[key]) + '</select></label>';
}

function metricPanel() {
  const open = data.records.filter(record => status(record) === "OPEN");
  const closing = open.filter(record => Date.parse(record.deadline) - Date.now() <= 7 * 86400000);
  const first = new Set(data.changes.filter(change => change.kind === "Added").map(change => change.id));
  const upcoming = data.records.filter(record => status(record) === "UPCOMING PACKAGE");
  return '<div class="stats">' + metric(open.filter(record => first.has(record.id)).length, "New verified openings", "#opportunities/open") +
    metric(closing.length, "Closing in 7 days", "#opportunities/closing") +
    metric(upcoming.length, "Upcoming packages", "#opportunities/upcoming") +
    metric(data.run.counts.failures, "Coverage failures", "#coverage/failed") + '</div>';
}

function opportunities(mode) {
  if (mode === "upcoming") filters.tab = "Upcoming";
  if (mode === "open" || mode === "closing") filters.tab = "Open";
  const values = collection => [...new Set(collection)].sort().map(value => [value, value]);
  const finished = Date.parse(data.run.finished);
  const current = Number.isFinite(finished) && nepalDay.format(finished) === nepalDay.format(Date.now());
  const freshness = current ? "" : '<p class="callout" role="status">Today’s Nepal-time collection has yet to finish. Showing the latest available results.</p>';
  main.innerHTML = hero("Procurement monitoring", "Engineering opportunities",
    "Firm consultancies, upcoming packages and official documents across " + Object.keys(data.countries).length + " target markets.",
    '<div class="metadata"><strong>Latest collection run</strong>' + e(date(data.run.finished)) + '</div>') +
    freshness + metricPanel() + '<section class="panel"><div class="tools"><h2>Opportunity register</h2>' +
    '<a class="button" href="data/opportunities.csv" download>Export full register</a></div>' +
    '<div class="group" aria-label="Procurement status">' + stages.map(tab =>
      '<button type="button" class="tab" data-stage="' + e(tab) + '" aria-pressed="' + (filters.tab === tab) + '">' + e(tab) + '</button>').join("") +
    '</div><form class="controls"><label>Search<input type="search" name="q" placeholder="Project, agency or package reference" value="' + e(filters.q) + '"></label>' +
    select("Country", "market", Object.entries(data.countries).sort((a, b) => a[1].localeCompare(b[1]))) +
    select("Sector", "sector", values(data.records.flatMap(record => record.sectors))) +
    select("Participation route", "route", values(data.records.flatMap(record => record.routes ?? []))) +
    select("TOR", "tor", [["available", "Official link"], ["missing", "Link pending"]]) +
    '</form><div id="results"></div></section>';
  const form = main.querySelector("form");
  form.addEventListener("submit", event => event.preventDefault());
  form.addEventListener("input", event => {
    filters[event.target.name] = event.target.value;
    listRecords(mode);
  });
  main.querySelectorAll("[data-stage]").forEach(button => button.addEventListener("click", () => {
    filters.tab = button.dataset.stage;
    mode = "";
    if (location.hash.startsWith("#opportunities/")) history.replaceState(null, "", "#opportunities");
    main.querySelectorAll("[data-stage]").forEach(item => item.setAttribute("aria-pressed", item === button));
    listRecords(mode);
  }));
  listRecords(mode);
}

function listRecords(mode) {
  const query = filters.q.trim().toLowerCase();
  const records = data.records.filter(record => tabs[filters.tab].includes(status(record)) &&
    (!filters.market || record.market === filters.market) &&
    (!filters.sector || record.sectors.includes(filters.sector)) &&
    (!filters.route || record.routes?.includes(filters.route)) &&
    (!filters.tor || (filters.tor === "available") === Boolean(record.tor)) &&
    (!query || [record.title, record.reference, record.project, record.buyer, country(record.market)]
      .some(value => (value ?? "").toLowerCase().includes(query))) &&
    (mode !== "closing" || Date.parse(record.deadline) - Date.now() <= 7 * 86400000));
  records.sort((a, b) => (a.deadline ?? a.forecastDate ?? "9999").localeCompare(b.deadline ?? b.forecastDate ?? "9999"));
  document.querySelector("#results").innerHTML = '<p aria-live="polite" class="small">' + records.length +
    (mode === "closing" ? " closing within 7 days" : records.length === 1 ? " record" : " records") + '</p>' +
    (records.length ? '<div class="table-wrap"><table class="opportunity-table"><thead><tr>' +
      '<th>Assignment</th><th>Market</th><th>Status</th><th>Deadline / forecast</th><th>TOR</th></tr></thead><tbody>' +
      records.map(record => '<tr><td><a class="record-title" href="#record/' + e(record.id) + '">' + e(record.title) +
        '</a><span class="reference">' + e([record.reference, record.funding].filter(Boolean).join(" · ")) + '</span></td><td>' +
        e(country(record.market)) + '<span class="reference">' + e(record.sectors.join(" · ")) + '</span></td><td>' +
        badge(status(record)) + '</td><td>' + e(record.localDeadline ?? record.forecast ??
          (record.reportedDeadline ? "Reported " + record.reportedDeadline : "Not stated")) +
        (record.deadline ? '<span class="reference">' + e(date(record.deadline)) + '</span>' : '') + '</td><td>' +
        (record.tor ? link("Open TOR", record.tor) : '<span class="small">Pending</span>') + '</td></tr>').join("") +
      '</tbody></table></div>' :
      '<p class="empty">' + (filters.tab === "Open" && !query && !filters.sector && !filters.route && !filters.tor && mode !== "closing"
        ? 'No verified relevant opportunity found in the sources checked.' : 'No records match this view.') + '</p>');
}

function watchLink(record, project) {
  const reference = project ? (record.projectId ?? record.id) : (record.reference ?? record.id);
  const title = (project ? "[Project] " : "[Package] ") + (project ? (record.project ?? record.title) : record.title);
  const lines = [
    "Opportunity ID: " + record.id, "Reference: " + reference,
    "Parent project ID: " + (record.projectId ?? "Not verified"),
    "Public opportunity: " + new URL(project && record.projectId ? "#project/" + encodeURIComponent(record.projectId) : "#record/" + record.id, location.href).href, "",
    "Internal decision: Reviewing", "Next review (YYYY-MM-DD):", "Private notes:"
  ];
  return link(project ? "Follow parent project" : "Follow package", teams + "/issues/new?" +
    new URLSearchParams({title, body: lines.join("\n")}), "button");
}

function detail(record) {
  const notes = [
    ["Buyer", record.buyer], ["Funder", record.funding], ["Parent project", record.project],
    ["Package reference", record.reference], ["Procurement stage", record.stage], ["Published", record.publication],
    ["Buyer deadline", record.localDeadline ?? (record.reportedDeadline ? record.reportedDeadline + " (reported)" : null)],
    ["Nepal time", record.deadline ? date(record.deadline) : null],
    ["Deadline amendment", record.amendmentSummary],
    ["Planned milestone", record.forecast],
    ["Firm eligibility", record.eligibility], ["Participation routes", record.routes?.join(", ")],
    ["Eligibility evidence", record.eligibilityEvidence], ["TOR access", record.torStatus],
    ["Shortlisted teams led by", record.shortlistedFirms?.join(", ")],
    ["Verification method", record.verificationMethod],
    ["AIIB project document check", record.projectProcurementCheckedAt ? date(record.projectProcurementCheckedAt) : null],
    ["AIIB project document access", record.projectProcurementError],
    ["Official outcome published", record.officialOutcome?.publication],
    ["Exact package index check", record.packageIndexResult],
    ["Last successful package index check", record.packageIndexCheckedAt ? date(record.packageIndexCheckedAt) : null],
    ["Submission evidence from the notice", record.submissionEvidence],
    ["How to submit", record.submission], ["Priority", record.priority],
    ["Manual verification", record.manual], ["Search terms", record.searchTerms],
    ["Last evidence review", record.verifiedAt], ["Last scheduled notice check", record.noticeCheckedAt ? date(record.noticeCheckedAt) : null]
  ];
  main.innerHTML = '<a class="back" href="#opportunities">All opportunities</a>' +
    hero(country(record.market) + " · " + (record.reference ?? "Procurement"), record.title, record.scope ?? "") +
    '<div class="detail-grid"><section class="panel"><div class="tools"><h2>Procurement evidence</h2>' + badge(status(record)) + '</div>' +
    (record.sourceAlert ? '<p class="callout">' + e(record.sourceAlert) + '</p>' : "") +
    (record.forecastDate && Date.parse(record.forecastDate + "T23:59:59+05:45") < Date.now()
      ? '<p class="callout">The planned date has passed. Check the latest plan and solicitation.</p>' : '') +
    (record.stale ? '<p class="callout">Carried forward from a previous run. Check the source before relying on it.</p>' : '') +
    '<div class="actions">' + link(record.status === "UPCOMING PACKAGE" ? "Open plan or GPN" : "Open official notice", record.notice, "button primary") +
    link("Download TOR", record.tor, "button") + link("View parent project", record.projectUrl, "button") +
    link("Review TOR link from notice", record.torCandidate, "button") +
    link("Additional official evidence", record.additional, "button") +
    link("Official shortlist and contacts", record.shortlistUrl, "button") +
    (record.projectProcurementDocuments ?? []).filter(document => document.url !== record.notice)
      .map(document => link(document.label, document.url, "button")).join("") +
    link("Open exact-reference index", record.packageIndexUrl, "button") +
    link("Open award or cancellation notice", record.officialOutcome?.evidence, "button") +
    link("Review linked EOI", record.linkedNotice, "button") +
    (record.amendmentCandidates ?? []).map(([url, deadline]) => link("Review addendum · " + deadline, url, "button")).join("") +
    (record.submission ? '<a class="button" href="#record/' + e(record.id) + '/submit">How to submit</a>' : '') +
    '</div><hr><dl>' + notes.filter(([, value]) => value).map(([label, value]) =>
      '<dt' + (label === "How to submit" ? ' id="submission"' : '') + '>' + e(label) + '</dt><dd>' + e(value) + '</dd>').join("") +
    '</dl></section><aside class="panel"><h2>Team watchlist</h2><p>Sign in to GitHub with access to Soil Test’s private repository. Search the reference before creating a watch item.</p>' +
    '<div class="actions">' + watchLink(record, false) + (record.projectId ? watchLink(record, true) : '') +
    link("Existing watch items", teams + "/issues?" + new URLSearchParams({q: record.projectId || record.reference || record.id}), "button") +
    '</div></aside></div>';
}

function coverage(mode) {
  const counts = data.run.counts;
  const statuses = [...new Set(data.coverage.map(row => row.result))].sort();
  main.innerHTML = hero("Source audit", "Coverage", "Check which sources were searched, where access failed, and where a manual check is still needed.") +
    '<div class="stats">' + metric(counts.domains, "Unique domains", "#coverage") + metric(counts.registered, "Registered listings and entry points", "#coverage") +
    metric(counts.checked, "Distinct sources checked", "#coverage/checked") + metric(counts.failures, "Failed or blocked attempts", "#coverage/failed") +
    '</div><section class="panel"><div class="tools"><h2>Source register</h2><a class="button" href="data/coverage.csv" download>Export source coverage</a></div><p><strong>' + counts.attempted + ' attempts</strong> in the latest run. ' + counts.checkedRuns +
    ' checks completed, including country runs against shared sources. ' + counts.manual + ' attempts reached a portal or discovery entry point that still needs review.</p>' +
    '<form class="controls"><label>Country<select name="market">' + options("All", Object.entries(data.countries).concat([["ALL", "Shared sources"]])) +
    '</select></label><label>Result<select name="result">' + options("All", [["problem", "Failed or blocked"]].concat(statuses.map(value => [value, value])), mode === "failed" ? "problem" : mode) +
    '</select></label></form><div id="sources"></div></section>';
  const form = main.querySelector("form");
  function renderSources() {
    const values = new FormData(form);
    const market = values.get("market");
    const result = values.get("result");
    const rows = data.coverage.filter(row => (!market || market === row.market) &&
      (!result || result === row.result || (result === "problem" && ["failed", "blocked"].includes(row.result))));
    main.querySelector("#sources").innerHTML = '<div class="table-wrap"><table><thead><tr><th>Source</th><th>Market</th><th>Latest result</th><th>Last attempted / checked</th></tr></thead><tbody>' +
      rows.map(row => '<tr><td>' + link(row.agency, row.url) + '<span class="reference">' + e(row.access + " · " + row.language) +
        '</span><details><summary>Source details</summary><p>' + e(row.pagination) + '</p><p>' + e(row.attachments) + '</p><p>' + e(row.amendments) +
        '</p>' + (row.manualPath ? '<p>' + e(row.manualPath) + '</p>' : '') + link("Official access guide", row.sourceGuide) +
        link("Official data catalogue", row.catalogUrl) +
        '</details></td><td>' + e(country(row.market)) + '</td><td>' + badge(row.result) + '<span class="reference">' + e(row.limitation) +
        '</span></td><td>' + e(date(row.lastAttempted)) + '<span class="reference">Checked ' + e(date(row.lastSuccessful)) + '</span></td></tr>').join("") +
      '</tbody></table></div>';
  }
  form.addEventListener("input", renderSources);
  renderSources();
}

function changes() {
  const fieldNames = {status: "Status", deadline: "Deadline", reportedDeadline: "Reported deadline", notice: "Notice link",
    amendmentSummary: "Deadline amendment", tor: "TOR link", documentDigest: "TOR contents", noticeDigest: "Notice contents", evidenceDigest: "Indexed notice text", sourceAlert: "Source alert", linkedNotice: "Linked EOI", corroboratingDigest: "Second official publication", officialOutcome: "Official award or cancellation notice", projectProcurementDocuments: "AIIB project procurement documents"};
  main.innerHTML = hero("Monitoring log", "Changes since the previous check", "Changes are based on saved runs and official documents where accessible.") +
    '<section class="panel coverage"><h2>Latest changes</h2>' +
    (data.changes.length ? '<ul class="history">' + data.changes.map(change =>
      '<li><a href="#record/' + e(change.id) + '">' + e(change.title) + '</a> · ' + e(change.kind) +
      (change.fields.length ? '<ul>' + change.fields.map(field => '<li>' + e(fieldNames[field.field] ?? field.field) +
        (field.field.endsWith("Digest") || field.field === "projectProcurementDocuments" ? " updated" : field.field === "officialOutcome" ?
          " · " + e(field.after?.event ?? "No longer recorded") + " " + link("Open official evidence", field.after?.evidence) :
          " · " + e(field.before ?? "Not recorded") + " → " + e(field.after ?? "Not recorded")) + '</li>').join("") + '</ul>' : '') + '</li>').join("") + '</ul>' : '<p>No recorded changes since the previous run.</p>') +
    '</section><section class="panel"><h2>Run history</h2><ol class="history">' + data.history.map(run =>
      '<li>' + e(date(run.finished)) + ' · ' + run.counts.checkedRuns + ' checks completed · ' + run.counts.failures + ' failed or blocked · ' + run.changes + ' changes</li>').join("") +
    '</ol></section><section class="panel"><h2>Screening exclusions</h2><ul class="history">' +
    data.exclusions.map(row => '<li>' + link(row.title, row.url) + ' · ' + e(row.reason) + '</li>').join("") + '</ul></section>';
}

function watchlist() {
  main.innerHTML = hero("Team access", "Private watchlist", "Track packages and parent projects with the Soil Test team.") +
    '<section class="panel coverage"><h2>Review assignments and notes</h2><p>Use the private GitHub issue tracker to assign a reviewer, write team notes and enter the next review date. Open any opportunity to follow its package or parent project.</p>' +
    '<div class="actions">' + link("Open private watchlist", teams + "/issues", "button primary") +
    '</div></section>';
}

function project(projectId) {
  const records = data.records.filter(record => record.projectId === projectId);
  if (!records.length) {
    main.innerHTML = '<h1>Project unavailable</h1><a href="#opportunities">All opportunities</a>';
    return;
  }
  main.innerHTML = '<a class="back" href="#opportunities">All opportunities</a>' +
    hero("Parent project · " + projectId, records[0].project || records[0].title, "Linked consultancy packages and procurement history") +
    '<section class="panel coverage"><h2>Project records</h2><ul class="history">' + records.map(record =>
      '<li><a href="#record/' + e(record.id) + '">' + e(record.title) + '</a> ' + badge(status(record)) + '</li>').join("") +
    '</ul></section>';
}

function render() {
  const [section, id, anchor] = location.hash.slice(1).split("/");
  for (const item of document.querySelectorAll("nav a")) {
    if (item.hash === "#" + (section === "record" ? "opportunities" : section || "opportunities")) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  }
  if (section === "coverage") coverage(id);
  else if (section === "changes") changes();
  else if (section === "watchlist") watchlist();
  else if (section === "project") {
    try { project(decodeURIComponent(id ?? "")); } catch { project(""); }
  }
  else if (section === "record") {
    const record = data.records.find(item => item.id === id);
    if (record) detail(record);
    else main.innerHTML = '<section class="panel"><h1>Record unavailable</h1><a href="#opportunities">Open the opportunity register</a></section>';
  } else opportunities(id);
  if (anchor === "submit") document.querySelector("#submission")?.scrollIntoView();
  else window.scrollTo(0, 0);
}

try {
  const response = await fetch("data/dashboard.json");
  if (!response.ok) throw new Error("Data unavailable");
  data = await response.json();
  render();
  window.addEventListener("hashchange", render);
} catch {
  main.innerHTML = '<p role="alert">The research file could not be loaded. Refresh to try again.</p>';
}
