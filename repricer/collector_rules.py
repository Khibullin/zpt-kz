"""Read-only operating instructions for the installed PC collector."""
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .permissions import repricer_access


@repricer_access
@never_cache
@require_GET
def collector_rules(request):
    response = render(request, 'repricer/collector_rules.html')
    response['X-Robots-Tag'] = 'noindex, nofollow'
    return response
