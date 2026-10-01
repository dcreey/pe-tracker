output "buckets" {
  description = "Bucket names by purpose; mirrored in config/gcp.yaml for the pipeline."
  value = {
    raw    = google_storage_bucket.raw.name
    staged = google_storage_bucket.staged.name
    site   = google_storage_bucket.site.name
  }
}

output "pipeline_service_account" {
  value = google_service_account.pipeline.email
}

output "web_url" {
  description = "Open directly if web_public = true (unlisted URL, unauthenticated); otherwise open with `gcloud run services proxy web --region us-central1` (see docs/infrastructure.md)."
  value       = google_cloud_run_v2_service.web.uri
}
