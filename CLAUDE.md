# PE Tracker

Pipeline + static site mapping private-equity / corporate ownership of local businesses. Pilot region: Illinois. GCP project `pe-tracker-prod`.

- `healthcare-map` (../healthcare-map) is a design reference only. Never modify it.
- Run things through `mise exec -- uv run pipeline ...`. Cloud resources are Terraform only (docs/infrastructure.md).
- Never state that a company is PE-owned unless it is a reviewed entry in `config/pe_firms.yaml`. Heuristic flags are `possible_pe`.
- Cost rule: no paid APIs for the pilot. Free sources only; validate on small subsets before scaling.
