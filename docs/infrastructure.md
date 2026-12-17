# Infrastructure

Everything runs in GCP project **`pe-tracker-prod`** (`us-central1`), managed by Terraform in [`infra/terraform`](../infra/terraform) except the state bucket. Same layout as healthcare-map. Don't create or change resources in the console or with `gcloud`; change the Terraform and apply it.

Authenticate once: `mise exec -- gcloud auth login && mise exec -- gcloud config set project pe-tracker-prod`.

## Bootstrap (one time, by hand)

```sh
mise exec -- gcloud storage buckets create gs://pe-tracker-prod-tfstate \
  --project=pe-tracker-prod --location=us-central1 \
  --uniform-bucket-level-access --public-access-prevention
mise exec -- gcloud storage buckets update gs://pe-tracker-prod-tfstate --versioning
```

## Apply

```sh
cd infra/terraform && ./tf init && ./tf plan -out=tfplan && ./tf apply tfplan
```

| Resource | Purpose |
| --- | --- |
| `pe-tracker-prod-raw` | Source downloads; deleted after 30 days |
| `pe-tracker-prod-staged` | Working Parquet per region; versioned |
| `pe-tracker-prod-site` | Website (`web/` at the root) + `data/` JSON; private, served through Cloud Run |
| `pipeline@` service account | Object admin on the three buckets; no keys |
| Cloud Run `web` | Public nginx (`nginx:1.30.9-alpine`; keep it on the current stable release) serving the site bucket: https://web-alidzc5kwq-uc.a.run.app |

Publish with `pipeline push`. Bucket names are mirrored in `config/gcp.yaml`.

**No published site file may be over 128 MiB** (`MAX_FILE` in `pipeline/storage.py`; `push` refuses otherwise). CDNs only cache files up to a size (512 MB on Cloudflare's free plan), and a cache miss on a big file is slow and costly. Split anything bigger into content-named pieces, as `pipeline/basemap.py` does. Caching is described in [cdn.md](cdn.md#after-each-pipeline-push).

## Making the site public

The Cloud Run service is public (`web_public = true`); the site bucket stays private (`site_public = false`). The public address is https://who-owns-it.usefulailab.org: Cloudflare in front of the Cloud Run service, through a Cloud Run domain mapping (`custom_domain`). The full setup is in [cdn.md](cdn.md).
