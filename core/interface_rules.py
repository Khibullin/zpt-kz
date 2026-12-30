"""Read-only office guides generated from the owner's canonical rule registry."""
import json
from pathlib import Path
from urllib.parse import urlsplit

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

GUIDE_PATH = Path(__file__).with_name('interface_rules.json')
REGISTRY_URL = 'https://asiagreat.kz/cabinet/rules/'
SECTIONS = {'reconciliation': 'reconciliation', 'repricer': 'repricing', 'buying': 'profitable', 'salary': 'salary'}


def load_guides():
    return json.loads(GUIDE_PATH.read_text(encoding='utf-8'))


def may_read(user, key):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    if key == 'salary':
        return False
    from procurement.staff_access import profile, allowed
    if profile(user) is not None:
        return allowed(user, SECTIONS[key], 'view')
    if key == 'reconciliation':
        from inventory.permissions import can_access_accounting
        return can_access_accounting(user)
    if key == 'repricer':
        from repricer.permissions import can_manage_repricing
        return can_manage_repricing(user)
    from procurement.permissions import workspace_role
    return workspace_role(user) is not None


@login_required(login_url='office_login')
@require_safe
@never_cache
def guide_page(request, key):
    if key not in SECTIONS:
        raise Http404
    if not may_read(request.user, key):
        return render(request, 'procurement/access_denied.html', status=403)
    payload = load_guides()
    guide = payload['guides'][key]
    from_registry = request.GET.get('from') == 'registry' or urlsplit(request.META.get('HTTP_REFERER', '')).hostname == 'asiagreat.kz'
    context = dict(guide=guide, payload=payload,
                   back_url=REGISTRY_URL if from_registry else guide['back_url'],
                   base_template='inventory/base.html' if key in {'reconciliation', 'salary'} else 'procurement/base.html')
    response = render(request, 'office/interface_rule.html', context)
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Referrer-Policy'] = 'same-origin'
    return response


def reconciliation_rules(request):
    return guide_page(request, 'reconciliation')


def repricer_rules(request):
    return guide_page(request, 'repricer')


def buying_rules(request):
    return guide_page(request, 'buying')


def salary_rules(request):
    return guide_page(request, 'salary')
