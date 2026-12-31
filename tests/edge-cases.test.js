// Edge-case tests for web/app.js helpers. Run: node --test tests/
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const app = require("../web/app.js");

const meta = {
  built: "2026-10-08",
  regions: [{ state: "IL", name: "Illinois" }],
  industries: [{ id: "dentist", label: "Dentists", status: "active", source: "Overture" }],
  statuses: [{ id: "independent", label: "Independent" }],
};

test("placeDate with read_on does not crash when meta.dates is absent", () => {
  const r = {
    id: "dentist:1", industry: "dentist", name: "Test Dental", address: "1 Main St", city: "Springfield", state: "IL",
    zip: "62701", status: "independent", confidence: "low", parent: null,
    evidence: "Checked 1 website page(s): no known chain or owner named.", read_on: "2026-10-02", owners: [],
  };
  assert.equal(app.placeDate(meta, r), "Updated Oct 2, 2026 (practice website)");
});

test("ownersHtml preserves unknown role labels instead of rendering undefined", (t) => {
  const before = { meta: app.state.meta, owners: app.state.owners };
  t.after(() => Object.assign(app.state, before));
  app.state.meta = meta;
  app.state.owners = {};
  const html = app.ownersHtml({
    industry: "dentist", state: "IL", parent_e: "",
    owners: [{ n: "Mystery LLC", e: "mystery", role: "trustee", pct: null, since: "" }],
  });
  assert.match(html, /trustee/);
  assert.doesNotMatch(html, /undefined/);
});

test("aiFacilityText keeps explicit zero values rather than treating them as missing", () => {
  const r = {
    id: "dentist:2", industry: "dentist", name: "Zero Check", address: "2 Main St", city: "Springfield", state: "IL",
    zip: "62701", status: "independent", confidence: "low", parent: null,
    evidence: "Checked 1 website page(s): no known chain or owner named.", size: 0, size_unit: "beds", rating: 0, owners: [],
  };
  const text = app.aiFacilityText(meta, {}, r, "https://who-owns-it.usefulailab.org/");
  assert.match(text, /- Size: 0 beds/);
  assert.match(text, /- CMS rating: 0 of 5 stars/);
});
