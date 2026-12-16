# ZPT.KZ private access audit — 16 December 2026

The owner confirmed ZPT.KZ is a private office and authorized checking access,
excluding office pages from search, and publishing necessary corrections.

## Observed production behavior

- `/` redirects to `/office/login/`.
- Anonymous requests to `/office/`, accounting, procurement, repricing, admin,
  control and marketing redirect to their login screens.
- Anonymous `/api/` and `/api/products/` return 404.
- Office responses carry `X-Robots-Tag: noindex, nofollow, noarchive, nosnippet`
  and private/no-store cache policy. The root redirect has noindex as well.
- `/robots.txt` disallows crawling; `/sitemap.xml` is empty.
- Old catalogue routes redirect to AGParts.kz, the existing public storefront.
- A real product image under `/products/products/optimized/` was still returned
  with HTTP 200 to an anonymous request on ZPT.KZ. Private cache headers alone
  did not restrict that request.

## Correction

`backend/media_views.py` now requires an authenticated office identity for all
media on office hosts, including images also used by the public catalogue.
Rejected requests return 404 with the existing private/noindex response policy.
Authorized image responses retain their private cache. Public AGParts images
and the separate signed Kaspi integration endpoints retain their existing rules.
No migrations, stock, prices, accounts, files or integration credentials change.

## Validation

- Reproduced the anonymous GET/HEAD bypass on all three office hostnames and
  access by a signed-in non-office account before the correction.
- 17 tests in `core.test_office_privacy` and `core.test_domain_boundary` pass
  with `backend.settings_ui_ci`, including the three new media regressions.
- `manage.py check` passes.
- Broader legacy office-home/suspension tests have seven existing failures
  (expected 200 vs current redirect, old accounting destination, and retired
  routes returning 410 rather than 503). All seven were reproduced with the
  unchanged production media view. They are unrelated to this correction.
- Default SQLite migration setup fails on existing PostgreSQL-specific SQL;
  isolated tests use the repository's existing no-migration CI settings.

This audit does not claim to have removed existing Google search results or
changed Search Console. Existing search listings require subsequent recrawling;
robots.txt by itself is not evidence that an indexed URL has been removed.
