variable "project_id" {
  description = "Google Cloud project that already runs the API and the web app."
  type        = string
  default     = "datachat-517215"
}

variable "region" {
  description = "Keep the database in the same region as Cloud Run, so queries stay fast and free of network charges."
  type        = string
  default     = "asia-south1"
}

variable "instance_name" {
  description = "Name of the Cloud SQL instance."
  type        = string
  default     = "datachat-pg"
}

variable "tier" {
  description = "Machine size. db-f1-micro is the smallest shared-core size. Check its price for PostgreSQL in the Pricing Calculator before applying."
  type        = string
  default     = "db-f1-micro"
}

variable "disk_size_gb" {
  description = "SSD size. Auto-resize is OFF on purpose, so the disk can never grow your bill by itself."
  type        = number
  default     = 10
}

variable "deletion_protection" {
  description = "Stops an accidental delete. The teardown script switches it off first."
  type        = bool
  default     = true
}
