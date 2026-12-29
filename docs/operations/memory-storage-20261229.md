# Approved memory and database storage work, 29 December 2026

Supplier imports now read only the current 200-row step. Legacy JSON arrays are
sliced inside PostgreSQL; compressed archives read only intersecting 500-row
chunks. The long-lived consumer does not retain or repeatedly decode a full
price file. Final complete-catalogue reconciliation streams source identities.
Source files, catalogue rows, manual prices and the history are preserved.

`tools/migrate_postgres_storage.py` is an operator-only migration helper, not a
startup task. It refuses a nonempty target, takes both expected resource names
as explicit arguments, and reads the target URL without echo. It freezes source
writes, streams pg_dump into pg_restore, and compares all table fingerprints,
sequences, indexes and constraints. Failure restores source writes; success
keeps the source read-only for the operator's verified connection switch.
Neither database is deleted. Ensure a managed export exists before running,
then suspend the old database only after the application's live checks pass.

The media disk is independent and is not moved by database migration. K77 and
AG Parts are outside this operation and must remain suspended.
