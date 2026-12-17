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
| `pe-tracker-prod-site` | Website (`web/` at the root) + `data/` JSON; private until `site_public = true` |
| `pipeline@` service account | Object admin on the three buckets; no keys |
| Cloud Run `web` | Private nginx serving the site bucket; open with `gcloud run services proxy web --region us-central1 --port 8080` |

Publish with `pipeline push`. Bucket names are mirrored in `config/gcp.yaml`.

## Making the site public

Set `site_public = true` (in a `terraform.tfvars` or with `-var`) and apply. This grants `allUsers` read access on the site bucket only. The public address is https://who-owns-it.usefulailab.org, served through a Bunny CDN pull zone; the full setup is in [cdn.md](cdn.md).
