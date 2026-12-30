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

// Lab rule 38: every kind of entry shows its own date, on the page and in the copied text, and one with no date says so.
test("every entry shows its date", (t) => {
  const dated = { ...meta, dates: {
    sources: {
      cms_nursing_home: { as_of: "2026-08-01", copied: { IL: "2026-10-01", OH: "2026-10-04" } },
      owners_nursing_home: { as_of: null, copied: { US: "2026-10-02" } }, owners_hospice: { as_of: "2026-07-17", copied: { US: "2026-10-02" } },
      cms_hospice: { as_of: null, copied: { IL: "2026-10-01" } }, cms_dialysis: { as_of: null, copied: { IL: "2026-10-01" } },
      overture: { as_of: "2026-09-23", copied: { IL: "2026-10-02", OH: "2026-10-04" } }, npi: { as_of: "2026-09-13", copied: { US: "2026-10-02" } },
      website: { as_of: null, copied: { IL: "2026-10-02", OH: "2026-10-04" } }, il_licenses: { as_of: null, copied: { IL: "2026-10-05" } },
    },
    chains: { "big-smiles": { name: "Big Smiles", reviewed: "2026-10-05" }, "new-smiles": { name: "New Smiles", reviewed: null } },
    archived: { "dentist:40": "2015-03-02", "dentist:41": "" },
  } };
  const before = { meta: ai.state.meta, owners: ai.state.owners, overview: ai.state.overview };
  t.after(() => Object.assign(ai.state, before));
  ai.state.meta = dated;
  ai.state.overview = { 627: { n: [["dentist", "pe", 0, "IL", 9]] }, 432: { n: [["dentist", "pe", 0, "OH", 9]] } };

  const checked = "Checked 3 website page(s): no known chain or owner named.";
  const cases = [  // a place, and the date it must show
    [row(1, { evidence: checked }), "Updated Oct 2, 2026 (practice website)"],
    [row(2, { evidence: checked, state: "OH" }), "Updated Oct 4, 2026 (practice website)"],
    [row(3, { evidence: checked, read_on: "2027-01-31" }), "Updated Jan 31, 2027 (practice website)"],
    [row(40, { evidence: checked }), "Updated Oct 2, 2026 (Internet Archive copy of its website, saved Mar 2, 2015)"],
    [row(41, { evidence: checked }), "Updated Oct 2, 2026 (Internet Archive copy of its website, saved on an unknown date)"],
    [row(5, { evidence: "No website. Registry record (NPI 1) shows a stand-alone practice" }), "Updated Oct 2, 2026 (NPI registry dated Sep 13, 2026)"],
    [row(6, { status: "pe", parent: "Big Smiles", evidence: "Website text “x” matches Big Smiles, owned by Fund" }), "Chain reviewed Oct 5, 2026 · Updated Oct 2, 2026 (practice website)"],
    [row(7, { status: "corporate", parent: "New Smiles", evidence: "CMS/source name “x” matches the New Smiles chain" }), "Chain not reviewed yet · Updated Oct 2, 2026 (Overture Maps listing dated Sep 23, 2026)"],
    // A lead passed on from a neighbor names a reviewed chain, but nobody reviewed this place's link to it.
    [row(8, { status: "possible_parent", parent: "Big Smiles", evidence: "Same street address as “Y”, which is flagged (pe: Website text “x” matches Big Smiles); inherited, unreviewed" }), "Updated Oct 2, 2026 (Overture Maps listing dated Sep 23, 2026; practice website)"],
    [row(9, { status: "local_group", evidence: "2 locations that share a website are all in Peoria: a local group, with no sign of an outside owner. (Shares the website a.com with 1 other location)" }), "Updated Oct 2, 2026 (Overture Maps listing dated Sep 23, 2026; practice website)"],
    [row(10, { industry: "nursing_home", evidence: "No chain affiliation in CMS data" }), "Updated Oct 1, 2026 (CMS nursing home file dated Aug 1, 2026)"],
    [row(11, { industry: "hospice", evidence: "CMS owner records show no organization" }), "Updated Oct 2, 2026 (CMS hospice owner records dated Jul 17, 2026)"],
    [row(12, { industry: "dialysis", evidence: "No chain affiliation in CMS data" }), "Updated Oct 1, 2026 (CMS dialysis list)"],
    [row(13, { status: "unknown", evidence: "Ownership unknown: no website listed" }), "Not checked yet"],
    [row(14, { status: "unknown", evidence: "Ownership unknown: no website listed", closure_note: "Listed under A B, whose Illinois license is not renewed" }), "Not checked yet · closing: updated Oct 5, 2026 (Illinois license records)"],
    [row(15, { evidence: "A sentence we don't know" }), "Not checked yet"],
  ];
  const url = "https://who-owns-it.usefulailab.org/";
  const copied = ai.aiViewText(dated, view({ rows: cases.map(([r]) => r) }));
  for (const [r, want] of cases) {
    assert.equal(ai.placeDate(dated, r), want);
    assert.ok(ai.placeRowHtml(r).includes(`<span class="when">${want}</span>`), `list row ${r.id}`);
    assert.ok(ai.aiFacilityText(dated, {}, r, url).includes(`- Date of this ownership information: ${want}\n`), `copied place ${r.id}`);
    assert.ok(copied.split("\n").some((l) => l.startsWith(`| ${r.name} |`) && l.endsWith(`| ${want} |`)), `copied list row ${r.id}`);
  }

  // Owners and chains: the search list, a place's owners, the panel's facilities, and the copied text.
  const facs = [["dentist:90", "Smile A", "dentist", "Springfield", "pe", 0, 0, "627"], ["dentist:91", "Smile B", "dentist", "Columbus", "pe", 0, 0, "432"]];
  const chain = (extra) => ({ kind: "chain", total: 2, industries: { dentist: 2 }, statuses: { pe: 2 }, facs, ...extra });
  const owners = {
    "big-smiles": chain({ name: "Big Smiles", children: ["kid"], review: { verdict: "pe", summary: "Bought.", date: "2026-10-05", sources: [] } }),
    "new-smiles": chain({ name: "New Smiles" }),
    kid: { name: "Kid LLC", kind: "owner", parent: "big-smiles", total: 1, industries: { nursing_home: 1 }, statuses: { corporate: 1 }, facs: [["nursing_home:1", "Home", "nursing_home", "Springfield", "corporate", 0, 0, "627"]] },
    bare: { name: "Bare", kind: "chain", total: 1, industries: { dentist: 1 }, statuses: { unknown: 1 }, facs: [["dentist:92", "Smile C", "dentist", "Peoria", "unknown", 0, 0, "627"]] },
  };
  ai.state.owners = owners;
  const sources = "Updated Oct 2–4, 2026 (Overture Maps listing dated Sep 23, 2026 or practice website)";
  const kid = "Updated Oct 1, 2026 (CMS nursing home file dated Aug 1, 2026); Oct 2, 2026 (CMS nursing home owner records)";
  for (const [e, want] of [["big-smiles", `Reviewed Oct 5, 2026 · ${sources}`], ["new-smiles", `Not reviewed yet · ${sources}`], ["kid", kid], ["bare", "Not checked yet"]]) {
    assert.equal(ai.ownerDate(dated, e, owners[e]), want);
    assert.ok(ai.ownerRowHtml([e, owners[e]]).includes(`<span class="when">${want}</span>`));
    assert.ok(ai.aiOwnerText(dated, owners, e, url).includes(`- Date of this information: ${want}\n`));
  }
  const text = ai.aiOwnerText(dated, owners, "big-smiles", url);
  assert.ok(text.includes(`Kid LLC (${kid})`));
  assert.match(text, /\| Smile A \|.*\| Updated Oct 2, 2026 \(Overture Maps listing dated Sep 23, 2026 or practice website\) \|/);
  assert.match(text, /\| Smile B \|.*\| Updated Oct 4, 2026 /);
  assert.match(ai.listedPlaceHtml({ id: "dentist:92", name: "Smile C", industry: "dentist", city: "Peoria", status: "unknown", z3: "627" }), /<span class="when">Not checked yet<\/span>/);
  assert.match(ai.reviewBlock({ verdict: "pe", summary: "x" }), /Not checked yet/);
  const home = row(20, { industry: "nursing_home", status: "corporate", evidence: "Part of the X chain per CMS", parent_e: "big-smiles",
    owners: [{ n: "Kid LLC", e: "kid", role: "owner", pct: 100, since: "2010" }, { n: "Lone LLC", e: "", role: "manager", pct: null, since: "" }] });
  assert.equal(ai.ownersHtml(home).match(/class="when"/g).length, 3);  // the chain and both owners
  assert.match(ai.aiFacilityText(dated, owners, home, url), /\| Lone LLC \|.*\| Updated Oct 1, 2026 \(CMS nursing home file/);
  const hits = ai.aiViewText(dated, view({ q: "big", ownerHits: [{ ...owners["big-smiles"], date: ai.ownerDate(dated, "big-smiles", owners["big-smiles"]) }, owners.bare] }));
  assert.match(hits, /\| Big Smiles \| 2 \| Dentists 2 \| Reviewed Oct 5, 2026 · Updated/);
  assert.match(hits, /\| Bare \| 1 \| Dentists 1 \| Not checked yet \|/);
  assert.match(ai.sourceRowsHtml(dated), /<td>CMS nursing home file<\/td><td>Illinois Oct 1, 2026; Ohio Oct 4, 2026<\/td><td>Aug 1, 2026<\/td>/);

  // Data built before dates existed: nothing borrows the build date.
  assert.equal(ai.placeDate(meta, cases[0][0]), "Not checked yet");
  assert.equal(ai.ownerDate(meta, "new-smiles", owners["new-smiles"]), "Not checked yet");
});
