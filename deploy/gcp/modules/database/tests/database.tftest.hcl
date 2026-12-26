# Runs against a mocked Google provider: no project, no credentials. Each run checks a
# property ADR 0107 promises.

mock_provider "google" {
  mock_resource "google_sql_database_instance" {
    defaults = {
      dns_name = ""
      dns_names = [
        { connection_type = "PRIVATE_SERVICES_ACCESS", dns_scope = "INSTANCE", name = "0123456789ab.3e753kupt8481.europe-west1.sql-psa.goog." },
        { connection_type = "PRIVATE_SERVICES_ACCESS", dns_scope = "CLUSTER", name = "1m2i919vgq4hn.3e753kupt8481.global.sql-psa.goog." },
      ]
      private_ip_address = "10.40.240.5"
      connection_name    = "iki-test-project:europe-west1:iki-test"
    }
  }
}

variables {
  name               = "iki-test"
  project_id         = "iki-test-project"
  region             = "europe-west1"
  network_id         = "projects/iki-test-project/global/networks/iki-test"
  allocated_ip_range = "iki-test-services"
  kms_key            = "projects/iki-test-project/locations/europe-west1/keyRings/iki-test/cryptoKeys/database"
  backup_location    = "europe-west4"
}

run "it_survives_losing_a_zone" {
  assert {
    condition     = one(google_sql_database_instance.this.settings).availability_type == "REGIONAL"
    error_message = "The database should be highly available across two zones."
  }
}

run "it_is_encrypted_with_a_key_of_its_own" {
  assert {
    condition     = google_sql_database_instance.this.encryption_key_name == var.kms_key
    error_message = "The database should be encrypted with their own keys."
  }
}

run "nobody_outside_reaches_it_and_every_connection_is_tls" {
  assert {
    condition     = !one(one(google_sql_database_instance.this.settings).ip_configuration).ipv4_enabled && one(one(google_sql_database_instance.this.settings).ip_configuration).private_network == var.network_id
    error_message = "The database should have a private address only."
  }
  assert {
    condition     = one(one(google_sql_database_instance.this.settings).ip_configuration).ssl_mode == "ENCRYPTED_ONLY"
    error_message = "Every connection should use TLS."
  }
  assert {
    condition     = one(one(google_sql_database_instance.this.settings).ip_configuration).server_ca_mode == "GOOGLE_MANAGED_CAS_CA"
    error_message = "Its certificate should name its host, for verify-full."
  }
  assert {
    condition     = output.address == "0123456789ab.3e753kupt8481.europe-west1.sql-psa.goog." && google_dns_managed_zone.this.dns_name == "0123456789ab.3e753kupt8481.europe-west1.sql-psa.goog." && google_dns_record_set.this.rrdatas == tolist(["10.40.240.5"])
    error_message = "Its DNS name should resolve to its private address inside the VPC."
  }
}

run "connections_and_ddl_are_logged_through_pgaudit" {
  assert {
    condition = alltrue(flatten([for i in [google_sql_database_instance.this] : [
      for f in [
        "log_connections=on", "log_disconnections=on", "log_checkpoints=on", "log_lock_waits=on",
        "log_statement=ddl", "cloudsql.enable_pgaudit=on",
        "pgaudit.log=ddl,role", "cloudsql.iam_authentication=on",
      ] : contains([for d in one(i.settings).database_flags : "${d.name}=${d.value}"], f)
    ]]))
    error_message = "Connections, locks, errors, DDL and role changes should be logged, on the database and its standby, and IAM sign-in on."
  }
}

# ADR 0395: the server log gives each error's message, never the DETAIL, CONTEXT, statement
# or parameters that quote what was submitted; and no statement is logged for its duration.
run "record_values_stay_out_of_the_server_log" {
  command = plan

  assert {
    condition = alltrue([
      for name, value in {
        log_error_verbosity               = "terse"
        log_min_error_statement           = "panic"
        log_min_duration_statement        = "-1"
        log_parameter_max_length          = "0"
        log_parameter_max_length_on_error = "0"
        } : one([
          for flag in one(google_sql_database_instance.this.settings).database_flags :
          flag.value if flag.name == name
      ]) == value
    ])
    error_message = "Errors should be logged by their message alone, with no statement, parameters, DETAIL or CONTEXT, and no statement logged for its duration."
  }
  assert {
    condition = alltrue([
      for flag in one(google_sql_database_instance.this.settings).database_flags :
      !startswith(flag.name, "auto_explain") && !contains(["cloudsql.enable_auto_explain", "log_duration"], flag.name)
    ])
    error_message = "auto_explain and log_duration log statements' text; neither is set."
  }
}

# ADR 0395: Query Insights keeps normalized query text, its plans keep no constants, and Iki
# sends every value as a bind parameter, so what it keeps for 7 days carries $1, never a value.
run "query_insights_times_queries_by_their_text_alone" {
  command = plan

  assert {
    condition = (
      one(one(google_sql_database_instance.this.settings).insights_config).query_insights_enabled &&
      one(one(google_sql_database_instance.this.settings).insights_config).query_string_length == 1024 &&
      one(one(google_sql_database_instance.this.settings).insights_config).record_application_tags &&
      one(one(google_sql_database_instance.this.settings).insights_config).record_client_address
    )
    error_message = "Query Insights should time queries by their first 1024 bytes of normalized text, with application tags and client addresses (ADR 0395)."
  }
}

run "a_standby_publisher_keeps_record_values_out_of_the_server_log_too" {
  command = plan

  variables {
    standby = { project_id = "example-recovery", wal_keep_mib = 102400 }
  }

  assert {
    condition = alltrue([
      for name, value in {
        log_error_verbosity               = "terse"
        log_min_error_statement           = "panic"
        log_min_duration_statement        = "-1"
        log_parameter_max_length          = "0"
        log_parameter_max_length_on_error = "0"
        } : one([
          for flag in one(google_sql_database_instance.this.settings).database_flags :
          flag.value if flag.name == name
      ]) == value
    ])
    error_message = "A standby publisher's server log should keep record values out as well."
  }
}

run "no_password_enters_the_state" {
  assert {
    condition     = google_sql_database_instance.this.root_password == null && length(google_sql_user.iam) == 0
    error_message = "OpenTofu should set no password: put-secrets.sh sets postgres's, straight in Cloud SQL."
  }
}

run "it_recovers_to_any_minute_of_the_last_35_days" {
  assert {
    condition = (
      one(one(google_sql_database_instance.this.settings).backup_configuration).point_in_time_recovery_enabled
      && one(one(google_sql_database_instance.this.settings).backup_configuration).transaction_log_retention_days == 35
      && one(one(google_sql_database_instance.this.settings).backup_configuration).location == "europe-west4"
    )
    error_message = "Point-in-time recovery should reach back 35 days, with backups stored in the DR region."
  }
  assert {
    condition     = google_sql_database_instance.this.deletion_protection && one(google_sql_database_instance.this.settings).deletion_protection_enabled && one(google_sql_database_instance.this.settings).retain_backups_on_delete
    error_message = "It shouldn't be deletable by accident, and deleting it should keep its backups."
  }
}

run "deletable_only_when_told_to_tear_down" {
  variables {
    deletion_protection = false
  }
  assert {
    condition     = !google_sql_database_instance.this.deletion_protection && !one(google_sql_database_instance.this.settings).deletion_protection_enabled
    error_message = "With deletion_protection off, OpenTofu and Cloud SQL should both let the database go."
  }
  assert {
    condition     = one(google_sql_database_instance.this.settings).retain_backups_on_delete
    error_message = "Deleting it should still keep its backups."
  }
}

run "iam_sign_in_for_the_people_named" {
  variables {
    iam_principals = [{ email = "dbas@example.com" }]
  }
  assert {
    condition     = google_sql_user.iam["dbas@example.com"].type == "CLOUD_IAM_GROUP" && google_project_iam_member.iam["dbas@example.com"].member == "group:dbas@example.com"
    error_message = "A group should sign in with IAM, and be allowed to connect."
  }
}

run "refuses_enterprise_with_35_days" {
  command = plan
  variables {
    edition = "ENTERPRISE"
  }
  expect_failures = [var.backup_retention_days]
}

run "a_password_policy_cloud_sql_accepts" {
  assert {
    condition     = one(one(google_sql_database_instance.this.settings).password_validation_policy).min_length <= 30 && one(one(google_sql_database_instance.this.settings).password_validation_policy).complexity == "COMPLEXITY_DEFAULT"
    error_message = "Cloud SQL refuses a minimum length above 30; keep the complexity rule put-secrets.sh's passwords meet."
  }
}

run "a_backup_older_than_the_oldest_minute_it_recovers_to" {
  assert {
    condition     = one(one(one(google_sql_database_instance.this.settings).backup_configuration).backup_retention_settings).retained_backups > one(one(google_sql_database_instance.this.settings).backup_configuration).transaction_log_retention_days
    error_message = "Cloud SQL requires more daily backups kept than days of transaction logs."
  }
}

run "no_zone_for_every_name_when_cloud_sql_gives_none" {
  command = plan
  override_resource {
    target = google_sql_database_instance.this
    values = { dns_name = "", dns_names = [] }
  }
  expect_failures = [google_dns_managed_zone.this]
}

run "defaults_to_postgres_18" {
  command = plan

  assert {
    condition     = google_sql_database_instance.this.database_version == "POSTGRES_18"
    error_message = "A new database defaults to PostgreSQL 18."
  }
}

run "supports_postgres_17" {
  command = plan

  variables {
    engine_version = "17"
  }

  assert {
    condition     = google_sql_database_instance.this.database_version == "POSTGRES_17"
    error_message = "PostgreSQL 17 stays available."
  }
}

run "rejects_postgres_16" {
  command = plan

  variables {
    engine_version = "16"
  }

  expect_failures = [var.engine_version]
}

run "rejects_postgres_19" {
  command = plan

  variables {
    engine_version = "19"
  }

  expect_failures = [var.engine_version]
}

run "standby_publisher_uses_private_scram" {
  command = plan

  variables {
    standby = { project_id = "example-recovery", wal_keep_mib = 102400 }
  }

  assert {
    condition = (
      !one(one(google_sql_database_instance.this.settings).ip_configuration).ipv4_enabled &&
      one(one(one(google_sql_database_instance.this.settings).ip_configuration).psc_config).psc_enabled &&
      toset(one(one(one(google_sql_database_instance.this.settings).ip_configuration).psc_config).allowed_consumer_projects) == toset(["example-recovery"]) &&
      alltrue([
        for name, value in {
          password_encryption                             = "scram-sha-256"
          "cloudsql.allow_passwordless_local_connections" = "off"
          "cloudsql.pgaudit_mask_literals"                = "on"
          log_parameter_max_length                        = "0"
          log_parameter_max_length_on_error               = "0"
          } : one([
            for flag in one(google_sql_database_instance.this.settings).database_flags :
            flag.value if flag.name == name
        ]) == value
      ])
    )
    error_message = "The standby publisher must use recovery-only PSC and its SCRAM and log protection flags."
  }
}


run "postgres_18_uses_the_sized_standby_wal_reserve" {
  command = plan

  variables {
    engine_version    = "18"
    max_disk_size_gib = 600
    standby = {
      project_id   = "example-recovery"
      wal_keep_mib = 259232
    }
  }

  assert {
    condition = (
      google_sql_database_instance.this.database_version == "POSTGRES_18" &&
      one([
        for flag in one(google_sql_database_instance.this.settings).database_flags :
        flag.value if flag.name == "max_slot_wal_keep_size"
      ]) == "259232"
    )
    error_message = "Cloud SQL PG18 must receive the capacity plan's complete reserve in MiB."
  }

  assert {
    condition = (
      one(google_sql_database_instance.this.settings).disk_autoresize &&
      one(google_sql_database_instance.this.settings).disk_autoresize_limit == 600
    )
    error_message = "Cloud SQL storage must be able to grow into the planned WAL reserve."
  }
}
