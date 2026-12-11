"""Retired assembled goods; supplier packs remain ordinary products."""
import re
import unicodedata

from django.http import HttpResponseGone

_MARKING = re.compile(r'(?<![A-ZА-Я0-9])[TТ][OО]\s*[-‐‑–—]\s*\d{3,}\s*/\s*\d+(?!\d)', re.I)


def retired_kit(*values):
    return any(_MARKING.search(unicodedata.normalize('NFKC', str(value or ''))) for value in values)


def retired_kit_page(request, *args, **kwargs):
    response = HttpResponseGone(
        'Сборные комплекты ТО удалены. Расходники доступны отдельными товарами.',
        content_type='text/plain; charset=utf-8',
    )
    response['Cache-Control'] = 'no-store'
    return response
