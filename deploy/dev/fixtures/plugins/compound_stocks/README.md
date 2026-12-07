# Compound stocks (release exercise fixture)

**A test fixture. Never install it in a deployment.** It lives under `deploy/dev/fixtures`,
which only a test build (`iki deploy build --test-only`) accepts.

The release exercise (`deploy/dev/release-exercise.sh`, roadmap row 62ah) upgrades this
plugin from 1.0.0 (here) to 1.1.0 (`deploy/dev/fixtures/upgrades/compound_stocks`), finds
the defect 1.1.0's data migration leaves behind, and recovers 1.0.0 with its records, audit
history and files from the recovery point the upgrade started from
([ADR 0344](../../../../../docs/adr/0344-deployment-migrations-start-from-a-verified-recovery-point.md)).
