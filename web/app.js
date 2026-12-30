// PE Tracker — static front end. Data is split by area, like healthcare-map:
//   data/overview.json   one entry per 3-digit ZIP prefix with counts; draws the zoomed-out map
//   data/z3/{zip3}.json  the full facility rows for one ZIP prefix, fetched only for the area on screen
//   data/owners.json     owners and chains, fetched the first time one is needed
// Zoomed out the map shows one circle per ZIP area; zoomed in it shows facilities. Filters apply to both.
"use strict";

// The filter groups statuses: PE-backed, corporate chains and outside-owned places read as one kind
// ("chain or outside-owned"), and "needs review" is a separate flag on the unreviewed leads.
const GROUPS = [
  { id: "chain", label: "Chain, PE-backed or outside-owned", color: "#dc2626", members: ["pe", "possible_pe", "possible_parent", "corporate"],
    help: "Part of a chain, owned by a private equity firm, or run by an outside company (reviewed or still a lead). Open a place to see which, and the evidence." },
  { id: "local_group", label: "Local group (one city or area)", color: "#0d9488", members: ["local_group"],
    help: "Several locations that share a website, registry parent or signer, all in one city or within about 10 miles of each other, with no sign of an outside owner" },
  { id: "employee_owned", label: "Employee-owned (ESOP)", color: "#db2777", members: ["employee_owned"], help: "Reviewed: owned by its employees (for example an ESOP), not private equity" },
  { id: "independent", label: "Independent", color: "#16a34a", members: ["independent"], help: "We found no chain, parent or outside owner. Absence of evidence, not proof." },
  { id: "nonprofit", label: "Nonprofit / government", color: "#0ea5e9", members: ["nonprofit"], help: "Listed as nonprofit or government" },
  { id: "unknown", label: "Ownership not yet checked", color: "#a8a29e", members: ["unknown"], help: "We could not read enough to judge" },
];
const NEEDS_REVIEW = new Set(["possible_pe", "possible_parent"]);  // unreviewed leads
const CHAIN = new Set(GROUPS[0].members);
const STATUS_COLORS = {};
GROUPS.forEach((g) => g.members.forEach((s) => { STATUS_COLORS[s] = g.color; }));
const REVIEW_COLOR = "#f59e0b";
const STATUS_HELP = {
  pe: "Verified private-equity owner",
  possible_pe: "Name looks like an investment vehicle; unconfirmed",
  possible_parent: "The practice's own legal pages name an outside company that may own or run it; a lead, not a finding",
  employee_owned: "Reviewed: owned by its employees (for example an ESOP), not private equity",
  local_group: "Several locations that share a website, registry parent or signer, all in one city or within about 10 miles of each other, with no sign of an outside owner",
};
const STATUS_ORDER = ["pe", "possible_pe", "possible_parent", "local_group", "corporate", "employee_owned", "independent", "nonprofit", "unknown"];
const reviewTag = `<span class="needs-review">Needs review</span>`;
const LIST_LIMIT = 60;
const DETAIL_ZOOM = 8;  // below this: ZIP-area circles from overview.json; at or above: facilities from the area files

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const state = { meta: null, owners: {}, rows: [], industries: new Set(), statuses: new Set(), reviewOnly: false, states: new Set(), showClosed: false, selected: null, owner: null, aboutOpen: false, lastHash: "", zips: {}, zip: "", dist: 0, zipCenter: null, ready: false, initial: null, q: "", map: null, mapReady: false, byId: new Map(),
  overview: {}, shards: new Map(), loading: new Set(), ownersPromise: null, selectedZ3: "", ownerHits: [] };

const dataUrl = (name) => `data/${name}?v=${state.meta.version}`;

async function main() {
  state.initial = urlParams();  // the link as opened; the URL is not rewritten until the map is ready
  // meta.json always revalidates; it carries the build version, which every other data file is requested with, so a
  // rebuild is never served as new app + old cached data.
  const meta = await fetch("data/meta.json", { cache: "no-cache" }).then((r) => r.json());
  state.meta = meta;
  const [overview, zips] = await Promise.all([
    fetch(dataUrl("overview.json")).then((r) => r.json()),
    fetch(dataUrl("zips.json")).then((r) => r.json()).catch(() => ({})),
  ]);
  state.zips = zips;
  state.overview = overview;
  state.industries.add(defaultIndustry(meta));
  meta.statuses.forEach((s) => state.statuses.add(s.id));
  meta.regions.forEach((r) => state.states.add(r.state));
  $("area-name").textContent = meta.regions.map((r) => r.name).join(" · ");
  $("data-meta").textContent = `Each place, owner and chain shows its own date. This copy of the site's data was put together ${fmtDate(meta.built)}. ${meta.unplaced} facilit${meta.unplaced === 1 ? "y" : "ies"} could not be placed on the map.${Object.keys(meta.excluded ?? {}).length ? ` ${Object.values(meta.excluded).reduce((a, b) => a + b, 0)} listings were removed because they are not dental or veterinary clinics (puppy sellers, labs, groomers and similar).` : ""}`;
  $("ai-view").innerHTML = aiBoxHtml();
  aiBind($("ai-view").querySelector(".ai-copy"));
  readHash();
  initMap();
  $("zip").addEventListener("input", (e) => { setZip(e.target.value, $("zip-dist").value, true); update(); });
  $("zip-dist").addEventListener("change", (e) => { setZip($("zip").value, e.target.value, true); update(); });
  $("show-closed").addEventListener("change", (e) => { state.showClosed = e.target.checked; update(); });
  $("q").addEventListener("input", (e) => { state.q = e.target.value.trim().toLowerCase(); update(); if (state.q.length >= 3) ensureOwners().then(update); });
  $("card-close").addEventListener("click", closeCard);
  $("card").addEventListener("close", () => { state.selected = null; state.selectedZ3 = ""; writeHash(); });
  initAbout();
  $("owner-close").addEventListener("click", () => { $("owner").hidden = true; state.owner = null; writeHash(); });
  // On a phone the owner panel is a popup: a tap on the dimmed page behind it closes it (and does nothing else).
  document.addEventListener("click", (e) => {
    if ($("owner").hidden || !matchMedia("(max-width: 800px)").matches) return;
    if ($("owner").contains(e.target) || e.target.closest(".owner-link, dialog")) return;
    e.stopPropagation(); e.preventDefault();
    $("owner-close").click();
  }, true);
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
    ${active.map((i) => `<option value="${esc(i.id)}"${current === i.id ? " selected" : ""}>${esc(i.label)}</option>`).join("")}
    <option value="all"${current === "all" ? " selected" : ""}>All industries</option>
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
  $("legend").innerHTML = GROUPS.map((g) => `<span><i class="dot" style="background:${g.color}"></i>${esc(g.label)}</span>`).join("")
    + `<span><i class="dot ring" style="border-color:${REVIEW_COLOR}"></i>Needs review</span>`;
}

function renderStatuses(counts) {
  const have = new Set(state.meta.statuses.map((s) => s.id));
  const groups = GROUPS.map((g) => ({ ...g, members: g.members.filter((m) => have.has(m)) })).filter((g) => g.members.length);
  const review = [...NEEDS_REVIEW].reduce((a, s) => a + (counts[s] ?? 0), 0);
  $("statuses").innerHTML = groups.map((g) => `
    <label class="status" title="${esc(g.help)}">
      <input type="checkbox" data-g="${g.id}" ${g.members.some((m) => state.statuses.has(m)) ? "checked" : ""}>
      <i class="dot" style="background:${g.color}"></i>${esc(g.label)}
      <span class="count">${g.members.reduce((a, s) => a + (counts[s] ?? 0), 0)}</span>
    </label>`).join("") + `
    <label class="status review" title="Show only places whose ownership is still an unreviewed lead: a possible PE sponsor or a possible chain or outside owner">
      <input type="checkbox" id="review-only" ${state.reviewOnly ? "checked" : ""}>
      <i class="dot ring" style="border-color:${REVIEW_COLOR}"></i>Only places that need review
      <span class="count">${review}</span>
    </label>`;
  $("statuses").querySelectorAll("input[data-g]").forEach((cb) => cb.addEventListener("change", () => {
    const g = GROUPS.find((x) => x.id === cb.dataset.g);
    g.members.forEach((m) => (cb.checked ? state.statuses.add(m) : state.statuses.delete(m)));
    update();
  }));
  $("review-only").addEventListener("change", (e) => { state.reviewOnly = e.target.checked; update(); });
}

// --- The date of every entry (lab rule 38) ---
// meta.dates (pipeline/dates.py) says when each source was copied, the date the source gives its own file, when each
// known chain was reviewed, and which websites were read from an old Internet Archive copy. "Updated" is the day a
// script copied the source; "Reviewed" is the date on the review of who owns the chain. An entry with neither says
// "Not checked yet"; the build date is never used in its place.
const NO_DATE = "Not checked yet";
const SOURCE_NAMES = {
  cms_nursing_home: "CMS nursing home file", cms_dialysis: "CMS dialysis list", cms_hospice: "CMS hospice list", cms_home_health: "CMS home health list",
  owners_nursing_home: "CMS nursing home owner records", owners_hospice: "CMS hospice owner records", owners_home_health: "CMS home health owner records",
  overture: "Overture Maps listing", npi: "NPI registry", website: "practice website", il_licenses: "Illinois license records",
};
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const ymd = (d) => /^(\d{4})-(\d\d)-(\d\d)$/.exec(d ?? "")?.slice(1).map(Number);  // read as text: new Date() would shift it a day in US time zones
const fmtDate = (d) => { const p = ymd(d); return p ? `${MONTHS[p[1] - 1]} ${p[2]}, ${p[0]}` : ""; };
function fmtRange(a, b) {  // "Oct 2, 2026", "Oct 2–4, 2026", "Oct 30, 2026 – Jan 5, 2027"
  if (a === b) return fmtDate(a);
  const [x, y] = [ymd(a), ymd(b)];
  return x[0] === y[0] && x[1] === y[1] ? `${MONTHS[x[1] - 1]} ${x[2]}–${y[2]}, ${x[0]}` : `${fmtDate(a)} – ${fmtDate(b)}`;
}

const FIRM_MATCH = /^(Website text|CMS\/source name) “/;  // the place matched our list of known chains
const OWNER_SOURCES = { nursing_home: ["cms_nursing_home", "owners_nursing_home"], hospice: ["owners_hospice"], home_health: ["owners_home_health"], dialysis: ["cms_dialysis"] };

// Which sources a place's ownership status rests on, from the start of its evidence sentence (pipeline/classify.py).
// Without the sentence (the facility list of an owner), every source that status can come from.
function sourcesOf(industry, status, evidence) {
  const listed = status === "nonprofit" || status === "independent";
  if (industry === "dialysis") return ["cms_dialysis"];
  if (industry === "nursing_home") {
    return (evidence ? /^(Listed as|Part of the|No chain)/.test(evidence) : listed) ? ["cms_nursing_home"] : OWNER_SOURCES.nursing_home;
  }
  if (OWNER_SOURCES[industry]) {
    if (status === "nonprofit") return [`cms_${industry}`];
    return evidence && FIRM_MATCH.test(evidence) ? [`cms_${industry}`, ...OWNER_SOURCES[industry]] : OWNER_SOURCES[industry];
  }
  if (!evidence) {
    if (status === "unknown" || !status) return [];
    return status === "possible_parent" || status === "local_group" ? ["overture", "website", "npi"] : listed ? ["website", "npi"] : ["overture", "website"];
  }
  const e = evidence.replace(/^\d+ locations that share [^]*? no sign of an outside owner\. \(/, "");
  if (/^(Website text|Practice pages say|Its website links|Checked )/.test(e)) return ["website"];
  if (/^Shares the website/.test(e)) return ["overture", "website"];
  if (/^CMS\/source name/.test(e)) return ["overture"];
  if (/^(Registry \(NPI|(No website|Its website could not be read)\. Regist)/.test(e)) return ["npi"];
  const inherited = /^Same (?:phone number|street address) as “[^]*?”, which is flagged \([^:]*: ([^]*)/.exec(e);
  if (inherited) return [...new Set(["overture", ...sourcesOf(industry, "possible_parent", inherited[1])])];
  return [];
}

// "Updated Oct 2, 2026 (practice website)". place: { id, read_on, states }; no states list means every state.
// either: the entry rests on at least one of these sources, but we can't say which.
function updatedText(meta, sources, place = {}, either = false) {
  const all = meta.dates?.sources ?? {}, groups = new Map();
  for (const id of sources) {
    const s = all[id] ?? {};
    const own = id === "website" && place.read_on;
    const days = own ? [own] : Object.entries(s.copied ?? {}).filter(([st]) => st === "US" || !place.states || place.states.includes(st)).map(([, d]) => d);
    const good = days.filter(ymd).sort();
    if (!good.length) continue;
    const saved = id === "website" ? meta.dates.archived?.[place.id] : undefined;
    const name = saved != null ? `Internet Archive copy of its website, saved ${fmtDate(saved) || "on an unknown date"}`
      : (SOURCE_NAMES[id] ?? id) + (ymd(s.as_of) ? ` dated ${fmtDate(s.as_of)}` : "");
    const when = fmtRange(good[0], good.at(-1));
    groups.set(when, [...(groups.get(when) ?? []), name]);
  }
  if (!groups.size) return "";
  return "Updated " + [...groups].map(([when, names]) => `${when} (${names.join(either ? " or " : "; ")})`).join(either ? " or " : "; ");
}
const joinDates = (...parts) => parts.filter(Boolean).join(" · ") || NO_DATE;

// The review of a known chain. The review covers the chain, not each place in it.
function chainReview(meta, r) {
  if (!["pe", "possible_pe", "corporate", "employee_owned"].includes(r.status) || !FIRM_MATCH.test(r.evidence ?? "")) return "";
  const c = Object.values(meta.dates?.chains ?? {}).find((x) => x.name === r.parent);
  if (!c) return "";
  if (!ymd(c.reviewed)) return "Chain not reviewed yet";
  return r.status === "possible_pe" ? "" : `Chain reviewed ${fmtDate(c.reviewed)}`;
}

function placeDate(meta, r) {
  const place = { id: r.id, read_on: r.read_on, states: r.state ? [r.state] : null };
  const own = updatedText(meta, sourcesOf(r.industry, r.status, r.evidence ?? ""), place) || NO_DATE;
  const license = /license/i.test(r.closure_note ?? "") && updatedText(meta, ["il_licenses"], place);  // about closing, not about who owns it
  return joinDates(chainReview(meta, r), own, license && `closing: ${license[0].toLowerCase()}${license.slice(1)}`);
}

const statesOf = (z3s) => {
  const st = [...new Set(z3s.flatMap((z) => (state.overview[z]?.n ?? []).map((n) => n[3])))];
  return st.length ? st : null;
};
// A place in an owner's list has no evidence sentence unless its area is already loaded.
function listedPlaceDate(meta, f) {
  const full = state.byId.get(f.id);
  if (full) return placeDate(meta, full);
  return joinDates(updatedText(meta, sourcesOf(f.industry, f.status, ""), { id: f.id, states: statesOf([f.z3]) }, !OWNER_SOURCES[f.industry]));
}

const reviewText = (meta, e, ent) => {
  const day = ent?.review?.date ?? meta.dates?.chains?.[e]?.reviewed;
  return ymd(day) ? `Reviewed ${fmtDate(day)}` : ent?.sponsor || meta.dates?.chains?.[e] ? "Not reviewed yet" : "";
};
// An owner or chain: its review, and when the records of its places were copied.
function ownerDate(meta, e, ent) {
  const facs = ent.facs ?? [], inds = Object.keys(ent.industries ?? {});
  const src = ent.kind === "owner" ? inds.flatMap((i) => OWNER_SOURCES[i] ?? []) : facs.flatMap(([, , industry, , status]) => sourcesOf(industry, status, ""));
  return joinDates(reviewText(meta, e, ent), updatedText(meta, [...new Set(src)], { states: statesOf(facs.map((f) => f[7])) }, inds.some((i) => !OWNER_SOURCES[i])));
}
// One owner named on a place's own record.
const ownerOnPlaceDate = (meta, e, ent, r) => joinDates(reviewText(meta, e, ent), updatedText(meta, OWNER_SOURCES[r.industry] ?? [], { states: r.state ? [r.state] : null }));
const whenHtml = (text) => `<span class="when">${esc(text)}</span>`;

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
  if (flyTo && state.zipCenter && state.map) state.map.jumpTo({ center: [state.zipCenter[1], state.zipCenter[0]], zoom: zipZoom() });
  else if (flyTo && state.zip.length >= 3 && state.zip.length < 5 && state.map && state.overview[state.zip.slice(0, 3)]) {
    // The first three digits name an area: go there, so its places load.
    const v = viewFor(state.overview[state.zip.slice(0, 3)].b, 0.1);
    state.map.jumpTo({ center: v.center, zoom: Math.max(v.zoom, DETAIL_ZOOM + 0.3) });
  }
}
const zipZoom = () => (state.dist ? ({ 5: 11.5, 10: 10.5, 25: 9.2, 50: 8.2 }[state.dist] ?? 10) : 12);

function matchesText(r) {
  if (!state.q) return true;
  const hay = `${r.name} ${r.city} ${r.zip} ${r.parent ?? ""} ${r.chain} ${r.owners.map((o) => o.n).join(" ")}`.toLowerCase();
  return state.q.split(/\s+/).every((t) => hay.includes(t));
}

const detailMode = () => !!state.map && state.map.getZoom() >= DETAIL_ZOOM;
const FLAGGED = CHAIN;

function inView(r) {
  const b = state.map?.getBounds();
  return !b || (r.lon >= b.getWest() && r.lon <= b.getEast() && r.lat >= b.getSouth() && r.lat <= b.getNorth());
}

function update() {
  const detail = detailMode();
  let counts = {}, shown = [], base = [], hidden = 0, areas = [];
  if (detail) {
    // Detail: the loaded facilities in view. Status counts ignore the status filter itself.
    const passes = (r) => state.industries.has(r.industry) && state.states.has(r.state) && matchesZip(r) && matchesText(r) && inView(r);
    base = state.rows.filter((r) => passes(r) && (state.showClosed || !r.closure_note));
    hidden = state.showClosed ? 0 : state.rows.filter((r) => passes(r) && r.closure_note).length;
    base.forEach((r) => { counts[r.status] = (counts[r.status] ?? 0) + 1; });
    shown = base.filter((r) => state.statuses.has(r.status) && (!state.reviewOnly || NEEDS_REVIEW.has(r.status)));
  } else {
    // Overview: counts per ZIP area from overview.json (search and ZIP filters apply once zoomed in).
    for (const [z3, o] of Object.entries(state.overview)) {
      let total = 0, flagged = 0;
      for (const [industry, status, closed, st, n] of o.n) {
        if (!state.industries.has(industry) || !state.states.has(st)) continue;
        if (closed && !state.showClosed) { hidden += n; continue; }
        counts[status] = (counts[status] ?? 0) + n;
        if (state.statuses.has(status) && (!state.reviewOnly || NEEDS_REVIEW.has(status))) { total += n; if (FLAGGED.has(status)) flagged += n; }
      }
      if (total) areas.push({ z3, lat: o.lat, lon: o.lon, n: total, share: flagged / total, b: o.b });
    }
  }
  renderStatuses(counts);
  renderSummary(detail, counts, shown, base, hidden, areas);
  renderBenchmark(detail, counts);
  renderList(detail, shown);
  updateMap(detail, shown, areas);
  writeHash();
  aiViewRefresh(detail, counts, shown, hidden, areas);  // after writeHash, so the copied text carries this view's link
}

// --- Research benchmark: what published studies say, next to what we found ---
const PE_SET = new Set(["pe", "possible_pe"]);
const pct1 = (x) => (x >= 10 ? Math.round(x) : Math.round(x * 10) / 10);

// Open places for one industry in the selected states, from the overview counts (not limited to the map view).
function statewideCounts(industry) {
  const c = { total: 0, pe: 0, chain: 0, leads: 0 };
  for (const o of Object.values(state.overview ?? {})) {
    for (const [ind, status, closed, st, n] of o.n) {
      if (ind !== industry || closed || !state.states.has(st)) continue;
      c.total += n;
      if (PE_SET.has(status)) c.pe += n;
      if (CHAIN.has(status) && status !== "possible_parent") c.chain += n;
      if (status === "possible_parent") c.leads += n;
    }
  }
  return c;
}

function researchSentence(r, industry, useStates = true) {
  const sel = [...state.states];
  const name = (s) => state.meta.regions.find((x) => x.state === s)?.name ?? s;
  const nat = r.national_text ?? `${r.national}%`;
  const link = `<a href="${esc(r.source.url)}" target="_blank" rel="noopener">${esc(r.source.title)}</a>${r.quality === "secondary" ? " (reported second-hand)" : ""}`;
  let lead;
  if (useStates && r.states && sel.length && sel.every((s) => r.states[s] != null)) {
    lead = sel.length === 1
      ? `Researchers estimate <b>${r.states[sel[0]]}%</b> of ${esc(r.measure)} in ${esc(name(sel[0]))} (${esc(String(r.year))}; ${esc(nat)} nationally).`
      : `Researchers estimate <b>${esc(nat)}</b> of ${esc(r.measure)} nationally (${esc(String(r.year))}); by state: ${sel.map((s) => `${esc(name(s))} ${r.states[s]}%`).join(", ")}.`;
  } else {
    lead = `Researchers estimate <b>${esc(nat)}</b> of ${esc(r.measure)} (${esc(String(r.year))}).`;
  }
  return `${lead} ${link}.`;
}

function renderBenchmark(detail, counts) {
  const el = $("benchmark");
  const industry = state.industries.size === 1 ? [...state.industries][0] : null;
  const r = industry && state.meta.research?.[industry];
  if (!r) { el.hidden = true; el.innerHTML = ""; return; }
  const all = statewideCounts(industry);
  if (!all.total) { el.hidden = true; return; }
  const key = r.compare === "pe" ? "pe" : "chain";
  const ours = (all[key] / all.total) * 100;
  const what = key === "pe" ? "PE-backed or suspected PE" : "tied to a chain, PE firm or outside owner";
  const label = r.noun ?? industryLabel(industry).toLowerCase();
  const stateNames = state.meta.regions.filter((x) => state.states.has(x.state)).map((x) => x.name).join(" and ");
  let local = "";
  if (detail) {
    const n = Object.values(counts).reduce((a, b) => a + b, 0);
    const mine = (key === "pe" ? [...PE_SET] : [...CHAIN].filter((s) => s !== "possible_parent")).reduce((a, s) => a + (counts[s] ?? 0), 0);
    if (n >= 20) {
      const here = (mine / n) * 100;
      const rel = Math.abs(here - ours) < 1 ? "about the same as" : here > ours ? "above" : "below";
      local = `<p>In this view, <b>${pct1(here)}%</b> of ${n.toLocaleString()} ${esc(label)} are ${what}, <b>${rel}</b> the ${pct1(ours)}% across ${esc(stateNames)}.</p>`;
    }
  }
  el.hidden = false;
  el.innerHTML = `
    <p>${researchSentence(r, industry)}</p>
    <p>In our data for ${esc(stateNames)}, <b>${pct1(ours)}%</b> of ${all.total.toLocaleString()} ${esc(label)} are ${what}${key === "chain" && all.leads ? `, and another ${pct1((all.leads / all.total) * 100)}% are leads we haven't resolved` : ""}. We can only see owners that appear in public records or on a practice's own pages, so ours is a floor.</p>
    ${local}
    <details><summary>What is a ${esc(r.term)}?</summary><p>${esc(r.explainer)}</p><p class="note">${esc(r.caveat)}</p>${r.extra ? `<p>${esc(r.extra)}${(r.extra_links ?? (r.extra_source ? [r.extra_source] : [])).map((l) => ` <a href="${esc(l.url)}" target="_blank" rel="noopener">${esc(l.title)}</a>`).join("")}</p>` : ""}</details>`;
}

function renderSummary(detail, counts, shown, base, hidden, areas) {
  const sum = Object.values(counts).reduce((a, b) => a + b, 0);
  const total = sum || 1;
  const bar = GROUPS.map((g) => [g, g.members.reduce((a, s) => a + (counts[s] ?? 0), 0)]).filter(([, n]) => n)
    .map(([g, n]) => `<i style="width:${(n / total) * 100}%;background:${g.color}" title="${esc(g.label)}: ${n}"></i>`).join("");
  const flagged = [...CHAIN].reduce((a, s) => a + (counts[s] ?? 0), 0);
  const review = [...NEEDS_REVIEW].reduce((a, s) => a + (counts[s] ?? 0), 0);
  const loading = state.loading.size ? " · loading…" : "";
  const closed = hidden ? `<div>${hidden.toLocaleString()} possibly closed or moved hidden</div>` : "";
  if (!sum) { $("summary").textContent = detail ? `No facilities in view match these filters${loading}.` : "No facilities match these filters."; return; }
  $("summary").innerHTML = detail
    ? `<b>${shown.length.toLocaleString()}</b> of ${base.length.toLocaleString()} facilities in view · <b>${flagged}</b> chain, PE-backed or outside-owned (${Math.round((flagged / total) * 100)}%), ${review} need review${loading}<div class="bar">${bar}</div>${closed}`
    : `<b>${areas.reduce((a, r) => a + r.n, 0).toLocaleString()}</b> facilities in ${areas.length} ZIP areas · <b>${flagged}</b> chain, PE-backed or outside-owned (${Math.round((flagged / total) * 100)}%), ${review} need review<div class="bar">${bar}</div>${closed}<div>Each circle is a ZIP area (redder = more flagged). Zoom in or click one to see places.</div>`;
}

const placeRowHtml = (r) => `
    <li><button type="button" data-id="${esc(r.id)}" data-z3="${esc(r.z3)}">
      <div class="r-name">${esc(r.name)}</div>
      <div class="r-sub">${esc(industryLabel(r.industry))} · ${esc(r.city)}${r.parent ? ` · ${esc(r.parent)}` : ""}</div>
      <div class="r-tag"><i class="dot" style="background:${STATUS_COLORS[r.status]}"></i>${esc(statusLabel(r.status))}${NEEDS_REVIEW.has(r.status) ? reviewTag : ""}</div>
      ${whenHtml(placeDate(state.meta, r))}
    </button></li>`;

function renderList(detail, shown) {
  const owners = ownerSearchHtml();
  if (!detail) {
    $("results").innerHTML = owners || `<li class="more">Zoom in on the map, click a circle, or enter a ZIP code to list individual places.</li>`;
    bindOwnerHits();
    return;
  }
  // PE first, then possible PE, then by name, so the interesting rows are at the top.
  const sorted = sortShown(shown);
  $("results").innerHTML = owners + sorted.slice(0, LIST_LIMIT).map(placeRowHtml).join("") +
    (sorted.length > LIST_LIMIT ? `<li class="more">Showing the first ${LIST_LIMIT} in view. Zoom in or use the filters to narrow.</li>` : "");
  $("results").querySelectorAll("button[data-id]").forEach((b) => b.addEventListener("click", () => openFacility(b.dataset.id, b.dataset.z3, true)));
  bindOwnerHits();
}

// Owners and chains whose name matches the search (the search box finds owners everywhere, even off-screen).
function ownerSearchHtml() {
  const hits = ownerHits();
  if (!hits.length) return "";
  return `<li class="more"><b>Owners and chains matching “${esc(state.q)}”</b></li>` + hits.map(ownerRowHtml).join("");
}
const ownerRowHtml = ([e, o]) => `
    <li><button type="button" data-owner="${esc(e)}"><div class="r-name">${esc(o.name)}</div>
      <div class="r-sub">${o.total} ${o.total === 1 ? "facility" : "facilities"} · ${Object.entries(o.industries).map(([i, n]) => `${esc(industryLabel(i))} ${n}`).join(", ")}</div>
      ${whenHtml(ownerDate(state.meta, e, o))}</button></li>`;
const bindOwnerHits = () => $("results").querySelectorAll("button[data-owner]").forEach((b) => b.addEventListener("click", () => openOwner(b.dataset.owner)));

// ---- loading by area ----
async function loadShards(zs) {
  const todo = zs.filter((z) => !state.shards.has(z) && !state.loading.has(z));
  todo.forEach((z) => state.loading.add(z));
  await Promise.all(todo.map(async (z) => {
    let rows = [];
    try { rows = await fetch(dataUrl(`z3/${z}.json`)).then((r) => r.json()); } catch { /* an area that fails to load just stays empty */ }
    state.shards.set(z, rows);
    rows.forEach((r) => state.byId.set(r.id, r));
    state.loading.delete(z);
  }));
  state.rows = [...state.shards.values()].flat();
}

function zip3sInView() {  // areas whose bounds touch the screen (with a margin)
  const b = state.map.getBounds(), padX = (b.getEast() - b.getWest()) * 0.1, padY = (b.getNorth() - b.getSouth()) * 0.1;
  const [w, s, e, n] = [b.getWest() - padX, b.getSouth() - padY, b.getEast() + padX, b.getNorth() + padY];
  return Object.entries(state.overview).filter(([, o]) => o.b[0] <= e && o.b[2] >= w && o.b[1] <= n && o.b[3] >= s).map(([z]) => z);
}

let refreshToken = 0;
async function refreshArea() {  // called when the map stops moving
  if (!state.map) return;
  const token = ++refreshToken;
  if (detailMode()) {
    const need = zip3sInView().filter((z) => !state.shards.has(z));
    if (need.length) { update(); await loadShards(need); }  // show "loading…" at once
    if (token !== refreshToken) return;  // the map moved again meanwhile
  }
  update();
}

const ensureOwners = () => (state.ownersPromise ??= fetch(dataUrl("owners.json")).then((r) => r.json()).then((o) => { state.owners = o; return o; }));

// Open a facility by id: fetch its area file and the owners first if they are not loaded yet.
async function openFacility(id, z3, fly) {
  if (!state.byId.has(id)) {
    const guess = z3 || (id && Object.keys(state.overview).find((z) => state.shards.has(z)));
    if (guess) await loadShards([guess]);
  }
  await ensureOwners();
  const r = state.byId.get(id);
  if (r) openCard(r, fly);
}

// Closing updates the URL directly (the dialog "close" event is only a backup, e.g. for the Esc key).
function closeCard() { if ($("card").open) $("card").close(); state.selected = null; state.selectedZ3 = ""; writeHash(); }
function closeAbout() { if ($("about").open) $("about").close(); state.aboutOpen = false; writeHash(); }

// "Report a mistake" opens the issue form on GitHub, with what we know filled in.
const REPORT_URL = "https://github.com/dcreey/pe-tracker/issues/new?template=mistake.yml";
const reportUrl = (r) => REPORT_URL + "&" + new URLSearchParams({
  title: `Mistake: ${r.name}`,
  place: [r.name, r.address, r.city, `${r.state || ""} ${r.zip || ""}`.trim()].filter(Boolean).join(", "),
  page: location.href,
}).toString();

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
    r.closure_note && ["May have closed or moved", r.closure_note],
    r.site_note && ["Website", r.site_note],
    r.change_note && ["Recent change", r.change_note],
    r.review_lead && ["Review lead", `Legal pages give a contact outside this practice's state: “${r.review_lead}”`],
  ].filter(Boolean).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("") + websiteRow(r);
  $("card-body").innerHTML = `
    <h2 id="card-title">${esc(r.name)}</h2>
    <span class="badge" style="background:${STATUS_COLORS[r.status]}">${esc(statusLabel(r.status))}</span>${NEEDS_REVIEW.has(r.status) ? reviewTag : ""}
    <p class="evidence">${esc(r.evidence)}${whenHtml(placeDate(state.meta, r))}</p>
    <dl>${dl}</dl>${ownersHtml(r)}
    <p class="report"><a href="${esc(REPORT_URL)}" target="_blank" rel="noopener">Report a mistake</a></p>
    ${aiBoxHtml()}`;
  // Filled in on click, so the page link includes this card's address in the URL.
  const report = $("card-body").querySelector(".report a");
  report.addEventListener("click", () => { report.href = reportUrl(r); });
  $("card-body").querySelectorAll(".owner-link").forEach((b) => b.addEventListener("click", () => { closeCard(); openOwner(b.dataset.e); }));
  state.selected = r.id;
  state.selectedZ3 = r.z3;
  if (!$("card").open) $("card").showModal();
  writeHash();
  aiRefresh(aiBind($("card-body").querySelector(".ai-copy")), aiFacilityText(state.meta, state.owners, r, location.href));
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
      ? `<ul class="via">${kids.map(({ o, roles, pct }) => `<li><span class="via-label">Owned through</span> ${ownerLink(o.e, o.n)}<span class="own-meta">${esc(meta(roles, pct, o.since))}</span>${whenHtml(ownerOnPlaceDate(state.meta, o.e, state.owners[o.e], r))}</li>`).join("")}</ul>` : "";
    return `<li>${ownerLink(p, ent.name)}<span class="own-meta">${label}${ent.sponsor ? ` · ${esc(sponsorText(ent.sponsor))}` : ""}</span>${whenHtml(ownerDate(state.meta, p, ent))}${nested}</li>`;
  };
  const items = [];
  if (r.parent_e && state.owners[r.parent_e]) items.push(group(r.parent_e, "Operator / parent"));
  for (const p of extra) if (state.owners[p]) items.push(group(p, "Parent company (through an owner)"));
  for (const { o, roles, pct } of direct) {
    items.push(`<li>${ownerLink(o.e, o.n)}<span class="own-meta">${esc(meta(roles, pct, o.since))}</span>${whenHtml(ownerOnPlaceDate(state.meta, o.e, state.owners[o.e], r))}</li>`);
  }
  return items.length ? `<h3>Owners and operators</h3><ul class="owners">${items.join("")}</ul>` : "";
}

const sponsorText = (sp) => (sp.reviewed ? `Backed by ${sp.name}` : `Reportedly backed by ${sp.name} (not yet reviewed)`);

const VERDICTS = {
  pe: "Reviewed: private equity-backed",
  minority: "Reviewed: private equity is a minority investor, not the owner",
  holding: "Reviewed: owned by a holding company, not a private equity fund",
  not_pe: "Reviewed: not private equity",
  employee_owned: "Reviewed: employee-owned, not private equity",
};

// Why a person decided one way or the other, with the sources they used.
function reviewBlock(rv) {
  if (!rv) return "";
  const src = (rv.sources ?? []).map((s) => `<li><a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.title)}</a></li>`).join("");
  return `<div class="review review-${esc(rv.verdict)}"><b>${esc(VERDICTS[rv.verdict] ?? "Reviewed")}</b><p>${esc(rv.summary)}</p>${src ? `<ul class="sources">${src}</ul>` : ""}<div class="sub">${esc(ymd(rv.date) ? `Reviewed ${fmtDate(rv.date)}` : NO_DATE)}. Based on press releases and public filings, so a later sale may not be reflected.</div></div>`;
}

const listedPlaceHtml = (f) => `<li><button type="button" data-id="${esc(f.id)}" data-z3="${esc(f.z3)}"><i class="dot" style="background:${STATUS_COLORS[f.status]}"></i> ${esc(f.name)}<span class="sub"> ${esc(industryLabel(f.industry))} · ${esc(f.city)} · ${esc(statusLabel(f.status))}</span>${whenHtml(listedPlaceDate(state.meta, f))}</button></li>`;

async function openOwner(e) {
  await ensureOwners();
  const ent = state.owners[e];
  if (!ent) return;
  const total = ent.total;
  const inds = Object.entries(ent.industries).sort((a, b) => b[1] - a[1]);
  const color = (id) => state.meta.industries.find((i) => i.id === id)?.color ?? "#64748b";
  const stat = state.meta.statuses.filter((s) => ent.statuses[s.id])
    .map((s) => `<div class="stat-row"><i class="dot" style="background:${STATUS_COLORS[s.id]}"></i>${esc(s.label)}<span class="count">${ent.statuses[s.id]}</span></div>`).join("");
  // [id, name, industry, city, status, lat, lon, zip3]: enough to list and open each without loading its area first
  const fac = (ent.facs ?? []).map(([id, name, industry, city, status, lat, lon, z3]) => ({ id, name, industry, city, status, lat, lon, z3 }))
    .sort((a, b) => a.industry.localeCompare(b.industry) || a.name.localeCompare(b.name));
  const children = (ent.children ?? []).map((c) => [c, state.owners[c]]).filter(([, v]) => v);
  const kids = children.length
    ? `<h3>Companies under ${esc(ent.name)}</h3><ul class="owners">${children.map(([c, v]) => `<li>${ownerLink(c, v.name)}${whenHtml(ownerDate(state.meta, c, v))}</li>`).join("")}</ul>` : "";
  const up = ent.parent && state.owners[ent.parent]
    ? `<p class="note part-of">Part of ${ownerLink(ent.parent, state.owners[ent.parent].name)}</p>` : "";
  const flagNote = (ent.flags ?? []).length
    ? `<p class="note">Reports to CMS that it is ${ent.flags.map((f) => OWNER_FLAGS[f]).join(", ")} (self-reported).</p>` : "";
  const natInd = Object.entries(ent.nat ?? {}).sort((a, b) => b[1] - a[1]);
  const natNote = natInd.length
    ? `<h3>Nationwide (CMS owner records)</h3><div class="stat-row">${natInd.map(([i, n]) => `${esc(industryLabel(i))} <b>${n}</b>`).join(" · ")}</div>` : "";
  const nat = ent.national && ent.national > total ? `<p class="note">CMS lists ${ent.national} facilities in this chain nationwide; the counts here cover only the states loaded (${state.meta.regions.map((r) => r.name).join(", ")}).</p>` : "";
  $("owner-body").innerHTML = `
    <h2>${esc(ent.name)}</h2>
    <div class="kind">${ent.kind === "owner" ? "Owner named in CMS ownership filings" : "Operator / chain"} · ${total} ${total === 1 ? "facility" : "facilities"} in the data</div>
    ${whenHtml(ownerDate(state.meta, e, ent))}
    ${up}${reviewBlock(ent.review)}${flagNote}${ent.sponsor && !ent.review ? `<p class="note">${esc(sponsorText(ent.sponsor))}</p>` : ""}${nat}${natNote}${kids}
    <h3>By industry</h3>
    ${inds.map(([i, n]) => `<div class="ind-row"><span>${esc(industryLabel(i))}</span><b>${n}</b><span class="track"><i style="width:${(n / total) * 100}%;background:${color(i)}"></i></span></div>`).join("")}
    <h3>By ownership status</h3>${stat}
    <h3>Facilities</h3>
    ${aiBoxHtml()}
    <ul class="fac-list">${fac.map(listedPlaceHtml).join("")}</ul>`;
  $("owner-body").querySelectorAll(".owner-link").forEach((b) => b.addEventListener("click", () => openOwner(b.dataset.e)));
  $("owner-body").querySelectorAll("button[data-id]").forEach((b) => b.addEventListener("click", () => openFacility(b.dataset.id, b.dataset.z3, true)));
  $("owner").hidden = false;
  $("owner").scrollTop = 0;
  state.owner = e;
  writeHash();
  aiRefresh(aiBind($("owner-body").querySelector(".ai-copy")), aiOwnerText(state.meta, state.owners, e, location.href));
}

// Plain-language status definitions for the "About this data" dialog (the labels and colors come from the data).
const STATUS_DEFS = {
  pe: "A person has reviewed the evidence and confirmed a private-equity sponsor. Open the owner to see the reasoning and sources.",
  possible_pe: "Evidence points to private equity but has not been reviewed: a known or reported sponsor from our research list, or an owner that tells CMS it is a private equity company.",
  possible_parent: "A lead that the practice belongs to a chain or has an outside owner: it shares a website, registry parent or signer with locations spread over several cities, its own legal pages name another company, or the national provider registry shows an out-of-state office. Check the evidence line.",
  local_group: "A small local group: several locations that share a website, registry parent or signer but all sit in one city or within about 10 miles of each other, with no sign of an outside owner. Typical of a dentist or vet with a few nearby offices.",
  corporate: "Part of a known multi-location chain or operator, with no private-equity sponsor established.",
  independent: "No chain, parent or outside owner found. For dentists and vets this is low confidence (absence of evidence, not proof).",
  nonprofit: "Listed by CMS as a nonprofit or government operator.",
  employee_owned: "A reviewer confirmed the company is owned by its employees (for example through an employee stock ownership plan), not by a private equity firm or an outside parent.",
  unknown: "We could not read enough to judge (no website, a site that blocks or won't load, or no registry record).",
};

// One row per source: the day we copied it, by state when the states differ, and the date the source gives its own file.
function sourceRowsHtml(m) {
  const place = (st) => m.regions.find((x) => x.state === st)?.name ?? st;
  return Object.entries(m.dates?.sources ?? {}).map(([id, s]) => {
    const days = Object.entries(s.copied ?? {}).filter(([, d]) => ymd(d));
    return `<tr><td>${esc(SOURCE_NAMES[id] ?? id)}</td><td>${esc(days.map(([st, d]) => (st === "US" ? fmtDate(d) : `${place(st)} ${fmtDate(d)}`)).join("; ") || NO_DATE)}</td><td>${esc(fmtDate(s.as_of) || "not given")}</td></tr>`;
  }).join("");
}

function initAbout() {
  const m = state.meta;
  const fmt = (n) => n.toLocaleString();
  $("about-industries").querySelector("tbody").innerHTML = m.industries.filter((i) => i.status === "active").map((i) => `
    <tr><td>${esc(i.label)}</td><td>${fmt(i.total)}</td><td>${esc(i.source)}</td><td>${esc(i.ownership_signal ?? "")}</td></tr>`).join("") +
    m.industries.filter((i) => i.status !== "active").map((i) => `<tr><td>${esc(i.label)}</td><td>—</td><td colspan="2">Planned: ${esc(i.source)}</td></tr>`).join("");
  $("about-statuses").querySelector("tbody").innerHTML = m.statuses.map((s) => `
    <tr><td><i class="dot" style="background:${STATUS_COLORS[s.id]}"></i>${esc(s.label)}</td><td>${esc(STATUS_DEFS[s.id] ?? "")}</td></tr>`).join("");
  $("about-research-list").innerHTML = Object.entries(m.research ?? {}).map(([id, r]) => `
    <div class="research-item"><h4>${esc(m.industries.find((i) => i.id === id)?.label ?? id)}: what is a ${esc(r.term)}?</h4>
    <p>${esc(r.explainer)}</p>
    <p>${researchSentence(r, id, false)}${r.states ? ` By state: ${Object.entries(r.states).map(([s, v]) => `${esc(m.regions.find((x) => x.state === s)?.name ?? s)} ${v}%`).join(", ")}.` : ""}</p>
    ${r.extra ? `<p>${esc(r.extra)}${(r.extra_links ?? (r.extra_source ? [r.extra_source] : [])).map((l) => ` <a href="${esc(l.url)}" target="_blank" rel="noopener">${esc(l.title)}</a>`).join("")}</p>` : ""}
    <p class="note">${esc(r.caveat)}</p></div>`).join("");
  const removed = Object.values(m.excluded ?? {}).reduce((a, b) => a + b, 0);
  $("about-fresh-note").textContent = `“Updated” is the day our script copied the source. “Reviewed” is the date on our review of who owns a chain. “Not checked yet” means we have neither. This copy of the data was put together ${fmtDate(m.built)} and covers ${m.regions.map((r) => r.name).join(" and ")}. ${removed ? `${fmt(removed)} listings were removed as not being clinics. ` : ""}`
    + `${m.unplaced} facilit${m.unplaced === 1 ? "y" : "ies"} could not be placed on the map. The data is rebuilt by hand from the sources above, not live.`;
  $("about-dates").querySelector("tbody").innerHTML = sourceRowsHtml(m);
  $("about-btn").addEventListener("click", () => { $("about").showModal(); $("about-body").scrollTop = 0; state.aboutOpen = true; writeHash(); });
  $("about").addEventListener("close", () => { state.aboutOpen = false; writeHash(); });
  $("about-close").addEventListener("click", closeAbout);
  $("about").addEventListener("click", (e) => { if (e.target === $("about")) closeAbout(); });  // click the backdrop
  $("about-body").addEventListener("click", (e) => {  // in-dialog table of contents
    const a = e.target.closest('a[href^="#about-"]');
    if (a) { e.preventDefault(); $(a.getAttribute("href").slice(1))?.scrollIntoView({ behavior: "smooth", block: "start" }); }
  });
}

// ---- "Copy for AI": the current view, one facility or one owner as plain text to take to an AI chat ----
// Built only from data the page has already loaded; the site sends nothing anywhere. The Ask links open the AI's own
// site with the text as the prompt when the link stays short enough, otherwise with a short "I'll paste it" prompt
// (and clicking copies the data first). Ownership wording is the site's own: labels from meta.json, the evidence
// sentence as written, sponsorText(), VERDICTS and STATUS_DEFS, so a lead is never copied as a finding.
// The builders below are pure (tests/ai-copy.test.js loads this file in Node).
const AI_CHATS = [  // link formats tested Dec 2026; Gemini and Copilot ignore prompts in links
  ["Claude", "https://claude.ai/new?q="],
  ["ChatGPT", "https://chatgpt.com/?prompt="],
  ["Grok", "https://grok.com/?q="],
  ["Perplexity", "https://www.perplexity.ai/?q="],
];
const AI_URL_MAX = 6000;     // longer links get cut off or refused by some services
const AI_TEXT_MAX = 20000;   // characters copied at most
const AI_ROWS_MAX = 100;     // table rows copied at most
const AI_SHORT = "I've copied some data from the Who Owns It? map (who-owns-it.usefulailab.org) and I'll paste it in my next message. Please wait for it, then answer only from that data and say when something isn't in it rather than guess.";
const AI_INSTRUCT = "Answer only from this data. If something isn't in it, say so rather than guess. Keep \"possible\" and \"needs review\" leads as leads: they are not confirmed ownership.";
const AI_CAVEATS = [
  "“Private equity-backed” only appears where a person has verified the owner; “Possible PE” and “Possible chain or outside owner” are unreviewed leads, not findings. A flag is a reason to look closer, never a claim of wrongdoing.",
  "“Independent” is the absence of evidence, not proof: a missing flag does not prove independence. Public records miss many hidden ownership structures, so the flagged share is a floor.",
];
const OWNER_FLAGS = { private_equity: "a private equity company", investment_firm: "an investment firm", reit: "a REIT", holding_company: "a holding company", management_company: "a management services company", chain_office: "a chain home office" };

const aiCell = (v) => String(v ?? "").replace(/\s+/g, " ").replace(/\|/g, "\\|").trim() || "—";
const aiNum = (n) => Number(n).toLocaleString("en-US");
const aiShare = (part, whole) => (whole ? `${pct1((part / whole) * 100)}%` : "—");
const aiOwnPct = (p) => `${Math.round(p * 10) / 10}%`;  // 51.0 -> 51%, 33.33 -> 33.3%
const aiStatus = (meta, id) => `${meta.statuses.find((s) => s.id === id)?.label ?? id}${NEEDS_REVIEW.has(id) ? " (needs review: unreviewed lead)" : ""}`;
const aiIndustry = (meta, id) => meta.industries.find((i) => i.id === id)?.label ?? id;
const aiTable = (head, rows) => [`| ${head.join(" | ")} |`, `|${head.map(() => " --- ").join("|")}|`, ...rows.map((r) => `| ${r.map(aiCell).join(" | ")} |`)];

// The Ask links for a text: the data itself when every link stays under AI_URL_MAX, else the short prompt.
function aiLinks(text) {
  const full = AI_CHATS.map(([name, base]) => ({ name, href: base + encodeURIComponent(text) }));
  if (full.every((l) => l.href.length <= AI_URL_MAX)) return { inline: true, links: full };
  return { inline: false, links: AI_CHATS.map(([name, base]) => ({ name, href: base + encodeURIComponent(AI_SHORT) })) };
}

// Status meanings (the About dialog's words) for the statuses that appear, the caveats, sources and the question.
function aiFooter(meta, statusIds, industryIds, question) {
  const present = meta.statuses.filter((s) => statusIds.has(s.id) && STATUS_DEFS[s.id]);
  const sources = meta.industries.filter((i) => industryIds.has(i.id)).map((i) => `${i.label}: ${i.source}`);
  return [
    ...(present.length ? ["", "What the statuses mean (the site's definitions):", ...present.map((s) => `- ${s.label}: ${STATUS_DEFS[s.id]}`)] : []),
    "", "Caveats:", ...AI_CAVEATS.map((c) => `- ${c}`),
    "", `Sources: ${sources.join("; ")}${sources.length ? "; " : ""}our own curated list of known chains and sponsors. Each entry has its own date: “Updated” is the day a script copied the source, “Reviewed” the date on the review of who owns the chain. Data files put together ${meta.built} (by hand, not live). Not legal, financial or medical advice.`,
    "", `Suggested question: ${question}`, AI_INSTRUCT,
  ];
}

// Head + table + rest, adding table rows until AI_ROWS_MAX or the AI_TEXT_MAX budget; says how many were left out.
function aiCapped(head, tableHead, rows, rest, url, noun) {
  const fixed = [...head, ...rest].join("\n").length + 400;  // 400: room for the header rows and the "first N of M" line
  const lines = aiTable(tableHead, []);
  let size = fixed + lines.join("\n").length, n = 0;
  for (const r of rows.slice(0, AI_ROWS_MAX)) {
    const line = aiTable(tableHead, [r])[2];
    if (size + line.length + 1 > AI_TEXT_MAX) break;
    lines.push(line); size += line.length + 1; n++;
  }
  const more = n < rows.length ? [`(Showing the first ${aiNum(n)} of ${aiNum(rows.length)} ${noun}. The full list is on the page: ${url})`] : [];
  return [...head, ...(rows.length ? [...lines, ...more] : []), ...rest].join("\n");
}

// The search/filter view. v: { url, detail, industries, states (names), zip, dist, q, groups (labels or null = all),
// reviewOnly, showClosed, center [lat, lon], zoom, counts {status: n}, rows (as listed), hidden, areas, onMap, ownerHits }.
function aiViewText(meta, v) {
  const inds = v.industries.map((i) => aiIndustry(meta, i));
  const total = Object.values(v.counts).reduce((a, b) => a + b, 0);
  const where = v.detail ? "in the current map view" : `across ${v.states.join(" and ")}`;
  const filters = [
    `Industry: ${inds.join(", ")}`, `States: ${v.states.join(", ")}`,
    v.zip && `ZIP: ${v.zip.length < 5 ? `every ZIP starting ${v.zip}` : v.dist ? `${v.zip} and within ${v.dist} mi` : `${v.zip} only`}`,
    v.q && `Search: "${v.q}"`,
    `Ownership shown: ${v.groups ? v.groups.join(", ") : "all"}${v.reviewOnly ? " (only places that need review)" : ""}`,
    `Places that may have closed or moved: ${v.showClosed ? "included" : `hidden${v.hidden ? ` (${aiNum(v.hidden)})` : ""}`}`,
  ].filter(Boolean);
  const head = [
    `Who Owns It? (who-owns-it.usefulailab.org), a free map of who owns local care providers from public records: ownership of ${inds.join(", ").toLowerCase()} ${where}. View: ${v.url}`,
    "", `Filters: ${filters.join(" · ")}`,
    v.detail
      ? `Map view centered on ${v.center[0].toFixed(3)}, ${v.center[1].toFixed(3)} at zoom ${v.zoom.toFixed(1)}: these are only the places on screen, not statewide totals.`
      : `Zoomed out: counts for ${aiNum(v.areas)} ZIP areas (3-digit ZIP prefixes). The ZIP and search filters apply only when zoomed in; ${aiNum(v.onMap)} places match the ownership filter.`,
    "", "Places by ownership status (matching the filters other than ownership):",
    ...aiTable(["Status", "Places", "Share"], [
      ...meta.statuses.filter((s) => v.counts[s.id]).map((s) => [aiStatus(meta, s.id), aiNum(v.counts[s.id]), aiShare(v.counts[s.id], total)]),
      ["Total", aiNum(total), total ? "100%" : "—"],
    ]),
  ];
  const owners = v.ownerHits?.length
    ? ["", `Owners and chains whose name matches "${v.q}" (anywhere in the data):`, ...aiTable(["Owner or chain", "Facilities", "By industry", "Date"],
      v.ownerHits.map((o) => [o.name, aiNum(o.total), Object.entries(o.industries).map(([i, n]) => `${aiIndustry(meta, i)} ${n}`).join(", "), o.date ?? NO_DATE]))]
    : [];
  const question = v.detail
    ? "Which of these places are tied to a chain, private equity or an outside owner, and how strong is the evidence for each?"
    : "How does ownership break down here, and what share is tied to chains or private equity versus still unreviewed?";
  const rest = [...owners, ...aiFooter(meta, new Set(Object.keys(v.counts)), new Set(v.industries), question)];
  if (!v.detail) return [...head, "", "Zoom in on the map to list individual places.", ...rest].join("\n");
  const rows = v.rows.map((r) => [r.name, aiIndustry(meta, r.industry), r.city, r.zip, aiStatus(meta, r.status), r.confidence, r.parent, r.evidence, placeDate(meta, r)]);
  return aiCapped([...head, "", `Places shown (${aiNum(v.rows.length)}), in the site's order (private equity first, then possible PE, then by name). Evidence is the site's own sentence:`],
    ["Name", "Industry", "City", "ZIP", "Ownership status", "Confidence", "Parent / chain", "Evidence", "Date"], rows, rest, v.url, "places");
}

// One facility (the card). owners: the owners.json entries (for parents, sponsors and reviews).
function aiFacilityText(meta, owners, r, url) {
  const ownerRows = [];
  const seen = new Map();
  for (const o of r.owners ?? []) {  // one row per owner, with every role it holds
    const x = seen.get(o.e) ?? { o, roles: [], pct: null };
    x.roles.push(ROLE[o.role] ?? o.role);
    if (o.pct != null) x.pct = o.pct;
    seen.set(o.e, x);
  }
  const note = (e) => {
    const ent = owners[e];
    if (!ent) return "";
    return [ent.parent && owners[ent.parent] && `owned through / part of ${owners[ent.parent].name}`,
      ent.review && VERDICTS[ent.review.verdict], !ent.review && ent.sponsor && sponsorText(ent.sponsor),
      (ent.flags ?? []).length && `reports to CMS that it is ${ent.flags.map((f) => OWNER_FLAGS[f] ?? f).join(", ")} (self-reported)`].filter(Boolean).join("; ");
  };
  if (r.parent_e && owners[r.parent_e]) ownerRows.push([owners[r.parent_e].name, "Operator / parent", "", "", note(r.parent_e), ownerDate(meta, r.parent_e, owners[r.parent_e])]);
  for (const { o, roles, pct } of seen.values()) {
    if (o.e === r.parent_e) continue;
    ownerRows.push([o.n, [...new Set(roles)].join(", "), pct != null ? aiOwnPct(pct) : "", o.since ?? "", note(o.e), ownerOnPlaceDate(meta, o.e, owners[o.e], r)]);
  }
  const facts = [
    ["Industry", aiIndustry(meta, r.industry)],
    ["Address", `${r.address}, ${r.city}, ${r.state} ${r.zip}`],
    ["Ownership status", aiStatus(meta, r.status)],
    ["Evidence (the site's own sentence)", r.evidence],
    ["Date of this ownership information", placeDate(meta, r)],
    ["Our confidence", r.confidence],
    r.parent && ["Parent / chain", r.parent],
    r.pe_sponsor && ["PE sponsor", r.pe_sponsor],
    r.size && ["Size", `${r.size} ${r.size_unit}`],
    r.rating && ["CMS rating", `${r.rating} of 5 stars`],
    r.profit_status && ["Profit status", r.profit_status],
    r.geo_precision === "zip" && ["Map pin", "Approximate (ZIP centroid)"],
    r.place_confidence != null && r.place_confidence < 0.5 && ["Listing", "Low-confidence listing (the business may have closed, moved or been renamed)"],
    r.closure_note && ["May have closed or moved", r.closure_note],
    r.site_note && ["Website note", r.site_note],
    r.change_note && ["Recent change", r.change_note],
    r.review_lead && ["Review lead", `Legal pages give a contact outside this practice's state: “${r.review_lead}”`],
    r.website && ["Website", r.website + (r.website_source ? ` (inferred from ${r.website_source})` : "")],
  ].filter(Boolean).map(([k, val]) => `- ${k}: ${String(val).replace(/\s+/g, " ").trim()}`);
  return [
    `Who Owns It? (who-owns-it.usefulailab.org), a free map of who owns local care providers from public records: the ownership record for ${r.name}. Page: ${url}`,
    "", ...facts,
    ...(ownerRows.length ? ["", "Owners and operators (organizations only; from CMS ownership filings where available):",
      ...aiTable(["Owner or operator", "Role", "Share owned", "Since", "Notes", "Date"], ownerRows)] : []),
    ...aiFooter(meta, new Set([r.status]), new Set([r.industry]), "Who appears to own or run this place, and how strong is the evidence?"),
  ].join("\n");
}

// One owner or chain (the owner panel).
function aiOwnerText(meta, owners, e, url) {
  const ent = owners[e];
  const rv = ent.review;
  const kids = (ent.children ?? []).filter((c) => owners[c]);
  const nat = Object.entries(ent.nat ?? {}).sort((a, b) => b[1] - a[1]);
  const opt = (cond, line) => (cond ? [line] : []);
  const head = [
    `Who Owns It? (who-owns-it.usefulailab.org), a free map of who owns local care providers from public records: the profile of ${ent.name}. Page: ${url}`,
    "", `- Kind: ${ent.kind === "owner" ? "Owner named in CMS ownership filings" : "Operator / chain"} · ${aiNum(ent.total)} ${ent.total === 1 ? "facility" : "facilities"} in the data (states loaded: ${meta.regions.map((x) => x.name).join(", ")})`,
    `- Date of this information: ${ownerDate(meta, e, ent)}`,
    ...opt(ent.parent && owners[ent.parent], () => `- Part of: ${owners[ent.parent].name}`),
    ...opt(rv, () => `- ${VERDICTS[rv.verdict] ?? "Reviewed"}: ${String(rv.summary ?? "").replace(/\s+/g, " ").trim()} ${rv.date ? `Reviewed ${rv.date}` : NO_DATE}. Based on press releases and public filings, so a later sale may not be reflected.${(rv.sources ?? []).length ? ` Sources: ${rv.sources.map((s) => `${s.title} (${s.url})`).join("; ")}` : ""}`),
    ...opt((ent.flags ?? []).length, () => `- Reports to CMS that it is ${ent.flags.map((f) => OWNER_FLAGS[f] ?? f).join(", ")} (self-reported).`),
    ...opt(ent.sponsor && !rv, () => `- ${sponsorText(ent.sponsor)}`),
    ...opt(ent.national && ent.national > ent.total, () => `- CMS lists ${aiNum(ent.national)} facilities in this chain nationwide; the counts here cover only the states loaded.`),
    ...opt(nat.length, () => `- Nationwide (CMS owner records): ${nat.map(([i, n]) => `${aiIndustry(meta, i)} ${n}`).join(", ")}`),
    ...opt(kids.length, () => `- Companies under it: ${kids.map((c) => `${owners[c].name} (${ownerDate(meta, c, owners[c])})`).join("; ")}`),
    "", "Facilities by ownership status:",
    ...aiTable(["Status", "Facilities", "Share"], meta.statuses.filter((s) => ent.statuses[s.id]).map((s) => [aiStatus(meta, s.id), aiNum(ent.statuses[s.id]), aiShare(ent.statuses[s.id], ent.total)])),
    "", `By industry: ${Object.entries(ent.industries).sort((a, b) => b[1] - a[1]).map(([i, n]) => `${aiIndustry(meta, i)} ${n}`).join(", ")}`,
    "", "Facilities (open one on the site for its evidence):",
  ].map((l) => (typeof l === "function" ? l() : l));
  const facs = (ent.facs ?? []).map(([id, name, industry, city, status, , , z3]) => ({ id, name, industry, city, status, z3 }))
    .sort((a, b) => a.industry.localeCompare(b.industry) || a.name.localeCompare(b.name));
  const rows = facs.map((f) => [f.name, aiIndustry(meta, f.industry), f.city, aiStatus(meta, f.status), listedPlaceDate(meta, f)]);
  const question = "What does this owner run here, and what in the data supports calling it private equity, a chain, or neither?";
  return aiCapped(head, ["Facility", "Industry", "City", "Ownership status", "Date"], rows,
    aiFooter(meta, new Set(Object.keys(ent.statuses)), new Set(Object.keys(ent.industries)), question), url, "facilities");
}

// --- the row of buttons (page only) ---
function aiBoxHtml() {
  return `<div class="ai-copy">
    <div class="ai-row"><button type="button" class="ai-copy-btn">Copy for AI</button>${AI_CHATS.map(([n]) => `<a class="ai-ask" data-chat="${esc(n)}" href="${esc(AI_CHATS.find((c) => c[0] === n)[1])}" target="_blank" rel="noopener noreferrer">Ask ${esc(n)}</a>`).join("")}
      <span class="ai-status" role="status" aria-live="polite"></span></div>
    <p class="ai-note">Opens the AI's own site, where its terms apply. <span class="ai-mode"></span></p>
    <details class="ai-details"><summary>See what's copied</summary><pre class="ai-pre"></pre></details>
  </div>`;
}

function aiCopy(box, text) {
  const status = box.querySelector(".ai-status");
  const done = (ok) => {
    status.textContent = ok ? "Copied" : "Couldn't copy: open “See what's copied” and copy it by hand.";
    clearTimeout(box._aiTimer);
    box._aiTimer = setTimeout(() => { status.textContent = ""; }, ok ? 2000 : 6000);
  };
  const fallback = () => {  // inside the box, so it works in a modal dialog too
    const ta = document.createElement("textarea");
    ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
    box.append(ta); ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    ta.remove();
    done(ok);
  };
  if (navigator.clipboard?.writeText) navigator.clipboard.writeText(text).then(() => done(true), fallback);
  else fallback();
}

// Wire a box once; aiRefresh() then sets its text, links and preview.
function aiBind(box) {
  box.querySelector(".ai-copy-btn").addEventListener("click", () => aiCopy(box, box._aiText ?? ""));
  box.querySelectorAll(".ai-ask").forEach((a) => a.addEventListener("click", () => { if (!box._aiInline) aiCopy(box, box._aiText ?? ""); }));
  return box;
}

function aiRefresh(box, text) {
  if (!box || box._aiText === text) return;
  box._aiText = text;
  const { inline, links } = aiLinks(text);
  box._aiInline = inline;
  box.querySelectorAll(".ai-ask").forEach((a) => { a.href = links.find((l) => l.name === a.dataset.chat).href; });
  box.querySelector(".ai-mode").textContent = inline
    ? "The Ask links carry this data in the link."
    : "Too long for a link: Ask copies the data first, then paste it into the chat.";
  box.querySelector(".ai-pre").textContent = text;
}

// Owners and chains whose name matches the search (shared by the list and the copied text).
function ownerHits() {
  if (state.q.length < 3 || !state.owners || !Object.keys(state.owners).length) return [];
  const toks = state.q.split(/\s+/);
  return Object.entries(state.owners).filter(([, o]) => toks.every((t) => o.name.toLowerCase().includes(t)))
    .sort((a, b) => b[1].total - a[1].total).slice(0, 8);
}

const sortShown = (rows) => [...rows].sort((a, b) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status) || a.name.localeCompare(b.name));

function aiViewRefresh(detail, counts, shown, hidden, areas) {
  const box = $("ai-view")?.querySelector(".ai-copy");
  if (!box || !state.meta) return;
  const allGroups = GROUPS.filter((g) => g.members.some((m) => state.meta.statuses.some((s) => s.id === m)));
  const gsel = allGroups.filter((g) => g.members.some((m) => state.statuses.has(m)));
  const c = state.map?.getCenter();
  aiRefresh(box, aiViewText(state.meta, {
    url: location.href, detail,
    industries: [...state.industries],
    states: state.meta.regions.filter((r) => state.states.has(r.state)).map((r) => r.name),
    zip: state.zip, dist: state.dist, q: state.q,
    groups: gsel.length === allGroups.length ? null : gsel.map((g) => g.label),
    reviewOnly: state.reviewOnly, showClosed: state.showClosed,
    center: c ? [c.lat, c.lng] : [0, 0], zoom: state.map?.getZoom() ?? 0,
    counts, rows: detail ? sortShown(shown) : [], hidden,
    areas: areas.length, onMap: areas.reduce((a, r) => a + r.n, 0),
    ownerHits: ownerHits().map(([e, o]) => ({ ...o, date: ownerDate(state.meta, e, o) })),
  }));
}

const geojson = (rows) => ({
  type: "FeatureCollection",
  features: rows.map((r) => ({ type: "Feature", geometry: { type: "Point", coordinates: [r.lon, r.lat] }, properties: { id: r.id, z3: r.z3, status: r.status } })),
});
const areaGeojson = (areas) => ({
  type: "FeatureCollection",
  features: areas.map((a) => ({ type: "Feature", geometry: { type: "Point", coordinates: [a.lon, a.lat] },
    properties: { z3: a.z3, n: a.n, share: a.share, w: a.b[0], s: a.b[1], e: a.b[2], nn: a.b[3] } })),
});

// Self-hosted base map: vector tiles in one PMTiles archive, published in pieces (see SplitSource), fonts and
// icons in basemap/assets. No third-party map service.

/** Reads the base map archive's byte ranges from its pieces. The archive is cut into fixed-size pieces
 *  (basemap/usa.json lists them; see pipeline/basemap.py) because CDNs only cache files up to a size, so each
 *  read maps onto one piece, or two when it crosses a boundary, with HTTP range requests. Returns no ETag: each
 *  piece has its own, and pmtiles would read a different one as the archive changing. Piece names change with
 *  the archive, so caches can't mix builds. Falls back to the single basemap/usa.pmtiles of the earlier layout
 *  if usa.json lists no pieces. */
class SplitSource {
  constructor(base) {
    this.base = base;
    this.key = base + "usa.pmtiles";
    this.manifest = fetch(base + "usa.json", { cache: "no-cache" })
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null);
  }
  getKey() { return this.key; }
  async getBytes(offset, length, signal) {
    const m = await this.manifest;
    if (!m?.parts) return (this.single ??= new pmtiles.FetchSource(this.key)).getBytes(offset, length, signal);
    const end = Math.min(offset + length, m.size);
    const out = new Uint8Array(Math.max(0, end - offset));
    const reads = [];
    for (let pos = offset; pos < end;) {
      const i = Math.floor(pos / m.chunk), start = pos - i * m.chunk;
      const n = Math.min(end - pos, m.chunk - start), at = pos - offset;
      reads.push(fetch(this.base + m.parts[i], { headers: { Range: `bytes=${start}-${start + n - 1}` }, signal })
        .then(async (r) => {
          if (!r.ok) throw new Error(`base map ${m.parts[i]}: HTTP ${r.status}`);
          const buf = new Uint8Array(await r.arrayBuffer());
          out.set(r.status === 206 ? buf : buf.subarray(start, start + n), at); // 200: the server ignored Range
        }));
      pos += n;
    }
    await Promise.all(reads);
    return { data: out.buffer };
  }
}

function basemapStyle() {
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  const base = new URL("basemap/", location.href).href;
  if (!window.__pmtilesProtocol) {
    window.__pmtilesProtocol = new pmtiles.Protocol();
    maplibregl.addProtocol("pmtiles", window.__pmtilesProtocol.tile);
    window.__basemapTiles = new SplitSource(base);
    window.__pmtilesProtocol.add(new pmtiles.PMTiles(window.__basemapTiles));
  }
  return {
    version: 8,
    glyphs: base + "assets/fonts/{fontstack}/{range}.pbf",
    sprite: base + `assets/sprites/v4/${dark ? "dark" : "light"}`,
    sources: {
      protomaps: {
        type: "vector", url: `pmtiles://${window.__basemapTiles.getKey()}`,
        attribution: '<a href="https://protomaps.com">Protomaps</a> © <a href="https://openstreetmap.org/copyright">OpenStreetMap</a>',
      },
    },
    layers: basemaps.layers("protomaps", basemaps.namedFlavor(dark ? "dark" : "light"), { lang: "en" }),
  };
}

// Center and zoom that fit a [west, south, east, north] box in the map element (computed by hand: fitBounds is
// unreliable before the first layout).
function viewFor([w, s, e, n], pad = 0.25) {
  const el = $("map"), wpx = el.clientWidth || 700, hpx = el.clientHeight || 600;
  const zLon = Math.log2((wpx * 360) / (512 * Math.max(e - w, 0.01)));
  const zLat = Math.log2((hpx * 180) / (512 * Math.max(n - s, 0.01) * 1.35));
  return { center: [(w + e) / 2, (s + n) / 2], zoom: Math.min(zLon, zLat, 14) - pad };
}

function initMap() {
  // One state uses its configured view; several fit all of them. A shared link's own view wins.
  const regions = state.meta.regions;
  const [lon, lat, zoom] = regions[0].view;
  const map = new maplibregl.Map({ container: "map", style: basemapStyle(), center: [lon, lat], zoom });
  const fitAll = () => {
    const bs = regions.map((r) => [r.bounds[0][1], r.bounds[0][0], r.bounds[1][1], r.bounds[1][0]]);
    map.jumpTo(viewFor([Math.min(...bs.map((b) => b[0])), Math.min(...bs.map((b) => b[1])), Math.max(...bs.map((b) => b[2])), Math.max(...bs.map((b) => b[3]))]));
  };
  if (regions.length > 1) fitAll();
  const fromUrl = parseMap(state.initial.get("map"));
  if (fromUrl) map.jumpTo(fromUrl);
  else if (state.zipCenter) map.jumpTo({ center: [state.zipCenter[1], state.zipCenter[0]], zoom: zipZoom() });  // a link with a ZIP but no map position
  state.map = map;
  let moveTimer;
  map.on("dragstart", () => { state.moved = true; });
  map.on("zoomstart", (e) => { if (e.originalEvent) state.moved = true; });
  map.on("moveend", () => { clearTimeout(moveTimer); moveTimer = setTimeout(() => { refreshArea(); writeHash(); }, 200); });  // pan/zoom -> areas + URL
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
  // Reopen the facility card / owner panel / About dialog named in the link now; this does not wait for the basemap.
  applySelection(state.initial);
  state.ready = true;
  writeHash();
  refreshArea();  // load the areas on screen when the link opens zoomed in
  map.on("load", () => {
    // The element may not have had its final size when the first view was computed; refit once it has (a link's own view wins).
    if (regions.length > 1 && !fromUrl && !state.zipCenter && !state.moved) fitAll();
    map.addSource("areas", { type: "geojson", data: areaGeojson([]) });
    map.addSource("facilities", { type: "geojson", data: geojson([]) });
    // Zoomed out: one circle per ZIP area, sized by how many facilities, redder when more are flagged.
    map.addLayer({
      id: "areas", type: "circle", source: "areas", maxzoom: DETAIL_ZOOM,
      paint: {
        "circle-color": ["interpolate", ["linear"], ["get", "share"], 0, "#64748b", 0.1, "#f59e0b", 0.35, "#dc2626"],
        "circle-opacity": 0.82, "circle-radius": ["min", 38, ["+", 7, ["*", 2.4, ["sqrt", ["get", "n"]]]]],
        "circle-stroke-color": ["match", ["get", "status"], "possible_pe", REVIEW_COLOR, "possible_parent", REVIEW_COLOR, "#fff"],
        "circle-stroke-width": ["match", ["get", "status"], "possible_pe", 2.5, "possible_parent", 2.5, 1],
      },
    });
    map.addLayer({
      id: "area-counts", type: "symbol", source: "areas", maxzoom: DETAIL_ZOOM,
      layout: { "text-field": ["to-string", ["get", "n"]], "text-font": ["Noto Sans Medium"], "text-size": 11, "text-allow-overlap": true },
      paint: { "text-color": "#fff", "text-halo-color": "rgba(0,0,0,0.45)", "text-halo-width": 1 },
    });
    // Zoomed in: the facilities themselves.
    const color = ["match", ["get", "status"], ...Object.entries(STATUS_COLORS).flat(), "#a8a29e"];
    map.addLayer({
      id: "facilities", type: "circle", source: "facilities", minzoom: DETAIL_ZOOM,
      layout: { "circle-sort-key": ["match", ["get", "status"], "pe", 5, "possible_pe", 4, "possible_parent", 3, 1] },
      paint: {
        "circle-color": color, "circle-opacity": 0.85,
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 5, 3, 10, 6, 14, 9],
        "circle-stroke-color": "#fff", "circle-stroke-width": 1,
      },
    });
    map.on("click", "facilities", (e) => openFacility(e.features[0].properties.id, e.features[0].properties.z3, false));
    map.on("click", "areas", (e) => {  // zoom to the ZIP area
      const f = e.features[0].properties;
      const v = viewFor([f.w, f.s, f.e, f.nn], 0.1);
      map.jumpTo({ center: v.center, zoom: Math.max(v.zoom, DETAIL_ZOOM + 0.3) });
    });
    for (const layer of ["facilities", "areas"]) {
      map.on("mouseenter", layer, () => { map.getCanvas().style.cursor = "pointer"; });
      map.on("mouseleave", layer, () => { map.getCanvas().style.cursor = ""; });
    }
    state.mapReady = true;
    update();
  });
}

function updateMap(detail, shown, areas) {
  if (!state.mapReady) return;
  state.map.getSource("facilities").setData(geojson(detail ? shown : []));
  state.map.getSource("areas").setData(areaGeojson(detail ? [] : areas));
}

// ALL view state lives in the URL (as in healthcare-map): filters, search, the map position and zoom, the open
// facility card, the open owner panel and the About dialog. A copied link reproduces the exact view. Parameters
// are in the hash so updating them never reloads the page or hits the server:
//   #i=<industry|all>&st=<states>&g=<groups>&r=1&q=<text>&c=1&map=<lat>,<lng>,<zoom>&f=<facility id>&o=<owner>&about=1
// (a plain ?query string is read too, so a link written either way works).
const urlParams = () => new URLSearchParams(location.hash.length > 1 ? location.hash.slice(1) : location.search.slice(1));

function writeHash() {
  if (!state.meta || !state.ready) return;
  const active = state.meta.industries.filter((i) => i.status === "active");
  const p = new URLSearchParams();
  if (state.industries.size === active.length) p.set("i", "all");
  else if (!(state.industries.size === 1 && state.industries.has(defaultIndustry(state.meta)))) p.set("i", [...state.industries].join(","));
  if (state.states.size !== state.meta.regions.length) p.set("st", [...state.states].join(","));
  const gsel = GROUPS.filter((g) => g.members.some((m) => state.statuses.has(m))).map((g) => g.id);
  if (gsel.length !== GROUPS.length) p.set("g", gsel.join(","));
  if (state.reviewOnly) p.set("r", "1");
  if (state.showClosed) p.set("c", "1");
  if (state.q) p.set("q", state.q);
  if (state.zip) p.set("zip", state.zip);
  if (state.zip && state.dist) p.set("dist", String(state.dist));
  if (state.map) {
    const c = state.map.getCenter();
    p.set("map", `${c.lat.toFixed(4)},${c.lng.toFixed(4)},${state.map.getZoom().toFixed(1)}`);
  }
  if (state.selected) { p.set("f", state.selected); if (state.selectedZ3) p.set("fz", state.selectedZ3); }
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
  const allStatuses = state.meta.statuses.map((s) => s.id);
  if (p.has("g")) state.statuses = new Set(p.get("g").split(",").flatMap((id) => GROUPS.find((g) => g.id === id)?.members ?? []));
  else if (p.has("s")) state.statuses = new Set(p.get("s").split(","));  // older links listed single statuses
  else state.statuses = new Set(allStatuses);
  state.reviewOnly = p.get("r") === "1";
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
  if (f) { if (state.selected !== f || !$("card").open) openFacility(f, p.get("fz"), false); }
  else if ($("card").open) closeCard();
  const o = p.get("o");
  if (o) { if (state.owner !== o) openOwner(o); }
  else if (!$("owner").hidden) { $("owner").hidden = true; state.owner = null; }
  const wantAbout = p.get("about") === "1";
  if (wantAbout && !$("about").open) { $("about").showModal(); state.aboutOpen = true; }
  else if (!wantAbout && $("about").open) closeAbout();
}

function readHash() {
  applyFilters(state.initial);
  update();
}

if (typeof window !== "undefined") window.addEventListener("hashchange", () => {  // a pasted/edited link or back-forward in the same tab
  if (!state.meta || location.hash === state.lastHash) return;
  const p = urlParams();
  applyFilters(p);
  update();
  applySelection(p);
});

if (typeof window !== "undefined") main().catch((e) => { $("summary").textContent = `Could not load data: ${e.message}`; });

// Node (tests/ai-copy.test.js): the pure text builders.
if (typeof module !== "undefined") module.exports = { state, NO_DATE, sourcesOf, placeDate, listedPlaceDate, ownerDate, placeRowHtml, ownerRowHtml, listedPlaceHtml, ownersHtml, reviewBlock, sourceRowsHtml, aiLinks, aiViewText, aiFacilityText, aiOwnerText, AI_URL_MAX, AI_TEXT_MAX, AI_ROWS_MAX, AI_SHORT };
