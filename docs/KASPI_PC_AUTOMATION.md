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
  registration and starts its first pass. Owner-approved schedule (28 December 2026): Monday, Wednesday and Friday, 02:00 Almaty (UTC+5). No Windows/site password is retained.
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


## Schedule and morning email (28 December 2026)

The owner approved collection on Monday, Wednesday and Friday at 02:00 Almaty.
Existing daily Windows tasks require a one-time local run of SET_SCHEDULE_MWF.cmd
and configure_schedule.py. The updater backs up the existing task XML, preserves
actions, Windows identity and recovery settings, replaces triggers with one
weekly M/W/F trigger, enables the task, verifies the exported task and writes
LOCALAPPDATA/KaspiMonitor107/schedule_status.json. It does not start a collection,
read the connection key, replace collector code or alter evidence. Deployment
does not mean this Windows change has been applied. Live logs on 28 December
still showed daily 02:00 starts, including Sunday 27 December.

The existing ChatGPT task Automation_3231c292b4188191ab290fbfae1e42a6 is enabled
for M/W/F 05:45 Asia/Almaty, preparing and emailing results by 06:00. Recipients:
rkhaibullin@gmail.com and rasidhajbullin42@gmail.com (Rashid Khaibullin, verified
Google contact). Both receive the same XLSX attachment and price-change table.
The table includes SKU/article, product, our current Kaspi price, competitor
price/name, proposed price and difference in KZT/percent. Confirm fresh accepted
results and the current ACTIVE; preserve manual choices, other prices, stocks
and source structure. Do not restore stale ACTIVE prices over unchanged current
Kaspi prices. Only lower prices for cheaper matching competitors, normally
floor(competitor * 0.97); preserve subsequently approved percentages. Do not
reuse a failed or old pass as fresh. Send a factual failure report if fresh data
or a validated export is missing; deduplicate by local date and both recipients.
The owner uploads the file into Kaspi manually. No automatic Kaspi API update
or upload is authorized. A scheduled email task is not proof of future delivery.

## Preserve current prices in the native export (28 December 2026)

The saved ACTIVE workbook supplies the original structure, stock columns,
preorder values and other sheets. For price exports, populate the price column
from the full plan's displayed current prices (`proposal_current`), including
unselected and filtered-out rows. Then apply proposed prices only to the exact
selected SKU. An old source price must not overwrite a newer observed own price;
an unselected proposal must never be applied. Selected reductions are checked
against that same current price. Conflicting or missing current prices block the
download instead of silently falling back to stale workbook cells.

This only prepares the file. It does not update catalogue/listing prices, stock,
monitoring, manager decisions or the saved source workbook. Downloading the
original ACTIVE still returns the original bytes unchanged. Regression tests in
`repricer/tests/test_export_current_prices.py` cover older source prices in both
directions, selected-price validation, unselected proposals, all stock columns,
other cells/sheets, leading-zero SKU, ambiguous prices and unchanged database data.
