// PE Tracker — static front end. Reads data/meta.json and data/facilities.json (the whole
// region, a few thousand rows) and filters in the browser: industry chips, ownership status,
// free-text search. The map and the list always show the same filtered set.
"use strict";

const STATUS_COLORS = {
  pe: "#dc2626", possible_pe: "#f59e0b", possible_parent: "#a855f7", corporate: "#64748b",
  independent: "#16a34a", nonprofit: "#0ea5e9", unknown: "#a8a29e",
};
const STATUS_HELP = {
  pe: "Verified private-equity owner",
  possible_pe: "Name looks like an investment vehicle; unconfirmed",
  possible_parent: "The practice's own legal pages name an outside company that may own or run it; a lead, not a finding",
};
const STATUS_ORDER = ["pe", "possible_pe", "possible_parent", "corporate", "independent", "nonprofit", "unknown"];
const LIST_LIMIT = 60;
const STYLE = "https://basemaps.cartocdn.com/gl/positron-gl-style/style.json";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const state = { meta: null, owners: {}, rows: [], industries: new Set(), statuses: new Set(), states: new Set(), showClosed: false, selected: null, owner: null, aboutOpen: false, lastHash: "", zips: {}, zip: "", dist: 0, zipCenter: null, ready: false, initial: null, q: "", map: null, mapReady: false, byId: new Map() };

async function main() {
  state.initial = urlParams();  // the link as opened; the URL is not rewritten until the map is ready
  const [meta, rows, owners, zips] = await Promise.all([
    fetch("data/meta.json").then((r) => r.json()),
    fetch("data/facilities.json").then((r) => r.json()),
    fetch("data/owners.json").then((r) => r.json()),
    fetch("data/zips.json").then((r) => r.json()).catch(() => ({})),
  ]);
  state.zips = zips;
  state.meta = meta;
  state.owners = owners;
  state.rows = rows;
  rows.forEach((r) => state.byId.set(r.id, r));
  state.industries.add(defaultIndustry(meta));
  meta.statuses.forEach((s) => state.statuses.add(s.id));
  meta.regions.forEach((r) => state.states.add(r.state));
  $("area-name").textContent = meta.regions.map((r) => r.name).join(" · ");
  $("data-meta").textContent = `Data built ${meta.built}. Source: CMS Provider Data. ${meta.unplaced} facilit${meta.unplaced === 1 ? "y" : "ies"} could not be placed on the map.${Object.keys(meta.excluded ?? {}).length ? ` ${Object.values(meta.excluded).reduce((a, b) => a + b, 0)} listings were removed because they are not dental or veterinary clinics (puppy sellers, labs, groomers and similar).` : ""}`;
  readHash();
  initMap();
  $("zip").addEventListener("input", (e) => { setZip(e.target.value, $("zip-dist").value, true); update(); });
  $("zip-dist").addEventListener("change", (e) => { setZip($("zip").value, e.target.value, true); update(); });
  $("show-closed").addEventListener("change", (e) => { state.showClosed = e.target.checked; update(); });
  $("q").addEventListener("input", (e) => { state.q = e.target.value.trim().toLowerCase(); update(); });
  $("card-close").addEventListener("click", closeCard);
  $("card").addEventListener("close", () => { state.selected = null; writeHash(); });
  initAbout();
  $("owner-close").addEventListener("click", () => { $("owner").hidden = true; state.owner = null; writeHash(); });
}

// The map opens on one industry. Nursing homes have the strongest ownership data, so they come first.
const defaultIndustry = (meta) => {
  const active = meta.industries.filter((i) => i.status === "active");
  return (active.find((i) => i.id === "nursing_home") ?? active[0]).id;
};
const industryLabel = (id) => state.meta.industries.find((i) => i.id === id)?.label ?? id;
const statusLabel = (id) => state.meta.statuses.find((s) => s.id === id)?.label ?? id;

function renderChips() {
  // One industry at a time by default (a dropdown), with "All industries" as an option.
  const box = $("industries");
  const active = state.meta.industries.filter((i) => i.status === "active");
  const current = state.industries.size === 1 ? [...state.industries][0] : "all";
  const fmt = (n) => n.toLocaleString();
  box.innerHTML = `<select id="industry-select" aria-label="Industry">
    ${active.map((i) => `<option value="${esc(i.id)}"${current === i.id ? " selected" : ""}>${esc(i.label)} (${fmt(i.total)})</option>`).join("")}
    <option value="all"${current === "all" ? " selected" : ""}>All industries (${fmt(active.reduce((n, i) => n + i.total, 0))})</option>
    ${state.meta.industries.filter((i) => i.status !== "active").map((i) => `<option value="" disabled title="Source: ${esc(i.source)}">${esc(i.label)}: coming soon</option>`).join("")}
  </select>`;
  $("industry-select").addEventListener("change", (e) => {
    state.industries = e.target.value === "all" ? new Set(active.map((i) => i.id)) : new Set([e.target.value]);
    update();
  });
  const st = $("states");
  st.innerHTML = "";
  if (state.meta.regions.length > 1) {
    for (const r of state.meta.regions) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "chip";
      b.setAttribute("aria-pressed", String(state.states.has(r.state)));
      b.textContent = r.name;
      b.addEventListener("click", () => {
        state.states.has(r.state) ? state.states.delete(r.state) : state.states.add(r.state);
        b.setAttribute("aria-pressed", String(state.states.has(r.state)));
        update();
      });
      st.append(b);
    }
  }
  $("state-block").hidden = state.meta.regions.length < 2;
  $("legend").innerHTML = state.meta.statuses
    .map((s) => `<span><i class="dot" style="background:${STATUS_COLORS[s.id]}"></i>${esc(s.label)}</span>`).join("");
}

function renderStatuses(counts) {
  $("statuses").innerHTML = state.meta.statuses.map((s) => `
    <label class="status" title="${esc(STATUS_HELP[s.id] ?? "")}">
      <input type="checkbox" data-s="${s.id}" ${state.statuses.has(s.id) ? "checked" : ""}>
      <i class="dot" style="background:${STATUS_COLORS[s.id]}"></i>${esc(s.label)}
      <span class="count">${counts[s.id] ?? 0}</span>
    </label>`).join("");
  $("statuses").querySelectorAll("input").forEach((cb) => cb.addEventListener("change", () => {
    cb.checked ? state.statuses.add(cb.dataset.s) : state.statuses.delete(cb.dataset.s);
    update();
  }));
}

// --- ZIP filter (separate from the search box) ---
const miles = (a, b) => {  // great-circle distance in miles
  const rad = Math.PI / 180, dLat = (b[0] - a[0]) * rad, dLon = (b[1] - a[1]) * rad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(a[0] * rad) * Math.cos(b[0] * rad) * Math.sin(dLon / 2) ** 2;
  return 3958.8 * 2 * Math.asin(Math.sqrt(h));
};

function matchesZip(r) {
  if (!state.zip) return true;
  if (state.zip.length < 5) return r.zip.startsWith(state.zip);          // "441" = every 441xx ZIP
  if (!state.dist || !state.zipCenter) return r.zip === state.zip;       // this ZIP only (or an unknown ZIP)
  return r.zip === state.zip || miles(state.zipCenter, [r.lat, r.lon]) <= state.dist;
}

// Set the ZIP and radius; move the map only when asked (typing a new ZIP), never when restoring a link.
function setZip(zip, dist, flyTo) {
  state.zip = (zip ?? "").replace(/\D/g, "").slice(0, 5);
  state.dist = Number(dist) || 0;
  state.zipCenter = state.zip.length === 5 ? state.zips[state.zip] ?? null : null;
  $("zip").value = state.zip;
  $("zip-dist").value = String(state.dist);
  const note = $("zip-note");
  if (state.zip.length === 5 && !state.zipCenter) note.textContent = "That ZIP is outside the loaded states, so only exact matches are shown.";
  else if (state.zip && state.zip.length < 5) note.textContent = `Showing every ZIP that starts with ${state.zip}.`;
  else note.textContent = "";
  if (flyTo && state.zipCenter && state.map) {
    const z = state.dist ? ({ 5: 11.5, 10: 10.5, 25: 9.2, 50: 8.2 }[state.dist] ?? 10) : 12;
    state.map.jumpTo({ center: [state.zipCenter[1], state.zipCenter[0]], zoom: z });
  }
}

function matchesText(r) {
  if (!state.q) return true;
  const hay = `${r.name} ${r.city} ${r.zip} ${r.parent ?? ""} ${r.chain} ${r.owners.join(" ")}`.toLowerCase();
  return state.q.split(/\s+/).every((t) => hay.includes(t));
}

function update() {
  // Status counts reflect the industry + text filters but not the status filter itself.
  const base = state.rows.filter((r) => state.industries.has(r.industry) && state.states.has(r.state) && (state.showClosed || !r.closure_note) && matchesZip(r) && matchesText(r));
  const counts = {};
  base.forEach((r) => { counts[r.status] = (counts[r.status] ?? 0) + 1; });
  const shown = base.filter((r) => state.statuses.has(r.status));
  renderStatuses(counts);
  renderSummary(base, counts, shown);
  renderList(shown);
  updateMap(shown);
  writeHash();
}

function renderSummary(base, counts, shown) {
  const hidden = state.showClosed ? 0 : state.rows.filter((r) => r.closure_note && state.industries.has(r.industry) && state.states.has(r.state) && matchesZip(r) && matchesText(r)).length;
  const total = base.length || 1;
  const bar = state.meta.statuses.filter((s) => counts[s.id])
    .map((s) => `<i style="width:${(counts[s.id] / total) * 100}%;background:${STATUS_COLORS[s.id]}" title="${esc(s.label)}: ${counts[s.id]}"></i>`).join("");
  const pe = (counts.pe ?? 0) + (counts.possible_pe ?? 0);
  $("summary").innerHTML = base.length
    ? `<b>${shown.length}</b> of ${base.length} facilities shown · <b>${pe}</b> flagged as PE or possible PE (${Math.round((pe / total) * 100)}%)<div class="bar">${bar}</div>${hidden ? `<div>${hidden} possibly closed hidden</div>` : ""}`
    : "No facilities match these filters.";
}

function renderList(shown) {
  // PE first, then possible PE, then by name, so the interesting rows are at the top.
  const sorted = [...shown].sort((a, b) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status) || a.name.localeCompare(b.name));
  $("results").innerHTML = sorted.slice(0, LIST_LIMIT).map((r) => `
    <li><button type="button" data-id="${esc(r.id)}">
      <div class="r-name">${esc(r.name)}</div>
      <div class="r-sub">${esc(industryLabel(r.industry))} · ${esc(r.city)}${r.parent ? ` · ${esc(r.parent)}` : ""}</div>
      <div class="r-tag"><i class="dot" style="background:${STATUS_COLORS[r.status]}"></i>${esc(statusLabel(r.status))}</div>
    </button></li>`).join("") +
    (sorted.length > LIST_LIMIT ? `<li class="more">Showing the first ${LIST_LIMIT}. Use the filters or search to narrow.</li>` : "");
  $("results").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => openCard(state.byId.get(b.dataset.id), true)));
}

// Closing updates the URL directly (the dialog "close" event is only a backup, e.g. for the Esc key).
function closeCard() { if ($("card").open) $("card").close(); state.selected = null; writeHash(); }
function closeAbout() { if ($("about").open) $("about").close(); state.aboutOpen = false; writeHash(); }

function openCard(r, fly) {
  if (!r) return;
  const dl = [
    ["Industry", industryLabel(r.industry)],
    ["Address", `${r.address}, ${r.city}, ${r.state} ${r.zip}`],
    r.phone && ["Phone", r.phone],
    r.pe_sponsor && ["PE sponsor", r.pe_sponsor],
    r.size && ["Size", `${r.size} ${r.size_unit}`],
    r.rating && ["CMS rating", `${r.rating} of 5 stars`],
    ["Profit status", r.profit_status],
    r.geo_precision === "zip" && ["Map pin", "Approximate (ZIP centroid)"],
    r.place_confidence != null && r.place_confidence < 0.5 && ["Listing", "Low-confidence listing (the business may have closed, moved or been renamed)"],
    r.closure_note && ["May have closed", r.closure_note],
    r.change_note && ["Recent change", r.change_note],
    r.review_lead && ["Review lead", `Legal pages give a contact outside this practice's state: “${r.review_lead}”`],
  ].filter(Boolean).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("") + websiteRow(r);
  $("card-body").innerHTML = `
    <h2 id="card-title">${esc(r.name)}</h2>
    <span class="badge" style="background:${STATUS_COLORS[r.status]}">${esc(statusLabel(r.status))}</span>
    <p class="evidence">${esc(r.evidence)}</p>
    <dl>${dl}</dl>${ownersHtml(r)}`;
  $("card-body").querySelectorAll(".owner-link").forEach((b) => b.addEventListener("click", () => { closeCard(); openOwner(b.dataset.e); }));
  state.selected = r.id;
  if (!$("card").open) $("card").showModal();
  writeHash();
  if (fly && state.map) state.map.jumpTo({ center: [r.lon, r.lat], zoom: Math.max(state.map.getZoom(), 12) });
}

// Practice website as a link (http/https only; opens in a new tab without leaking the referrer).
function websiteRow(r) {
  if (!r.website) return "";
  const url = /^https?:\/\//i.test(r.website) ? r.website : `https://${r.website}`;
  let host;
  try { host = new URL(url).hostname.replace(/^www\./, ""); } catch { return ""; }
  return `<dt>Website</dt><dd><a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(host)}</a>${r.website_source ? ` <span class="own-meta">(inferred from ${esc(r.website_source)})</span>` : ""}</dd>`;
}

const ROLE = { owner: "Owner", manager: "Managing", affiliate: "Affiliated party", other: "Other role" };

// "Name · Nursing homes 12 · Dialysis 2": the industries an owner appears in, next to its name.
function indTags(ent) {
  return Object.entries(ent.industries).sort((a, b) => b[1] - a[1])
    .map(([i, n]) => `<span class="ind-tag">${esc(industryLabel(i))} ${n}</span>`).join("");
}

// Tiny stacked bar of an owner's facilities by ownership status, in the status colors.
function miniBar(ent) {
  const seg = state.meta.statuses.filter((s) => ent.statuses[s.id])
    .map((s) => `<i style="flex:${ent.statuses[s.id]};background:${STATUS_COLORS[s.id]}" title="${esc(s.label)}: ${ent.statuses[s.id]}"></i>`).join("");
  return `<span class="mini" aria-hidden="true">${seg}</span>`;
}

function ownerLink(e, name) {
  const ent = state.owners[e];
  return ent ? `<button type="button" class="owner-link" data-e="${esc(e)}">${esc(name)}</button>${indTags(ent)}${miniBar(ent)}` : esc(name);
}

function ownersHtml(r) {
  const meta = (roles, pct, since) => [[...new Set(roles)].join(", "), pct != null ? `${pct}% owned` : null, since ? `since ${since}` : null].filter(Boolean).join(" · ");
  const merge = (list) => {  // one entry per owner, with every role it holds
    const m = new Map();
    for (const o of list) {
      const x = m.get(o.e) ?? { o, roles: [], pct: null };
      x.roles.push(ROLE[o.role]);
      if (o.pct != null) x.pct = o.pct;
      m.set(o.e, x);
    }
    return [...m.values()];
  };
  // Group owners under their parent company. A facility can sit under its CMS chain
  // and also under a family reached only through an owner (a different parent).
  const parentOf = (o) => state.owners[o.e]?.parent;
  const extra = [...new Set(r.owners.map(parentOf).filter((p) => p && p !== r.parent_e))];
  const direct = merge(r.owners.filter((o) => o.e !== r.parent_e && !parentOf(o)));
  const group = (p, label) => {
    const kids = merge(r.owners.filter((o) => o.e !== p && parentOf(o) === p));
    const ent = state.owners[p];
    const nested = kids.length
      ? `<ul class="via">${kids.map(({ o, roles, pct }) => `<li><span class="via-label">Owned through</span> ${ownerLink(o.e, o.n)}<span class="own-meta">${esc(meta(roles, pct, o.since))}</span></li>`).join("")}</ul>` : "";
    return `<li>${ownerLink(p, ent.name)}<span class="own-meta">${label}${ent.sponsor ? ` · ${esc(sponsorText(ent.sponsor))}` : ""}</span>${nested}</li>`;
  };
  const items = [];
  if (r.parent_e && state.owners[r.parent_e]) items.push(group(r.parent_e, "Operator / parent"));
  for (const p of extra) if (state.owners[p]) items.push(group(p, "Parent company (through an owner)"));
  for (const { o, roles, pct } of direct) {
    items.push(`<li>${ownerLink(o.e, o.n)}<span class="own-meta">${esc(meta(roles, pct, o.since))}</span></li>`);
  }
  return items.length ? `<h3>Owners and operators</h3><ul class="owners">${items.join("")}</ul>` : "";
}

const sponsorText = (sp) => (sp.reviewed ? `Backed by ${sp.name}` : `Reportedly backed by ${sp.name} (not yet reviewed)`);

function openOwner(e) {
  const ent = state.owners[e];
  if (!ent) return;
  const total = ent.total;
  const inds = Object.entries(ent.industries).sort((a, b) => b[1] - a[1]);
  const color = (id) => state.meta.industries.find((i) => i.id === id)?.color ?? "#64748b";
  const stat = state.meta.statuses.filter((s) => ent.statuses[s.id])
    .map((s) => `<div class="stat-row"><i class="dot" style="background:${STATUS_COLORS[s.id]}"></i>${esc(s.label)}<span class="count">${ent.statuses[s.id]}</span></div>`).join("");
  const fac = ent.ids.map((id) => state.byId.get(id)).filter(Boolean)
    .sort((a, b) => a.industry.localeCompare(b.industry) || a.name.localeCompare(b.name));
  const children = (ent.children ?? []).map((c) => [c, state.owners[c]]).filter(([, v]) => v);
  const kids = children.length
    ? `<h3>Companies under ${esc(ent.name)}</h3><ul class="owners">${children.map(([c, v]) => `<li>${ownerLink(c, v.name)}</li>`).join("")}</ul>` : "";
  const up = ent.parent && state.owners[ent.parent]
    ? `<p class="note part-of">Part of ${ownerLink(ent.parent, state.owners[ent.parent].name)}</p>` : "";
  const FLAG = { private_equity: "a private equity company", investment_firm: "an investment firm", reit: "a REIT", holding_company: "a holding company", management_company: "a management services company", chain_office: "a chain home office" };
  const flagNote = (ent.flags ?? []).length
    ? `<p class="note">Reports to CMS that it is ${ent.flags.map((f) => FLAG[f]).join(", ")} (self-reported).</p>` : "";
  const natInd = Object.entries(ent.nat ?? {}).sort((a, b) => b[1] - a[1]);
  const natNote = natInd.length
    ? `<h3>Nationwide (CMS owner records)</h3><div class="stat-row">${natInd.map(([i, n]) => `${esc(industryLabel(i))} <b>${n}</b>`).join(" · ")}</div>` : "";
  const nat = ent.national && ent.national > total ? `<p class="note">CMS lists ${ent.national} facilities in this chain nationwide; the counts here cover only the states loaded (${state.meta.regions.map((r) => r.name).join(", ")}).</p>` : "";
  $("owner-body").innerHTML = `
    <h2>${esc(ent.name)}</h2>
    <div class="kind">${ent.kind === "owner" ? "Owner named in CMS ownership filings" : "Operator / chain"} · ${total} ${total === 1 ? "facility" : "facilities"} in the data</div>
    ${up}${flagNote}${ent.sponsor ? `<p class="note">${esc(sponsorText(ent.sponsor))}</p>` : ""}${nat}${natNote}${kids}
    <h3>By industry</h3>
    ${inds.map(([i, n]) => `<div class="ind-row"><span>${esc(industryLabel(i))}</span><b>${n}</b><span class="track"><i style="width:${(n / total) * 100}%;background:${color(i)}"></i></span></div>`).join("")}
    <h3>By ownership status</h3>${stat}
    <h3>Facilities</h3>
    <ul class="fac-list">${fac.map((f) => `<li><button type="button" data-id="${esc(f.id)}"><i class="dot" style="background:${STATUS_COLORS[f.status]}"></i> ${esc(f.name)}<span class="sub"> ${esc(industryLabel(f.industry))} · ${esc(f.city)} · ${esc(statusLabel(f.status))}</span></button></li>`).join("")}</ul>`;
  $("owner-body").querySelectorAll(".owner-link").forEach((b) => b.addEventListener("click", () => openOwner(b.dataset.e)));
  $("owner-body").querySelectorAll("button[data-id]").forEach((b) => b.addEventListener("click", () => openCard(state.byId.get(b.dataset.id), true)));
  $("owner").hidden = false;
  $("owner").scrollTop = 0;
  state.owner = e;
  writeHash();
}

// Plain-language status definitions for the "About this data" dialog (the labels and colors come from the data).
const STATUS_DEFS = {
  pe: "A person has reviewed the evidence and confirmed a private-equity sponsor. (None yet.)",
  possible_pe: "Evidence points to private equity but has not been reviewed: a known or reported sponsor from our research list, or an owner that tells CMS it is a private equity company.",
  possible_parent: "A lead that the practice belongs to a chain or has an outside owner: it shares a website with other locations, its own legal pages name another company, or the national provider registry shows a parent or out-of-state office. Check the evidence line.",
  corporate: "Part of a known multi-location chain or operator, with no private-equity sponsor established.",
  independent: "No chain, parent or outside owner found. For dentists and vets this is low confidence (absence of evidence, not proof).",
  nonprofit: "Listed by CMS as a nonprofit or government operator.",
  unknown: "We could not read enough to judge (no website, a site that blocks or won't load, or no registry record).",
};

function initAbout() {
  const m = state.meta;
  const fmt = (n) => n.toLocaleString();
  $("about-industries").querySelector("tbody").innerHTML = m.industries.filter((i) => i.status === "active").map((i) => `
    <tr><td>${esc(i.label)}</td><td>${fmt(i.total)}</td><td>${esc(i.source)}</td><td>${esc(i.ownership_signal ?? "")}</td></tr>`).join("") +
    m.industries.filter((i) => i.status !== "active").map((i) => `<tr><td>${esc(i.label)}</td><td>—</td><td colspan="2">Planned: ${esc(i.source)}</td></tr>`).join("");
  $("about-statuses").querySelector("tbody").innerHTML = m.statuses.map((s) => `
    <tr><td><i class="dot" style="background:${STATUS_COLORS[s.id]}"></i>${esc(s.label)}</td><td>${esc(STATUS_DEFS[s.id] ?? "")}</td></tr>`).join("");
  const removed = Object.values(m.excluded ?? {}).reduce((a, b) => a + b, 0);
  $("about-fresh-note").textContent = `This build is dated ${m.built} and covers ${m.regions.map((r) => r.name).join(" and ")}. ${removed ? `${fmt(removed)} listings were removed as not being clinics. ` : ""}`
    + `${m.unplaced} facilit${m.unplaced === 1 ? "y" : "ies"} could not be placed on the map. The data is rebuilt by hand from the sources above, not live.`;
  $("about-btn").addEventListener("click", () => { $("about").showModal(); $("about-body").scrollTop = 0; state.aboutOpen = true; writeHash(); });
  $("about").addEventListener("close", () => { state.aboutOpen = false; writeHash(); });
  $("about-close").addEventListener("click", closeAbout);
  $("about").addEventListener("click", (e) => { if (e.target === $("about")) closeAbout(); });  // click the backdrop
  $("about-body").addEventListener("click", (e) => {  // in-dialog table of contents
    const a = e.target.closest('a[href^="#about-"]');
    if (a) { e.preventDefault(); $(a.getAttribute("href").slice(1))?.scrollIntoView({ behavior: "smooth", block: "start" }); }
  });
}

const geojson = (rows) => ({
  type: "FeatureCollection",
  features: rows.map((r) => ({ type: "Feature", geometry: { type: "Point", coordinates: [r.lon, r.lat] }, properties: { id: r.id, status: r.status } })),
});

function initMap() {
  // One state uses its configured view; several fit the extent of the loaded facilities.
  const regions = state.meta.regions;
  const [lon, lat, zoom] = regions[0].view;
  const center = [lon, lat];
  const map = new maplibregl.Map({ container: "map", style: STYLE, center, zoom });
  if (regions.length > 1 && state.rows.length) {
    // Fit the loaded facilities in view (computed by hand: fitBounds is unreliable before the first layout).
    const lons = state.rows.map((r) => r.lon), lats = state.rows.map((r) => r.lat);
    const [w0, e0, s0, n0] = [Math.min(...lons), Math.max(...lons), Math.min(...lats), Math.max(...lats)];
    const el = $("map"), wpx = el.clientWidth || 700, hpx = el.clientHeight || 600;
    const zLon = Math.log2((wpx * 360) / (512 * (e0 - w0)));
    const zLat = Math.log2((hpx * 180) / (512 * (n0 - s0) * 1.35));
    map.jumpTo({ center: [(w0 + e0) / 2, (s0 + n0) / 2], zoom: Math.min(zLon, zLat) - 0.25 });
  }
  const fromUrl = parseMap(state.initial.get("map"));  // a shared link's own view always wins
  if (fromUrl) map.jumpTo(fromUrl);
  state.map = map;
  let moveTimer;
  map.on("moveend", () => { clearTimeout(moveTimer); moveTimer = setTimeout(writeHash, 250); });  // pan/zoom -> URL
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
  // Reopen the facility card / owner panel / About dialog named in the link now; this does not wait for the basemap.
  applySelection(state.initial);
  state.ready = true;
  writeHash();
  map.on("load", () => {
    map.addSource("facilities", { type: "geojson", data: geojson([]) });
    const color = ["match", ["get", "status"], ...Object.entries(STATUS_COLORS).flat(), "#a8a29e"];
    map.addLayer({
      id: "facilities", type: "circle", source: "facilities",
      layout: { "circle-sort-key": ["match", ["get", "status"], "pe", 5, "possible_pe", 4, "possible_parent", 3, 1] },
      paint: {
        "circle-color": color, "circle-opacity": 0.85,
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 5, 3, 10, 6, 14, 9],
        "circle-stroke-color": "#fff", "circle-stroke-width": 1,
      },
    });
    map.on("click", "facilities", (e) => openCard(state.byId.get(e.features[0].properties.id), false));
    map.on("mouseenter", "facilities", () => { map.getCanvas().style.cursor = "pointer"; });
    map.on("mouseleave", "facilities", () => { map.getCanvas().style.cursor = ""; });
    state.mapReady = true;
    update();
  });
}

const updateMap = (shown) => { if (state.mapReady) state.map.getSource("facilities").setData(geojson(shown)); };

// ALL view state lives in the URL (as in healthcare-map): filters, search, the map position and zoom, the open
// facility card, the open owner panel and the About dialog. A copied link reproduces the exact view. Parameters
// are in the hash so updating them never reloads the page or hits the server:
//   #i=<industry|all>&st=<states>&s=<statuses>&q=<text>&c=1&map=<lat>,<lng>,<zoom>&f=<facility id>&o=<owner>&about=1
// (a plain ?query string is read too, so a link written either way works).
const urlParams = () => new URLSearchParams(location.hash.length > 1 ? location.hash.slice(1) : location.search.slice(1));

function writeHash() {
  if (!state.meta || !state.ready) return;
  const active = state.meta.industries.filter((i) => i.status === "active");
  const p = new URLSearchParams();
  if (state.industries.size === active.length) p.set("i", "all");
  else if (!(state.industries.size === 1 && state.industries.has(defaultIndustry(state.meta)))) p.set("i", [...state.industries].join(","));
  if (state.states.size !== state.meta.regions.length) p.set("st", [...state.states].join(","));
  if (state.statuses.size !== state.meta.statuses.length) p.set("s", [...state.statuses].join(","));
  if (state.showClosed) p.set("c", "1");
  if (state.q) p.set("q", state.q);
  if (state.zip) p.set("zip", state.zip);
  if (state.zip && state.dist) p.set("dist", String(state.dist));
  if (state.map) {
    const c = state.map.getCenter();
    p.set("map", `${c.lat.toFixed(4)},${c.lng.toFixed(4)},${state.map.getZoom().toFixed(1)}`);
  }
  if (state.selected) p.set("f", state.selected);
  if (state.owner) p.set("o", state.owner);
  if (state.aboutOpen) p.set("about", "1");
  const hash = p.toString() ? `#${p}` : "";
  state.lastHash = hash;
  history.replaceState(null, "", location.pathname + (hash || ""));
}

// Filters and search from the URL; anything absent returns to its default (so editing the link works too).
function applyFilters(p) {
  const active = new Set(state.meta.industries.filter((i) => i.status === "active").map((i) => i.id));
  const ids = p.get("i") === "all" ? [...active] : (p.get("i") ?? "").split(",").filter((x) => active.has(x));
  state.industries = new Set(ids.length ? ids : [defaultIndustry(state.meta)]);
  state.statuses = p.has("s") ? new Set(p.get("s").split(",")) : new Set(state.meta.statuses.map((s) => s.id));
  const sts = (p.get("st") ?? "").split(",").filter((x) => state.meta.regions.some((r) => r.state === x));
  state.states = new Set(sts.length ? sts : state.meta.regions.map((r) => r.state));
  state.showClosed = p.get("c") === "1";
  $("show-closed").checked = state.showClosed;
  state.q = p.get("q") ?? "";
  $("q").value = state.q;
  setZip(p.get("zip"), p.get("dist"), false);  // a link's own map position wins, so no fly here
  renderChips();
}

const parseMap = (v) => {
  const m = (v ?? "").split(",").map(Number);
  return m.length === 3 && m.every(Number.isFinite) ? { center: [m[1], m[0]], zoom: m[2] } : null;
};

// Map position, selected facility, owner panel and About dialog from the URL (once the map exists).
function applySelection(p) {
  const view = parseMap(p.get("map"));
  if (view && state.map) state.map.jumpTo(view);
  const f = p.get("f");
  if (f && state.byId.has(f)) { if (state.selected !== f || !$("card").open) openCard(state.byId.get(f), false); }
  else if ($("card").open) closeCard();
  const o = p.get("o");
  if (o && state.owners[o]) { if (state.owner !== o) openOwner(o); }
  else if (!$("owner").hidden) { $("owner").hidden = true; state.owner = null; }
  const wantAbout = p.get("about") === "1";
  if (wantAbout && !$("about").open) { $("about").showModal(); state.aboutOpen = true; }
  else if (!wantAbout && $("about").open) closeAbout();
}

function readHash() {
  applyFilters(state.initial);
  update();
}

window.addEventListener("hashchange", () => {  // a pasted/edited link or back-forward in the same tab
  if (!state.meta || location.hash === state.lastHash) return;
  const p = urlParams();
  applyFilters(p);
  update();
  applySelection(p);
});

main().catch((e) => { $("summary").textContent = `Could not load data: ${e.message}`; });
