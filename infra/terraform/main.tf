# Phase 3a: a Cloud SQL for PostgreSQL 16 database for the live DataChat, plus the secrets the API needs to reach it.
#
# What this file does NOT do, on purpose:
#   * It does not create the three application roles (datachat_owner, datachat_ro, datachat_app). Users created by
#     Terraform or the console are put in the cloudsqlsuperuser group, which is far too powerful for the read-only role.
#     infra/cloud/init_roles.sql creates them with plain SQL instead, so datachat_ro can only SELECT.
#   * It does not deploy Cloud Run. The GitHub Actions workflow still does that; it just gets two extra flags.

data "google_project" "this" {
  project_id = var.project_id
}

locals {
  runtime_sa = "${data.google_project.this.number}-compute@developer.gserviceaccount.com"
}

# ---- APIs ----------------------------------------------------------------------------------------------------------
resource "google_project_service" "sqladmin" {
  service            = "sqladmin.googleapis.com"
  disable_on_destroy = false
}

resource "google_project_service" "secretmanager" {
  service            = "secretmanager.googleapis.com"
  disable_on_destroy = false
}

# ---- Passwords (letters and digits only, so they are safe inside a connection string) -----------------------------
resource "random_password" "admin" {
  length  = 28
  special = false
}

resource "random_password" "owner" {
  length  = 28
  special = false
}

resource "random_password" "ro" {
  length  = 28
  special = false
}

resource "random_password" "app" {
  length  = 28
  special = false
}

# ---- The database server -------------------------------------------------------------------------------------------
resource "google_sql_database_instance" "pg" {
  name                = var.instance_name
  region              = var.region
  database_version    = "POSTGRES_16"
  deletion_protection = var.deletion_protection

  settings {
    tier                        = var.tier
    edition                     = "ENTERPRISE"
    availability_type           = "ZONAL" # one zone: no standby copy, half the price
    disk_type                   = "PD_SSD"
    disk_size                   = var.disk_size_gb
    disk_autoresize             = false # cost cap: the disk never grows on its own
    deletion_protection_enabled = var.deletion_protection

    backup_configuration {
      enabled                        = true
      start_time                     = "21:00" # UTC, which is 02:30 in India
      point_in_time_recovery_enabled = false   # would need extra log storage
    }

    ip_configuration {
      ipv4_enabled = true # a public address exists, but with no authorized networks nothing can connect directly.
      # Cloud Run and the admin scripts reach it through the Cloud SQL connector, which checks IAM first.
    }
  }

  depends_on = [google_project_service.sqladmin]
}

# The built-in admin account. Only the one-time init script uses it.
resource "google_sql_user" "postgres" {
  instance = google_sql_database_instance.pg.name
  name     = "postgres"
  password = random_password.admin.result
}

# ---- Secrets -------------------------------------------------------------------------------------------------------
# Passwords used by the one-time init script (run from Cloud Shell by you).
resource "google_secret_manager_secret" "admin_pw" {
  secret_id = "datachat-pg-admin-password"
  replication {
    auto {}
  }
  depends_on = [google_project_service.secretmanager]
}

resource "google_secret_manager_secret_version" "admin_pw" {
  secret      = google_secret_manager_secret.admin_pw.id
  secret_data = random_password.admin.result
}

resource "google_secret_manager_secret" "owner_pw" {
  secret_id = "datachat-pg-owner-password"
  replication {
    auto {}
  }
  depends_on = [google_project_service.secretmanager]
}

resource "google_secret_manager_secret_version" "owner_pw" {
  secret      = google_secret_manager_secret.owner_pw.id
  secret_data = random_password.owner.result
}

resource "google_secret_manager_secret" "ro_pw" {
  secret_id = "datachat-pg-ro-password"
  replication {
    auto {}
  }
  depends_on = [google_project_service.secretmanager]
}

resource "google_secret_manager_secret_version" "ro_pw" {
  secret      = google_secret_manager_secret.ro_pw.id
  secret_data = random_password.ro.result
}

resource "google_secret_manager_secret" "app_pw" {
  secret_id = "datachat-pg-app-password"
  replication {
    auto {}
  }
  depends_on = [google_project_service.secretmanager]
}

resource "google_secret_manager_secret_version" "app_pw" {
  secret      = google_secret_manager_secret.app_pw.id
  secret_data = random_password.app.result
}

# Connection strings the running API reads. They use the Cloud Run socket path /cloudsql/<connection name>.
# The owner password is NOT given to the running API: it can create tables, and the API never needs to.
resource "google_secret_manager_secret" "coffee_dsn" {
  secret_id = "datachat-pg-coffee-dsn"
  replication {
    auto {}
  }
  depends_on = [google_project_service.secretmanager]
}

resource "google_secret_manager_secret_version" "coffee_dsn" {
  secret      = google_secret_manager_secret.coffee_dsn.id
  secret_data = "postgresql://datachat_ro:${random_password.ro.result}@/coffee?host=/cloudsql/${google_sql_database_instance.pg.connection_name}"
}

resource "google_secret_manager_secret" "app_dsn" {
  secret_id = "datachat-pg-app-dsn"
  replication {
    auto {}
  }
  depends_on = [google_project_service.secretmanager]
}

resource "google_secret_manager_secret_version" "app_dsn" {
  secret      = google_secret_manager_secret.app_dsn.id
  secret_data = "postgresql://datachat_app:${random_password.app.result}@/datachat_app?host=/cloudsql/${google_sql_database_instance.pg.connection_name}"
}

# ---- Who may use what ----------------------------------------------------------------------------------------------
resource "google_project_iam_member" "runtime_sql_client" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${local.runtime_sa}"
}

resource "google_secret_manager_secret_iam_member" "runtime_coffee_dsn" {
  secret_id = google_secret_manager_secret.coffee_dsn.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${local.runtime_sa}"
}

resource "google_secret_manager_secret_iam_member" "runtime_app_dsn" {
  secret_id = google_secret_manager_secret.app_dsn.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${local.runtime_sa}"
}
