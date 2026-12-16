output "connection_name" {
  description = "Put this in the GitHub repository variable SQL_CONNECTION."
  value       = google_sql_database_instance.pg.connection_name
}

output "instance_name" {
  value = google_sql_database_instance.pg.name
}
