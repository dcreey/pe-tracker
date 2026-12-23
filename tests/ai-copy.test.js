// Tests for the "Copy for AI" text builders in web/app.js. Run: node --test tests/
// (Kept outside web/, because `pipeline push` uploads everything in web/.)
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const ai = require("../web/app.js");

const meta = {
  built: "2026-10-08",
  regions: [{ state: "IL", name: "Illinois" }, { state: "OH", name: "Ohio" }],
  industries: [
    { id: "nursing_home", label: "Nursing homes", status: "active", source: "CMS Provider Information and Ownership" },
    { id: "dentist", label: "Dentists", status: "active", source: "Overture Maps Places, the NPI registry, and the practices' own websites" },
  ],
  statuses: [
    { id: "pe", label: "Private equity-backed" },
    { id: "possible_pe", label: "Possible PE (review)" },
    { id: "possible_parent", label: "Possible chain or outside owner (review)" },
    { id: "corporate", label: "Corporate chain" },
    { id: "independent", label: "Independent" },
  ],
};

const row = (i, extra = {}) => ({
  id: `dentist:${i}`, industry: "dentist", name: `Smile Dental ${i}`, address: "1 Main St", city: "Springfield", state: "IL", zip: "62701",
  status: "independent", confidence: "low", parent: null, evidence: "No chain, parent or outside owner found", owners: [], ...extra,
});

const view = (extra = {}) => ({
  url: "https://who-owns-it.usefulailab.org/#i=dentist&map=39.8,-89.6,11.0", detail: true, industries: ["dentist"], states: ["Illinois", "Ohio"],
  zip: "", dist: 0, q: "", groups: null, reviewOnly: false, showClosed: false, center: [39.8, -89.6], zoom: 11,
  counts: { independent: 2, possible_pe: 1 }, rows: [row(1, { status: "possible_pe", confidence: "low", evidence: "Name looks like an investment vehicle" }), row(2), row(3)],
  hidden: 0, areas: 0, onMap: 0, ownerHits: [], ...extra,
});

test("view text: link, filters, counts, rows, caveats, question", () => {
  const t = ai.aiViewText(meta, view());
  assert.match(t, /^Who Owns It\? .*View: https:\/\/who-owns-it\.usefulailab\.org\/#i=dentist&map=39\.8,-89\.6,11\.0/);
  assert.match(t, /only the places on screen, not statewide totals/);
  assert.match(t, /\| Possible PE \(review\) \(needs review: unreviewed lead\) \| 1 \| 33% \|/);  // shares of 10% or more are whole numbers
  assert.match(t, /\| Total \| 3 \| 100% \|/);
  assert.match(t, /Smile Dental 1 \| Dentists \| Springfield \| 62701 \| Possible PE \(review\) \(needs review: unreviewed lead\) \| low \| — \| Name looks like an investment vehicle/);
  assert.match(t, /“Independent” is the absence of evidence, not proof/);
  assert.match(t, /Suggested question: /);
  assert.match(t, /If something isn't in it, say so rather than guess/);
  assert.doesNotMatch(t, /Showing the first/);  // nothing left out
});

test("view text: zoomed out has counts and no rows", () => {
  const t = ai.aiViewText(meta, view({ detail: false, rows: [], areas: 12, onMap: 3 }));
  assert.match(t, /across Illinois and Ohio/);
  assert.match(t, /counts for 12 ZIP areas/);
  assert.match(t, /Zoom in on the map to list individual places/);
  assert.doesNotMatch(t, /\| Name \|/);
});

test("view text: capped at the row and size limits, and says how many of how many", () => {
  const long = "x".repeat(400);
  const rows = Array.from({ length: 500 }, (_, i) => row(i, { evidence: long }));
  const t = ai.aiViewText(meta, view({ rows, counts: { independent: 500 } }));
  assert.ok(t.length <= ai.AI_TEXT_MAX, `length ${t.length}`);
  const m = t.match(/Showing the first (\d+) of 500 places\. The full list is on the page: https:/);
  assert.ok(m, "names the cap");
  assert.ok(Number(m[1]) > 0 && Number(m[1]) < ai.AI_ROWS_MAX);
  const short = ai.aiViewText(meta, view({ rows: Array.from({ length: 150 }, (_, i) => row(i)), counts: { independent: 150 } }));
  assert.match(short, /Showing the first 100 of 150 places/);
});

test("table cells: pipes escaped, newlines collapsed", () => {
  const t = ai.aiViewText(meta, view({ rows: [row(1, { name: "A | B\nDental" })] }));
  assert.match(t, /\| A \\\| B Dental \|/);
});

test("facility text keeps the site's wording and rounds shares", () => {
  const owners = {
    acme: { name: "Acme Dental Partners", sponsor: { name: "Big Fund LP", reviewed: false }, flags: ["private_equity"] },
    holdco: { name: "Holdco LLC" },
  };
  const r = row(7, {
    status: "possible_pe", confidence: "medium", evidence: "Owner Acme Dental Partners is reportedly backed by Big Fund LP", rating: 3.5,
    owners: [{ n: "Acme Dental Partners", e: "acme", role: "owner", pct: 51.0, since: "2024-09-03" }, { n: "Holdco LLC", e: "holdco", role: "manager", pct: 33.333, since: "" }],
  });
  const t = ai.aiFacilityText(meta, owners, r, "https://who-owns-it.usefulailab.org/#f=dentist:7");
  assert.match(t, /Page: https:\/\/who-owns-it\.usefulailab\.org\/#f=dentist:7/);
  assert.match(t, /Ownership status: Possible PE \(review\) \(needs review: unreviewed lead\)/);
  assert.match(t, /Evidence \(the site's own sentence\): Owner Acme Dental Partners is reportedly backed by Big Fund LP/);
  assert.match(t, /Our confidence: medium/);
  assert.match(t, /CMS rating: 3\.5 of 5 stars/);
  assert.match(t, /\| Acme Dental Partners \| Owner \| 51% \| 2024-09-03 \| Reportedly backed by Big Fund LP \(not yet reviewed\); reports to CMS that it is a private equity company \(self-reported\) \|/);
  assert.match(t, /\| Holdco LLC \| Managing \| 33\.3% \|/);
  assert.doesNotMatch(t, /Private equity-backed:/);  // the pe definition is not added for a possible_pe place
  assert.match(t, /Possible PE \(review\): Evidence points to private equity but has not been reviewed/);
});

test("owner text: review verdict, capped facility list", () => {
  const facs = Array.from({ length: 261 }, (_, i) => [`nursing_home:${i}`, `Home ${String(i).padStart(3, "0")}`, "nursing_home", "Peoria", "pe", 0, 0, "616"]);
  const owners = { big: { name: "Big Care", kind: "operator", total: 261, industries: { nursing_home: 261 }, statuses: { pe: 261 }, facs,
    review: { verdict: "pe", summary: "Bought by Fund X in 2021.", date: "2026-09-01", sources: [{ title: "Press release", url: "https://example.org/pr" }] } } };
  const t = ai.aiOwnerText(meta, owners, "big", "https://who-owns-it.usefulailab.org/#o=big");
  assert.match(t, /- Reviewed: private equity-backed: Bought by Fund X in 2021\. Reviewed 2026-09-01\. Based on press releases/);
  assert.match(t, /Press release \(https:\/\/example\.org\/pr\)/);
  assert.match(t, /Showing the first 100 of 261 facilities/);
  assert.match(t, /\| Home 000 \| Nursing homes \| Peoria \| Private equity-backed \|/);
  assert.ok(t.length <= ai.AI_TEXT_MAX);
  assert.doesNotMatch(t, /undefined|null|NaN/);
});

test("Ask links: data in the link only under the URL limit", () => {
  const small = ai.aiLinks("short text");
  assert.equal(small.inline, true);
  assert.equal(small.links.length, 4);
  assert.equal(small.links[0].href, "https://claude.ai/new?q=short%20text");
  assert.ok(small.links.some((l) => l.href.startsWith("https://www.perplexity.ai/?q=")));
  const big = ai.aiLinks("y".repeat(ai.AI_URL_MAX));
  assert.equal(big.inline, false);
  for (const l of big.links) {
    assert.ok(l.href.length <= ai.AI_URL_MAX);
    assert.ok(l.href.endsWith(encodeURIComponent(ai.AI_SHORT)));
  }
});
