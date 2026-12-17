# PE Tracker

Pipeline + static site mapping private-equity / corporate ownership of local businesses. Pilot region: Illinois. GCP project `pe-tracker-prod`.

- `healthcare-map` (../healthcare-map) is a design reference only. Never modify it.
- Run things through `mise exec -- uv run pipeline ...`. Cloud resources are Terraform only (docs/infrastructure.md).
- Never state that a company is PE-owned unless it is a reviewed entry in `config/pe_firms.yaml`. Heuristic flags are `possible_pe`.
- Cost rule: no paid APIs for the pilot. Free sources only; validate on small subsets before scaling.
- No file published to the site bucket may be over 128 MiB (`MAX_FILE` in `pipeline/storage.py`; `push` refuses). CDNs only cache files up to a size. Split bigger outputs into content-named pieces, as `pipeline/basemap.py` does.
- Caching: content-named files (`basemap/tiles/`) are cached forever; everything else is `public, max-age=300, s-maxage=31536000` and cleared by purging the CDN after each push. Keep `pipeline/storage.py` and `web/_config/nginx.conf` in step (docs/cdn.md).
