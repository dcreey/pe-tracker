# PE Tracker — Project Context

## Summary

A free map showing whether local businesses are independently owned, part of a corporate chain, or backed by private equity, filterable by industry. Public records only. Pilot: Illinois.

## Industries

Industry is a first-class filter. Every source maps into one facility schema, so adding an industry means adding a source, not changing the app.

| Industry | Status | Source | Ownership signal |
| --- | --- | --- | --- |
| Nursing homes | active | CMS Provider Information + Ownership | federal owner disclosures, chain affiliation |
| Dialysis | active | CMS Dialysis Facility Compare | chain organization |
| Hospice, home health | active (listing) | CMS general info | profit status only; PECOS owner files next |
| Dentists, vets | active (pilot) | Overture Maps Places (~4.2k IL places) | name match vs chain list + website scrape on a 100-site sample |
| Physician specialties | planned | NPPES taxonomy codes | NPPES group affiliation, scrape |
| Home services, funeral homes | planned | Overture Maps | website scrape + classifier |

## Ownership statuses

`pe` (reviewed match in `config/pe_firms.yaml`), `possible_pe` (owner name looks like an investment vehicle; unconfirmed), `corporate`, `independent`, `nonprofit`, `unknown`. Every row carries an `evidence` sentence. A missing flag never means "proven independent".

## Pipeline

Free-first, mirroring healthcare-map: Python (uv/mise) → Parquet staged in GCS → static JSON → vanilla-JS MapLibre site on Cloud Run. See README.

Dentists and vets need website scraping + an LLM classifier (the rough draft's Phases 1-3). The pilot constraint is **spend nothing**: validate on a small Illinois subset with free tooling (plain HTTP fetch, regex/heuristics, a free-tier or local model) before deciding whether any paid scraping is worth it.

## Open items

- Review and extend `config/pe_firms.yaml` (currently one unverified seed entry). The Illinois nursing-home owner list is the first place to look.
- Join CMS PECOS owner files for hospice and home health.
- Self-hosted basemap (currently CARTO's free style, fine for a private pilot, not for launch).
- Dentist/vet: hand-check the 100-site sample against reality, filter website-vendor copyright lines, then raise `--limit` gradually (3.7k IL sites have websites; ~2.5 min per 100 at 8 workers).
- Provision `pe-tracker-prod` with Terraform (not yet applied).
