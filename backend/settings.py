import os
import tempfile
import sys
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

from backend.media_paths import resolve_media_root

BASE_DIR = Path(__file__).resolve().parent.parent

# Apify is sent as individual 500-row JSON batches, not a single 200 MB HTTP upload.
# Allow a batch larger than Django's default 2.5 MB request-body ceiling.
DATA_UPLOAD_MAX_MEMORY_SIZE = 16 * 1024 * 1024

DEBUG = os.getenv('DEBUG', 'False').lower() == 'true'
APIFY_API_TOKEN = os.getenv('APIFY_API_TOKEN', '')
APIFY_ENABLED = False  # Owner retired external Apify monitoring on 01.12.2026.
APIFY_MAX_RUN_USD = os.getenv('APIFY_MAX_RUN_USD', '5')

# Preserve internal procurement while retiring public storefront work.
PUBLIC_CATALOG_ENABLED = os.getenv('PUBLIC_CATALOG_ENABLED', 'false').lower() == 'true'
# Temporarily suspend all public functions; keep staff procurement and data intact.
PUBLIC_SITE_ENABLED = os.getenv('PUBLIC_SITE_ENABLED', 'false').lower() == 'true'

_DEV_SECRET_KEY = 'django-insecure-dev-only-change-me'
_BUILD_COMMANDS = {'collectstatic', 'migrate', 'check', 'makemigrations'}
_is_build_command = (
    len(sys.argv) > 1 and sys.argv[1] in _BUILD_COMMANDS
)

SECRET_KEY = os.getenv('SECRET_KEY', '').strip()

if not SECRET_KEY:
    if DEBUG or _is_build_command:
        SECRET_KEY = _DEV_SECRET_KEY
    else:
        raise ImproperlyConfigured(
            'SECRET_KEY environment variable must be set when DEBUG is False.'
        )
elif SECRET_KEY == _DEV_SECRET_KEY and not DEBUG and not _is_build_command:
    raise ImproperlyConfigured(
        'SECRET_KEY must not use the development default in production.'
    )

ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv(
        'ALLOWED_HOSTS',
        'zpt.kz,www.zpt.kz,agparts.kz,www.agparts.kz,.onrender.com,127.0.0.1,localhost',
    ).split(',')
    if host.strip()
]

INSTALLED_APPS = [
    'corsheaders',

    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',

    'catalog',
    'repricer',
    'procurement',
    'inventory',

    'core',
    'service_requests',
    'orders',
    'payments.apps.PaymentsConfig',
    'marketing',
    'control_panel.apps.ControlPanelConfig',
]

DOMAIN_BOUNDARY_ENABLED = os.getenv('DOMAIN_BOUNDARY_ENABLED', 'false').lower() == 'true'
if DOMAIN_BOUNDARY_ENABLED:
    ALLOWED_HOSTS = list(dict.fromkeys([*ALLOWED_HOSTS, 'agparts.kz', 'www.agparts.kz']))

MIDDLEWARE = [
    'core.domain_boundary.DomainBoundaryMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.gzip.GZipMiddleware',
    'core.crawler_budget.CrawlerFilterBudgetMiddleware',
    'core.minimal_public_middleware.MinimalPublicCatalogueMiddleware',
    'core.seo_middleware.SeoRobotsHeaderMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'procurement.staff_access.OfficePermissionMiddleware',
    'core.office_timing.OfficeTimingMiddleware',
    'core.public_site_suspension.PublicSiteSuspensionMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'backend.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'procurement.permissions.navigation_access',
                'django.contrib.messages.context_processors.messages',
                'orders.context_processors.cart_count',
                'marketing.context_processors.marketing_send_mode',
                'core.seo.seo_context',
                'core.context_processors.kazakhstan_cities',
            ],
        },
    },
]

WSGI_APPLICATION = 'backend.wsgi.application'

DATABASES = {
    'default': dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
        conn_health_checks=True,
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {
            'min_length': 8,
        },
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

LANGUAGE_CODE = 'ru-ru'
TIME_ZONE = 'Asia/Almaty'
USE_I18N = True
USE_TZ = True
USE_THOUSAND_SEPARATOR = True
NUMBER_GROUPING = 3

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

STATICFILES_DIRS = [
    BASE_DIR / 'static',
]

STORAGES = {
    'default': {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage',
    },
}

WHITENOISE_MAX_AGE = 31536000 if not DEBUG else 0
WHITENOISE_SKIP_COMPRESS_EXTENSIONS = (
    'jpg', 'jpeg', 'png', 'gif', 'webp', 'svg', 'ico', 'woff', 'woff2',
)

CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOW_CREDENTIALS = True

CORS_ALLOWED_ORIGINS = [
    'https://zpt.kz',
    'https://www.zpt.kz',
    'https://agparts.kz',
    'https://www.agparts.kz',
    'https://zpt-kz-backend.onrender.com',
]

SESSION_COOKIE_SAMESITE = 'None'
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True

CSRF_COOKIE_SAMESITE = 'None'
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_HTTPONLY = True

CSRF_TRUSTED_ORIGINS = [
    'https://zpt.kz',
    'https://www.zpt.kz',
    'https://agparts.kz',
    'https://www.agparts.kz',
    'https://zpt-kz-backend.onrender.com',
]

SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Email (SMTP via environment variables)
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = 'smtp.gmail.com'
EMAIL_PORT = 465
EMAIL_USE_TLS = False
EMAIL_USE_SSL = True
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', 'rkhaibullin@gmail.com')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = EMAIL_HOST_USER
ORDER_ADMIN_EMAIL = os.getenv(
    'ORDER_ADMIN_EMAIL',
    EMAIL_HOST_USER,
)

SELLER_PIPELINE_EMAIL_ENABLED = os.getenv(
    'SELLER_PIPELINE_EMAIL_ENABLED',
    'False',
).lower() in ('true', '1', 'yes')
SELLER_PIPELINE_RUN_EMAIL_ENABLED = os.getenv(
    'SELLER_PIPELINE_RUN_EMAIL_ENABLED',
    'True',
).lower() in ('true', '1', 'yes')
SELLER_PIPELINE_NOTIFICATION_EMAIL = os.getenv(
    'SELLER_PIPELINE_NOTIFICATION_EMAIL',
    ORDER_ADMIN_EMAIL or EMAIL_HOST_USER,
)

SELLER_FIRST_CIRCLE_GROWTH_ENABLED = os.getenv(
    'SELLER_FIRST_CIRCLE_GROWTH_ENABLED',
    'False',
).lower() in ('true', '1', 'yes')

# Owner-approved manual processing of new requests (20 October 2026).
REQUEST_OWNER_EMAIL = os.getenv('REQUEST_OWNER_EMAIL', ORDER_ADMIN_EMAIL or EMAIL_HOST_USER)
REQUEST_OWNER_EMAIL_ENABLED = os.getenv('REQUEST_OWNER_EMAIL_ENABLED', 'True').lower() in ('true', '1', 'yes')
EMAIL_TIMEOUT = 10

# Owner-approved temporary mode while awaiting Meta approval. Explicitly disable
# only after approval; this does not enable or change existing broadcast controls.
MANUAL_REQUEST_PROCESSING = os.getenv('MANUAL_REQUEST_PROCESSING', 'True').lower() in ('true', '1', 'yes')

# WhatsApp / Meta API

WHATSAPP_TOKEN = (
    os.getenv("WHATSAPP_TOKEN")
    or os.getenv("WHATSAPP_ACCESS_TOKEN")
)

META_PHONE_NUMBER_ID = (
    os.getenv("META_PHONE_NUMBER_ID")
    or os.getenv("WHATSAPP_PHONE_NUMBER_ID")
)

WHATSAPP_TEMPLATE_NAME = os.getenv(
    "WHATSAPP_TEMPLATE_NAME",
    "zpt_request_notification_v2",
)

WHATSAPP_TEMPLATE_LANG = os.getenv(
    "WHATSAPP_TEMPLATE_LANG",
    "ru"
)

WHATSAPP_BUYER_TEMPLATE_NAME = os.getenv(
    "WHATSAPP_BUYER_TEMPLATE_NAME",
    "zpt_buyer_request_receipt",
)

WHATSAPP_SERVICE_TEMPLATE_NAME = os.getenv(
    "WHATSAPP_SERVICE_TEMPLATE_NAME",
    "zpt_request_notification",
)

WHATSAPP_WEBHOOK_VERIFY_TOKEN = os.getenv(
    'WHATSAPP_WEBHOOK_VERIFY_TOKEN',
    '',
).strip()
META_APP_SECRET = os.getenv('META_APP_SECRET', '').strip()

PUBLIC_BASE_URL = 'https://agparts.kz' if DOMAIN_BOUNDARY_ENABLED else os.getenv("PUBLIC_BASE_URL", "https://zpt.kz")
SEO_PRODUCT_SITEMAP_ENABLED = os.getenv('SEO_PRODUCT_SITEMAP_ENABLED', 'True').lower() in ('true', '1', 'yes')

BUYER_BROADCAST_MODE = (os.getenv("BUYER_BROADCAST_MODE", "OFF") or "OFF").strip().upper()
BUYER_BROADCAST_TEST_MAX_RECIPIENTS = int(
    os.getenv("BUYER_BROADCAST_TEST_MAX_RECIPIENTS", "5") or "5"
) if str(os.getenv("BUYER_BROADCAST_TEST_MAX_RECIPIENTS", "5") or "5").isdigit() else 5
if BUYER_BROADCAST_TEST_MAX_RECIPIENTS <= 0:
    BUYER_BROADCAST_TEST_MAX_RECIPIENTS = 5

MARKETING_WHATSAPP_SEND_MODE = (
    os.getenv("MARKETING_WHATSAPP_SEND_MODE", "OFF") or "OFF"
).strip().upper()

INSTAGRAM_ACCESS_TOKEN = os.getenv("INSTAGRAM_ACCESS_TOKEN") or os.getenv("FACEBOOK_ACCESS_TOKEN", "")
INSTAGRAM_ACCOUNT_ID = os.getenv("INSTAGRAM_ACCOUNT_ID") or os.getenv("INSTAGRAM_BUSINESS_ACCOUNT_ID", "")
INSTAGRAM_PUBLISH_MODE = (os.getenv("INSTAGRAM_PUBLISH_MODE", "OFF") or "OFF").strip().upper()
# Отдельный выключатель поста в ленте. Не влияет на сторис и по умолчанию выключен.
INSTAGRAM_FEED_PUBLISH_ENABLED = os.getenv(
    "INSTAGRAM_FEED_PUBLISH_ENABLED", "False"
).strip().lower() in {"true", "1", "yes"}
try:
    INSTAGRAM_DAILY_PUBLISH_LIMIT = int(os.getenv("INSTAGRAM_DAILY_PUBLISH_LIMIT", "50") or "50")
except (TypeError, ValueError):
    INSTAGRAM_DAILY_PUBLISH_LIMIT = 50

INSTAGRAM_BUSINESS_ACCOUNT_ID = os.getenv("INSTAGRAM_BUSINESS_ACCOUNT_ID", "")
FACEBOOK_ACCESS_TOKEN = os.getenv("FACEBOOK_ACCESS_TOKEN", "")
META_GRAPH_API_VERSION = os.getenv("META_GRAPH_API_VERSION", "v20.0")

# Seller lead search (Brave Search API)
SELLER_SEARCH_PROVIDER = (os.getenv('SELLER_SEARCH_PROVIDER', 'brave') or 'brave').strip().lower()
BRAVE_SEARCH_API_KEY = (os.getenv('BRAVE_SEARCH_API_KEY', '') or '').strip()
SELLER_SEARCH_ENABLED = os.getenv('SELLER_SEARCH_ENABLED', 'False').lower() == 'true'

# Seller Discovery sources (2GIS + Brave web). Separate from the Instagram pipeline.
# A provider runs only when the master flag and its own flag are both true.
# Defaults stay off. These flags do not affect collect_instagram_seller_leads.
def _discovery_flag(name: str) -> bool:
    return os.getenv(name, 'False').strip().lower() in {'true', '1', 'yes'}


def _discovery_int(name: str, default: int, cap: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        value = default
    if value < 1:
        value = default
    return min(value, cap)


SELLER_DISCOVERY_ENABLED = _discovery_flag('SELLER_DISCOVERY_ENABLED')
SELLER_DISCOVERY_2GIS_ENABLED = _discovery_flag('SELLER_DISCOVERY_2GIS_ENABLED')
SELLER_DISCOVERY_BRAVE_WEB_ENABLED = _discovery_flag('SELLER_DISCOVERY_BRAVE_WEB_ENABLED')
# Not a provider switch. Adds items.contact_groups to the 2GIS fields list only.
# A demo key often has no permission for that field. Default stays off.
SELLER_DISCOVERY_2GIS_CONTACTS_ENABLED = _discovery_flag('SELLER_DISCOVERY_2GIS_CONTACTS_ENABLED')
SELLER_DISCOVERY_2GIS_PAGE_SIZE = _discovery_int('SELLER_DISCOVERY_2GIS_PAGE_SIZE', 10, 10)
SELLER_DISCOVERY_2GIS_MAX_PAGES = _discovery_int('SELLER_DISCOVERY_2GIS_MAX_PAGES', 1, 5)
TWO_GIS_API_KEY = (os.getenv('TWO_GIS_API_KEY', '') or '').strip()
TWO_GIS_CATALOG_API_URL = (
    os.getenv('TWO_GIS_CATALOG_API_URL', 'https://catalog.api.2gis.com/3.0/items')
    or 'https://catalog.api.2gis.com/3.0/items'
).strip()

# Seller contact enrichment. Separate from discovery and from the Instagram pipeline.
# A source runs only when the master flag and its own flag are both true.
# Defaults stay off. These flags do not send messages and do not create sellers.
SELLER_CONTACT_ENRICHMENT_ENABLED = _discovery_flag('SELLER_CONTACT_ENRICHMENT_ENABLED')
SELLER_CONTACT_WEBSITE_ENABLED = _discovery_flag('SELLER_CONTACT_WEBSITE_ENABLED')
# Owner disabled Google Places on 2 November 2026. Environment flags cannot re-enable it.
SELLER_CONTACT_GOOGLE_PLACES_ENABLED = False
SELLER_CONTACT_BRAVE_ENABLED = _discovery_flag('SELLER_CONTACT_BRAVE_ENABLED')
SELLER_CONTACT_2GIS_ENABLED = _discovery_flag('SELLER_CONTACT_2GIS_ENABLED')
SELLER_CONTACT_YANDEX_ENABLED = _discovery_flag('SELLER_CONTACT_YANDEX_ENABLED')
# How many different website hosts one SellerLead may be crawled for. Hard cap is 5.
SELLER_CONTACT_MAX_WEBSITE_DOMAINS = _discovery_int('SELLER_CONTACT_MAX_WEBSITE_DOMAINS', 5, 5)
GOOGLE_PLACES_API_KEY = ''
YANDEX_ORG_SEARCH_API_KEY = (os.getenv('YANDEX_ORG_SEARCH_API_KEY', '') or '').strip()

# Seller product assistant (OpenAI Responses API + web_search)
OPENAI_API_KEY = (os.getenv('OPENAI_API_KEY', '') or '').strip()
PRODUCT_AI_MODEL = (
    os.getenv('PRODUCT_AI_MODEL', 'gpt-5.6-luna') or 'gpt-5.6-luna'
).strip() or 'gpt-5.6-luna'

# Platform help (text + voice). No web_search; controlled ZPT.KZ context only.
HELP_AI_MODEL = (
    os.getenv('HELP_AI_MODEL', 'gpt-5.6-luna') or 'gpt-5.6-luna'
).strip()
HELP_TRANSCRIBE_MODEL = (
    os.getenv('HELP_TRANSCRIBE_MODEL', 'gpt-4o-mini-transcribe')
    or 'gpt-4o-mini-transcribe'
).strip()
HELP_ASK_MAX_PER_HOUR = int(os.getenv('HELP_ASK_MAX_PER_HOUR', '30') or '30')
HELP_TRANSCRIBE_MAX_PER_HOUR = int(os.getenv('HELP_TRANSCRIBE_MAX_PER_HOUR', '12') or '12')
HELP_RATE_LIMIT_WINDOW = int(os.getenv('HELP_RATE_LIMIT_WINDOW', '3600') or '3600')
HELP_EMAIL_ENABLED = os.getenv(
    'HELP_EMAIL_ENABLED',
    'True',
).lower() in ('true', '1', 'yes')
HELP_NOTIFICATION_EMAIL = os.getenv(
    'HELP_NOTIFICATION_EMAIL',
    ORDER_ADMIN_EMAIL or EMAIL_HOST_USER,
)

# Robokassa Kazakhstan. Stage 1: test payments only. Live is never honoured.
def _env_flag(name, default=False):
    raw = os.getenv(name, 'true' if default else 'false')
    return str(raw or '').strip().lower() in ('true', '1', 'yes')


ROBOKASSA_ENABLED = _env_flag('ROBOKASSA_ENABLED', False)
ROBOKASSA_TEST_ENABLED = _env_flag('ROBOKASSA_TEST_ENABLED', False)
# Explicit stage-1 deny. A true environment value must not enable live.
ROBOKASSA_LIVE_ENABLED = False
ROBOKASSA_MERCHANT_LOGIN = (
    os.getenv('ROBOKASSA_MERCHANT_LOGIN', 'zptkz') or 'zptkz'
).strip() or 'zptkz'
ROBOKASSA_HASH_ALGO_TEST = (
    os.getenv('ROBOKASSA_HASH_ALGO_TEST', 'sha256') or 'sha256'
).strip().lower() or 'sha256'
ROBOKASSA_PASS1_TEST = os.getenv('ROBOKASSA_PASS1_TEST', '').strip()
ROBOKASSA_PASS2_TEST = os.getenv('ROBOKASSA_PASS2_TEST', '').strip()
ROBOKASSA_OWN_SELLER_PROFILE_ID = os.getenv(
    'ROBOKASSA_OWN_SELLER_PROFILE_ID',
    '',
).strip()

# Checkout / Kaspi (mock until bank credentials are issued)
ZPT_WAREHOUSE_ADDRESS = os.getenv(
    'ZPT_WAREHOUSE_ADDRESS',
    'г. Алматы, ул. Мурат, 94А',
)
KASPI_MERCHANT_ID = os.getenv('KASPI_MERCHANT_ID', '')
KASPI_API_TOKEN = os.getenv('KASPI_API_TOKEN', '')
# Own Kaspi shop identity for competitor display. Keep production values out of git.
KASPI_OWN_MERCHANT_IDS = os.getenv('KASPI_OWN_MERCHANT_IDS', '')
KASPI_OWN_MERCHANT_NAMES = os.getenv('KASPI_OWN_MERCHANT_NAMES', '')
try:
    KASPI_COMPETITOR_FRESH_MINUTES = int(
        os.getenv('KASPI_COMPETITOR_FRESH_MINUTES', '180') or '180'
    )
except ValueError:
    KASPI_COMPETITOR_FRESH_MINUTES = 180
if KASPI_COMPETITOR_FRESH_MINUTES <= 0:
    KASPI_COMPETITOR_FRESH_MINUTES = 180
try:
    KASPI_REPRICER_UNDERCUT_AMOUNT = int(
        os.getenv('KASPI_REPRICER_UNDERCUT_AMOUNT', '300') or '300'
    )
except ValueError:
    KASPI_REPRICER_UNDERCUT_AMOUNT = 300
if KASPI_REPRICER_UNDERCUT_AMOUNT < 0:
    KASPI_REPRICER_UNDERCUT_AMOUNT = 300
# Machine-to-machine token for the office Kaspi collector. Keep the real value out of git.
KASPI_COMPETITOR_COLLECTOR_TOKEN = os.getenv('KASPI_COMPETITOR_COLLECTOR_TOKEN', '')
ZPT_KASPI_COLLECTOR_BASE_URL = os.getenv('ZPT_KASPI_COLLECTOR_BASE_URL', '').strip()
PHAETON_PRICE_MARKUP_PERCENT = int(os.getenv('PHAETON_PRICE_MARKUP_PERCENT', '15'))
ZPT_DEFAULT_WHATSAPP = os.getenv('ZPT_DEFAULT_WHATSAPP', '+77713607040')
ZPT_WAREHOUSE_CITY = os.getenv('ZPT_WAREHOUSE_CITY', 'Алматы')


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


# Homepage short-form public limits. Shared via DB (not LocMem).
# HOME_PARTS_NUM_PROXIES=1 matches Render: take the right-hand X-Forwarded-For hop.
HOME_PARTS_MAX_PER_HOUR = _env_int('HOME_PARTS_MAX_PER_HOUR', 8)
HOME_PARTS_MAX_PER_PHONE_HOUR = _env_int('HOME_PARTS_MAX_PER_PHONE_HOUR', 5)
HOME_PARTS_RATE_LIMIT_WINDOW = _env_int('HOME_PARTS_RATE_LIMIT_WINDOW', 3600)
HOME_PARTS_NUM_PROXIES = _env_int('HOME_PARTS_NUM_PROXIES', 1)

# Explicit owner control: photo enrichment never runs from the background
# price-update worker unless manually opted in. Keep production False.
CATALOG_PHOTO_AUTORUN_ENABLED = False

MEDIA_URL = '/products/'
MEDIA_ROOT = resolve_media_root(os.getenv('MEDIA_ROOT'), BASE_DIR)

# Catalog import archives live ON the persistent MEDIA_ROOT volume,
# in a dedicated service folder that is not ProductImage upload storage.
_import_archive_raw = (os.getenv('IMPORT_ARCHIVE_ROOT') or '').strip()
IMPORT_ARCHIVE_ROOT = (
    Path(_import_archive_raw)
    if _import_archive_raw
    else Path(MEDIA_ROOT) / '_catalog_imports'
)
IMPORT_ARCHIVE_KEEP_SUCCESSFUL = int(os.getenv('IMPORT_ARCHIVE_KEEP_SUCCESSFUL', '20'))
CATALOG_IMPORT_SHRINK_RATIO = float(os.getenv('CATALOG_IMPORT_SHRINK_RATIO', '0.20'))
CATALOG_IMPORT_SHRINK_ABS = int(os.getenv('CATALOG_IMPORT_SHRINK_ABS', '10'))

if not DEBUG:
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = 'same-origin'
# Editorial SEO pages: disabled until first approved production rollout.
SEO_EDITORIAL_ENABLED = os.getenv('SEO_EDITORIAL_ENABLED', 'False').lower() in ('true', '1', 'yes')

# AI edits are opt-in; no automatic public publication.
EDITORIAL_AI_ENABLED = os.getenv('EDITORIAL_AI_ENABLED', 'False').lower() in ('true', '1', 'yes')
EDITORIAL_AI_MODEL = os.getenv('EDITORIAL_AI_MODEL', 'gpt-5.6-luna')

# Secured external cron trigger. By default disabled.
EDITORIAL_CRON_TOKEN = (os.getenv('EDITORIAL_CRON_TOKEN', '') or '').strip()
EDITORIAL_CRON_ENABLED = os.getenv('EDITORIAL_CRON_ENABLED', 'False').lower() in ('true','1','yes')

# AG Parts v1 catalog: read-only integration, always OFF until owner-approved
# token, official-brand product manifest, stock freshness and deployment.
# Never place real secrets or supplier decisions in Git.
AGPARTS_CATALOG_API_ENABLED = os.getenv('AGPARTS_CATALOG_API_ENABLED', 'False').strip().lower() in ('1', 'true', 'yes')
AGPARTS_CATALOG_API_TOKEN = (os.getenv('AGPARTS_CATALOG_API_TOKEN', '') or '').strip()
AGPARTS_CATALOG_MANIFEST_JSON = os.getenv('AGPARTS_CATALOG_MANIFEST_JSON', '')
# Set only after verifying our merchant ID and per-SKU packaging. No price write actions.
AGPARTS_KASPI_MERCHANT_ID = (os.getenv('AGPARTS_KASPI_MERCHANT_ID', '') or '').strip()
# Only reuse the alternate AG Parts merchant identifier if a SECOND independent
# existing configuration explicitly names it as an owned Kaspi merchant.
# A blank or conflicting identity keeps all publishing fail-closed.
_KASPI_OWN_IDS = {
    candidate.strip() for candidate in KASPI_OWN_MERCHANT_IDS.split(',')
    if candidate.strip()
}
KASPI_MERCHANT_ALIAS_CONFIRMED = bool(
    AGPARTS_KASPI_MERCHANT_ID
    and AGPARTS_KASPI_MERCHANT_ID in _KASPI_OWN_IDS
    and (not KASPI_MERCHANT_ID or KASPI_MERCHANT_ID == AGPARTS_KASPI_MERCHANT_ID)
)
if not KASPI_MERCHANT_ID and KASPI_MERCHANT_ALIAS_CONFIRMED:
    KASPI_MERCHANT_ID = AGPARTS_KASPI_MERCHANT_ID


# Two-way contact rollout is separate from Meta broadcast and disabled until approved.
TWO_WAY_REQUESTS_ENABLED = _env_flag('TWO_WAY_REQUESTS_ENABLED', False)

# Separate from the bot credential. No webhook is installed by migrations or startup.
TELEGRAM_CONNECTION_WEBHOOK_SECRET = os.getenv('TELEGRAM_CONNECTION_WEBHOOK_SECRET', '')

# Private opt-in Telegram delivery uses the existing dispatch worker.
# All three values must be explicitly configured; no historical backfill.
TELEGRAM_SUBSCRIBER_DELIVERY_ENABLED = _env_flag('TELEGRAM_SUBSCRIBER_DELIVERY_ENABLED', False)
TELEGRAM_SUBSCRIBER_DELIVERY_ACTOR_ID = os.getenv('TELEGRAM_SUBSCRIBER_DELIVERY_ACTOR_ID', '')
TELEGRAM_SUBSCRIBER_DELIVERY_SINCE = os.getenv('TELEGRAM_SUBSCRIBER_DELIVERY_SINCE', '')

# Public caches hold only facet counts. Uploaded comparison snapshots have a
# separate private, versioned file cache; live prices/users/carts never go there.
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    # Shared by request threads/processes on this instance. Only non-personal
    # filter dictionaries live here; never prices, stock, baskets or sessions.
    "procurement_options": {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": os.path.join(tempfile.gettempdir(), "zpt-procurement-options"),
        "OPTIONS": {"MAX_ENTRIES": 128},
    },
    "supplier_comparison": {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": os.path.join(tempfile.gettempdir(), "zpt-private-price-comparison"),
        "OPTIONS": {"MAX_ENTRIES": 8},
    },
    "storefront_common": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "storefront-common",
        "OPTIONS": {"MAX_ENTRIES": 16},
    },
    "seo_sitemaps": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "seo-sitemaps",
        "OPTIONS": {"MAX_ENTRIES": 16},
    },
    "storefront_facets": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "storefront-facets",
        "OPTIONS": {"MAX_ENTRIES": 32},
    },
}

# The existing full price feed is merged, never replaced by just purchased items.
KASPI_BASELINE_PRICE_FEED_URL = os.getenv('KASPI_BASELINE_PRICE_FEED_URL', '').strip()
KASPI_POINT_OF_SERVICE = os.getenv('KASPI_POINT_OF_SERVICE', '').strip()
KASPI_LOCAL_WAREHOUSE = os.getenv('KASPI_LOCAL_WAREHOUSE', 'PP2').strip()
KASPI_PRICE_FEED_CONNECTED = _env_flag('KASPI_PRICE_FEED_CONNECTED', False)

# Employee verification and recovery use the canonical office origin, never Host.
OFFICE_PUBLIC_ORIGIN = os.getenv('OFFICE_PUBLIC_ORIGIN', 'https://zpt.kz').rstrip('/')
PASSWORD_RESET_TIMEOUT = 1800
