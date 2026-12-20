# PC collection for the existing 107-SKU ACTIVE

The Windows agent fetches the current ACTIVE/card manifest from the private site.
It uses the previously working HTTP collector and publishes complete observations
to a separate bearer-only endpoint. It cannot access staff price or stock endpoints.

- Credentials are independently generated in the private collector settings page.
  Only the SHA-256 digest is retained on the server; the actual key is shown once.
  Keys are user-bound, checked against current permissions, revocable and expire
  after 365 days. The PC stores the key with Windows current-user DPAPI.
- Imports call the existing validated read-only snapshot merge. A batch ID and
  original ACTIVE fingerprint are required. All 107 SKU and complete paginated
  card counts are required; observations older than six hours or older than the
  saved snapshot are rejected. Failed passes record status, preserving old dates.
- Raw Kaspi responses, checkpoints, submitted payloads and site receipts remain
  under the PC installation output directory. Failed uploads are retained and
  retried idempotently. Site-only transient errors are retried; Kaspi refusals
  stop collection without bypass attempts.
- The installer copies code to LOCALAPPDATA/KaspiMonitor107, creates its venv,
  registers a least-privilege InteractiveToken Windows task, verifies the task
  registration and starts its first pass. Owner-approved schedule: daily 02:00 UTC+5. No Windows/site password is retained.
- The user must execute SETUP_AUTO.cmd on the PC and authorize its dedicated key.
  Preparing/deploying these files does not prove Windows task registration or a
  live PC collection. A signed-in Windows session (which may be locked), power
  and internet are needed. WakeToRun is requested; hardware/power policy applies.
- This collects sellers on known mapped cards; new market cards are not discovered
  automatically and cross-card identity/package matches remain unconfirmed.
- No schema migration, global collector credential or service config is needed.

Checks: Django endpoint/auth/CSRF/revocation/expiry/full-coverage/readonly tests and
client HTTP/collection/export/payload/schedule XML tests. Windows DPAPI and task
registration require the first install on the actual PC for acceptance.

Microsoft references:
https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/register-scheduledtask
https://learn.microsoft.com/en-us/windows/win32/taskschd/weekly-trigger-example--xml-

## Unified run (20 December 2026)

`agent.py` holds one Windows lock across the price pass and card evidence pass.
The second stage uses the exact manifest of the successfully published price pass;
it calls `card_details.collect()` directly to avoid reacquiring its own lock.
If prices fail, characteristics do not start. If characteristics fail, the published
prices stay intact and last_run.json records characteristics_failed.
Both RUN_NOW.cmd and the existing scheduled task use this pipeline.
RUN_NOW.cmd updates an existing installation from the unpacked package under the
same lock, without replacing its key or changing/enabling its scheduled task.
The owner must run the new package once on the PC to install these changes.
