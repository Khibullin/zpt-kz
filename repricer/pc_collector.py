"""Scoped PC collector: ACTIVE manifest and observation imports only."""
from functools import wraps
from hashlib import sha256
import hmac
import json
import secrets
from datetime import timedelta

from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from procurement.models import Activity
from .models import KaspiWorkReport
from .permissions import repricer_access, can_manage_repricing
from .monitoring import save_monitoring

ISSUE = 'repricer_pc_key'
REVOKE = 'repricer_pc_key_revoke'
RUN = 'repricer_pc_run'


def response(data, status=200):
    result = JsonResponse(data, status=status)
    result['Cache-Control'] = 'private, no-store'
    result['X-Robots-Tag'] = 'noindex, nofollow'
    return result


def machine(view):
    @csrf_exempt
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        token = request.headers.get('Authorization', '')
        try:
            prefix, ident, secret = token.removeprefix('Bearer ').split('.')
            if prefix != 'km107' or len(secret) != 64 or not ident.isascii() or not ident.isdigit():
                raise ValueError
            key = Activity.objects.select_related('user').get(pk=int(ident), action=ISSUE)
            valid = hmac.compare_digest(key.details.get('digest', ''), sha256(secret.encode()).hexdigest())
            revoked = Activity.objects.filter(action=REVOKE, details__key_id=key.pk).exists()
            if (not valid or revoked or not key.user or not key.user.is_active
                    or not can_manage_repricing(key.user)
                    or timezone.now() - key.created_at > timedelta(days=365)):
                raise ValueError
        except (ValueError, Activity.DoesNotExist):
            return response({'error': 'invalid_or_revoked_collector_key'}, 401)
        request.user = key.user
        request.collector_key = key
        return view(request, *args, **kwargs)
    return wrapped


@repricer_access
@never_cache
@require_http_methods(['GET', 'POST'])
def settings_page(request):
    token = None
    if request.method == 'POST':
        if request.POST.get('action') == 'create':
            secret = secrets.token_hex(32)
            key = Activity.objects.create(user=request.user, action=ISSUE,
                details={'digest': sha256(secret.encode()).hexdigest(), 'scope': 'monitoring_107_almaty'})
            token = f'km107.{key.pk}.{secret}'
        elif request.POST.get('action') == 'revoke':
            try:
                key = Activity.objects.get(pk=int(request.POST.get('key_id', '')), action=ISSUE, user=request.user)
            except (ValueError, Activity.DoesNotExist):
                return response({'error': 'unknown_key'}, 400)
            Activity.objects.create(user=request.user, action=REVOKE, details={'key_id': key.pk})
            messages.success(request, 'Подключение компьютера отключено.')
            return redirect('repricer:pc_settings')
        else:
            return response({'error': 'unknown_action'}, 400)
    keys = list(Activity.objects.filter(action=ISSUE, user=request.user).order_by('-pk')[:20])
    revoked = set(Activity.objects.filter(action=REVOKE, details__key_id__in=[k.pk for k in keys])
                  .values_list('details__key_id', flat=True))
    for key in keys:
        key.revoked = key.pk in revoked or timezone.now() - key.created_at > timedelta(days=365)
    runs = Activity.objects.filter(action=RUN, user=request.user).order_by('-pk')[:10]
    evidence = None
    try:
        batch, source = current_manifest()
        from .models import KaspiCardEvidence
        received = set(KaspiCardEvidence.objects.filter(batch=batch,
            checked_at__gte=timezone.now()-timedelta(hours=6)).values_list('card_id',flat=True))
        expected = {c['card_id'] for p in source['products'] for c in p['cards']}
        evidence = {'cards':len(received & expected),'expected':len(expected),
            'products':sum(all(c['card_id'] in received for c in p['cards']) for p in source['products'])}
    except ValueError:
        pass
    return render(request, 'repricer/pc_settings.html', {'token': token, 'keys': keys, 'runs': runs,
                                                        'card_evidence':evidence})


def current_manifest():
    from .views import _latest_active_batch
    batch = _latest_active_batch()
    if not batch:
        raise ValueError('Сначала загрузите ACTIVE.')
    rows = list(batch.repricer_active_rows.order_by('row_number', 'pk'))
    report = KaspiWorkReport.objects.filter(batch=batch).first()
    if len(rows) != 107 or len({r.master_sku for r in rows}) != 107 or not report:
        raise ValueError('Нужен ACTIVE из 107 уникальных товаров с сохранёнными карточками мониторинга.')
    products = []
    for row in rows:
        snap = report.rows.get(str(row.pk), {}).get('monitoring')
        if not snap or snap['sku'] != row.master_sku or not snap['cards']:
            raise ValueError('Для части товаров отсутствует справочник карточек. Нужна проверка соответствий.')
        products.append({'sku': row.master_sku, 'title': row.product_name,
                         'cards': [{'card_id': c['card_id'], 'url': c['url']} for c in snap['cards']]})
    return batch, {'batch_id': batch.pk, 'source_sha256': batch.file_sha256,
        'city_id': '750000000', 'own_merchant_id': '30363568', 'products': products}


@machine
@require_GET
def manifest(request):
    try:
        _, data = current_manifest()
        return response(data)
    except ValueError as exc:
        return response({'error': str(exc)}, 409)


@machine
@require_POST
def ingest(request):
    if request.content_type != 'application/json':
        return response({'error': 'JSON only'}, 415)
    if len(request.body) > 5 * 1024 * 1024:
        return response({'error': 'payload too large'}, 413)
    try:
        payload = json.loads(request.body)
        if not isinstance(payload, dict):
            raise ValueError('Нужен объект JSON.')
        batch, source_manifest = current_manifest()
        if payload.get('batch_id') != batch.pk or payload.get('source_sha256') != batch.file_sha256:
            return response({'error': 'ACTIVE changed; refresh manifest'}, 409)
        if payload.get('status') == 'card_evidence':
            from .card_evidence import save_card_evidence
            saved,created = save_card_evidence(batch, source_manifest, payload)
            return response({'saved_cards':saved,'created':created,
                             'prices_changed':False,'stocks_changed':False})
        if payload.get('status') in ('running', 'failed'):
            # A failed pass records coverage; it never replaces the last complete snapshot.
            Activity.objects.create(user=request.user, action=RUN, details={
                'key_id': request.collector_key.pk, 'batch_id': batch.pk,
                'status': payload['status'], 'complete_cards': max(0, min(5000, int(payload.get('complete_cards', 0)))),
                'note': str(payload.get('note', ''))[:500]})
            return response({'saved': True, 'prices_changed': False, 'stocks_changed': False})
        snapshot = payload.get('monitoring_snapshot', {})
        dates = [parse_datetime(o.get('checked_at', '')) for o in snapshot.get('offers', [])]
        if not dates or any(not d or timezone.is_naive(d) or d < timezone.now()-timedelta(hours=6) for d in dates):
            raise ValueError('Автоматический импорт принимает наблюдения не старше 6 часов.')
        with transaction.atomic():
            batch.__class__.objects.select_for_update().get(pk=batch.pk)
            report = KaspiWorkReport.objects.filter(batch=batch).first()
            previous = [parse_datetime(r['monitoring']['captured_to']) for r in report.rows.values() if r.get('monitoring')]
            if previous and max(dates) < max(previous):
                return response({'error': 'older_than_saved_snapshot'}, 409)
            saved, changed = save_monitoring(request, batch, payload)
            if changed:
                Activity.objects.create(user=request.user, action=RUN, details={
                    'key_id': request.collector_key.pk, 'batch_id': batch.pk, 'status': 'complete',
                    'products': saved, 'cards': len(snapshot['cards']), 'offers': len(snapshot['offers'])})
        return response({'saved': saved, 'changed': changed, 'prices_changed': False, 'stocks_changed': False})
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        return response({'error': str(exc)}, 400)
