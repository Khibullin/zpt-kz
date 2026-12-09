"""Sourced brand-level facts for comparison only; no product-quality inference.

Checked 2026-12-09. Unknown brands/editions stay unknown. These facts do not
confirm identity, fitment, factory of an individual SKU, or purchase eligibility.
"""
from datetime import date

from django.utils import timezone


PROFILES = {
    'FORGA': {
        'country': ('Казахстан / Китай', 'https://forga.kz/about/'),
        'manufacturer': ('Solid Prof Group · 12 заводов Китая', 'https://forga.kz/production/'),
        # Registration is documented; the first sale date is not established.
        'since': date(2022, 10, 22),
        'since_note': ' · регистрация марки',
        'since_source': 'https://openpatent.kz/trademark/80836-forga',
        'warranty': ('1 год · заводской брак, документы СТО', 'https://forga.kz/warranty/'),
    },
    'SRR': {
        'country': ('Япония (заявлено брендом) / Китай', 'https://www.srrautopartsonline.com/ru/h-col-475.html'),
        'manufacturer': ('Situo · Xinjiang Situo, Китай', 'https://solidgroup.kz/srr'),
        'since': 1997,
        'since_source': 'https://www.srrautopartsonline.com/ru/h-col-475.html',
        # No confirmed local warranty term: never borrow FORGA's warranty.
    },
}

ALIASES = {'SRR OE': 'SRR'}
FIELDS = (
    ('country', 'Страна бренда / производства'),
    ('manufacturer', 'Производитель / владелец'),
    ('market', 'На рынке'),
    ('warranty', 'Гарантия'),
)


def _years_text(years):
    if years % 10 == 1 and years % 100 != 11:
        return f'{years} год'
    if years % 10 in (2, 3, 4) and years % 100 not in (12, 13, 14):
        return f'{years} года'
    return f'{years} лет'


def brand_profile(brand, *, today=None):
    key = ' '.join(str(brand or '').upper().split())
    profile = PROFILES.get(ALIASES.get(key, key), {})
    result = {field: profile.get(field, ('Нет данных', '')) for field, _ in FIELDS}
    since = profile.get('since')
    if since:
        today = today or timezone.localdate()
        if isinstance(since, date):
            years = today.year - since.year - ((today.month, today.day) < (since.month, since.day))
            text = f'С {since.year} · {_years_text(years)}{profile.get("since_note", "")}'
        else:
            text = f'С {since} · ≈{_years_text(today.year - since)}'
        result['market'] = (text, profile['since_source'])
    return result


def brand_comparison_rows(supplier_brand, kaspi_brand, *, today=None):
    supplier = brand_profile(supplier_brand, today=today)
    kaspi = brand_profile(kaspi_brand, today=today)
    return [dict(label=label, supplier=supplier[field][0], supplier_source=supplier[field][1],
                 kaspi=kaspi[field][0], kaspi_source=kaspi[field][1]) for field, label in FIELDS]
