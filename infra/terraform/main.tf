locals {
  labels = {
    app        = "pe-tracker"
    managed-by = "terraform"
  }
}

resource "google_project_service" "apis" {
  for_each = toset([
    "storage.googleapis.com",
    "iam.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "run.googleapis.com",
  ])
  service            = each.value
  disable_on_destroy = false
}

# --- Data buckets -----------------------------------------------------------------
#
# raw     source downloads (CMS JSON, later scraped pages); disposable
# staged  the pipeline's working Parquet: facilities, ownership, classifications
# site    static output served to the website: JSON for the website

resource "google_storage_bucket" "raw" {
  name                        = "${var.project_id}-raw"
  location                    = var.region
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  labels                      = local.labels

  # Re-fetchable from the sources, so no soft-delete copies and a short lifetime.
  soft_delete_policy {
    retention_duration_seconds = 0
  }
  lifecycle_rule {
    condition {
      age = var.raw_retention_days
    }
    action {
      type = "Delete"
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_storage_bucket" "staged" {
  name                        = "${var.project_id}-staged"
  location                    = var.region
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  labels                      = local.labels

  # Keep recent overwritten versions so a bad pipeline run can be rolled back.
  versioning {
    enabled = true
  }
  lifecycle_rule {
    condition {
      days_since_noncurrent_time = 14
    }
    action {
      type = "Delete"
    }
  }
  lifecycle_rule {
    condition {
      num_newer_versions = 3
    }
    action {
      type = "Delete"
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_storage_bucket" "site" {
  name                        = "${var.project_id}-site"
  location                    = var.region
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = var.site_public ? "inherited" : "enforced"
  labels                      = local.labels

  cors {
    origin          = ["*"]
    method          = ["GET", "HEAD"]
    response_header = ["Content-Type", "Content-Encoding", "Cache-Control"]
    max_age_seconds = 3600
  }

  depends_on = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "site_public_read" {
  count  = var.site_public ? 1 : 0
  bucket = google_storage_bucket.site.name
  role   = "roles/storage.objectViewer"
  member = "allUsers"
}

# --- Pipeline identity ------------------------------------------------------------
#
# For scheduled runs later (Cloud Run jobs etc.). Local runs use your own credentials.
# No keys are created; attach this account to compute or impersonate it.

resource "google_service_account" "pipeline" {
  account_id   = "pipeline"
  display_name = "PE Tracker data pipeline"
  depends_on   = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "pipeline_rw" {
  for_each = {
    raw    = google_storage_bucket.raw.name
    staged = google_storage_bucket.staged.name
    site   = google_storage_bucket.site.name
  }
  bucket = each.value
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.pipeline.email}"
}

# --- Private website ----------------------------------------------------------------
#
# Cloud Run serves the site bucket with a stock nginx image; the bucket is mounted
# read-only (Cloud Storage volume), so publishing is just `pipeline push`. Only
# var.web_viewers may invoke it; they open it with `gcloud run services proxy`.

resource "google_service_account" "web" {
  account_id   = "web-site"
  display_name = "PE Tracker website (reads the site bucket)"
  depends_on   = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "web_read_site" {
  bucket = google_storage_bucket.site.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.web.email}"
}

resource "google_cloud_run_v2_service" "web" {
  name                = "web"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_ALL"
  labels              = local.labels

  template {
    service_account       = google_service_account.web.email
    execution_environment = "EXECUTION_ENVIRONMENT_GEN2" # required for Cloud Storage volumes

    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }

    containers {
      image   = var.web_image
      command = ["nginx"]
      # Custom nginx.conf (gzip + real Cache-Control; see web/_config/nginx.conf) instead of the
      # image's default, which serves everything uncompressed and ignores GCS object metadata.
      args = ["-c", "/etc/nginx/custom/nginx.conf"]
      ports {
        name           = "h2c" # HTTP/2 end to end: no 32 MiB response limit (web/_config/nginx.conf)
        container_port = 80
      }
      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle = true
      }
      volume_mounts {
        name       = "site"
        mount_path = "/usr/share/nginx/html"
      }
      volume_mounts {
        name       = "site"
        mount_path = "/etc/nginx/custom"
        sub_path   = "_config"
      }
    }

    volumes {
      name = "site"
      gcs {
        bucket    = google_storage_bucket.site.name
        read_only = true
      }
    }
  }

  depends_on = [google_project_service.apis, google_storage_bucket_iam_member.web_read_site]
}

resource "google_cloud_run_v2_service_iam_member" "web_viewers" {
  for_each = toset(var.web_viewers)
  name     = google_cloud_run_v2_service.web.name
  location = google_cloud_run_v2_service.web.location
  role     = "roles/run.invoker"
  member   = each.value
}

resource "google_cloud_run_v2_service_iam_member" "web_public" {
  count    = var.web_public ? 1 : 0
  name     = google_cloud_run_v2_service.web.name
  location = google_cloud_run_v2_service.web.location
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# The CDN (Cloudflare) reaches the service at the public hostname. Cloud Run picks the service by the Host header,
# and Cloudflare's free plan can't rewrite it, so the hostname is mapped to the service here (free). See docs/cdn.md.
resource "google_cloud_run_domain_mapping" "web" {
  count    = var.custom_domain == "" ? 0 : 1
  location = var.region
  name     = var.custom_domain
  metadata {
    namespace = var.project_id
  }
  spec {
    route_name = google_cloud_run_v2_service.web.name
  }
}
