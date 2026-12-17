variable "project_id" {
  description = "GCP project that holds everything."
  type        = string
  default     = "pe-tracker-prod"
}

variable "region" {
  description = "Region for buckets and future compute. us-central1 is close to Illinois and among the cheapest."
  type        = string
  default     = "us-central1"
}

variable "site_public" {
  description = "Grant public read on the site bucket. Leave false until the site launches."
  type        = bool
  default     = false
}

variable "raw_retention_days" {
  description = "Days to keep raw downloads. They can always be re-fetched."
  type        = number
  default     = 30
}

variable "web_viewers" {
  description = "Principals allowed to open the website through `gcloud run services proxy` when web_public is false."
  type        = list(string)
  default     = ["user:dcreey@gmail.com"]
}

variable "web_public" {
  description = "Allow unauthenticated access to the website's Cloud Run URL (unlisted, not linked anywhere, but not access-controlled). Leave false normally; flip on to share a link, then back off."
  type        = bool
  default     = true # public: the CDN reads it (docs/cdn.md)
}

variable "web_image" {
  description = "Stock nginx image that serves the site bucket (mounted read-only); no custom build needed."
  type        = string
  default     = "nginx:1.30.9-alpine" # stable; keep current: nginx security releases are frequent
}

variable "custom_domain" {
  description = "Public hostname mapped to the web service, for the CDN (docs/cdn.md). Empty until the domain is verified in Search Console; then who-owns-it.usefulailab.org."
  type        = string
  default     = "who-owns-it.usefulailab.org"
}
