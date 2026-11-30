"""Pilot: save Kaspi screenshots pasted directly from clipboard for one EEP comparison.

Snapshots are source evidence, not verified product attributes or pricing.
"""
import base64
import io
import json
import hashlib
from PIL import Image, UnidentifiedImageError

from django.http import JsonResponse
from django.utils import timezone
from django.shortcuts import get_object_or_404, redirect
from django.contrib import messages
from django.urls import reverse
from urllib.parse import urlencode
from django.views.decorators.http import require_POST
from django.db import transaction
from django.db.models import Q
from .models import Offer, PermanentBuyingItem, BuyingComparisonMaterial, KaspiPriceAudit, KaspiReviewTask, Activity
from .srr_review_snapshots import srr_review_snapshot
from .comparison_first_ten import FIRST_TEN_OFFER_IDS
from .comparison_next_fifty import NEXT_FIFTY_OFFER_IDS
from .comparison_next_hundred import NEXT_HUNDRED_OFFER_IDS
from .comparison_fourth_hundred import FOURTH_HUNDRED_OFFER_IDS
from .comparison_fifth_hundred import FIFTH_HUNDRED_OFFER_IDS
from .comparison_sixth_hundred import SIXTH_HUNDRED_OFFER_IDS
from .comparison_seventh_hundred import SEVENTH_HUNDRED_OFFER_IDS
from .comparison_eighth_two_hundred import EIGHTH_TWO_HUNDRED_OFFER_IDS
from .comparison_final_remaining import FINAL_REMAINING_OFFER_IDS

COMPARISON_BATCH_OFFER_IDS = (FIRST_TEN_OFFER_IDS + NEXT_FIFTY_OFFER_IDS +
                              NEXT_HUNDRED_OFFER_IDS + FOURTH_HUNDRED_OFFER_IDS +
                              FIFTH_HUNDRED_OFFER_IDS + SIXTH_HUNDRED_OFFER_IDS + SEVENTH_HUNDRED_OFFER_IDS +
                              EIGHTH_TWO_HUNDRED_OFFER_IDS + FINAL_REMAINING_OFFER_IDS)
def eligible_comparison_offer_ids():
    """Server-side queryset: only offers having a linked Kaspi card or prior review."""
    return Offer.objects.filter(
        Q(pk__in=COMPARISON_BATCH_OFFER_IDS) |
        Q(pk__in=PermanentBuyingItem.objects.values('offer_id')) |
        Q(pk__in=KaspiPriceAudit.objects.values('offer_id')) |
        Q(pk__in=BuyingComparisonMaterial.objects.values('offer_id')) |
        Q(pk__in=KaspiReviewTask.objects.filter(
            reason__startswith="Apify 21.11.2026:",
            status__in=("pending", "blocked"),
        ).values('offer_id'))
    ).values_list('pk', flat=True)


from .comparison_photo_crop import crop_photo, photo_box_from_request
from .views import access
from .comparison_screenshot_ai import (recognize_screenshots, article_agrees, manual_article_agrees,
                                       price_from_image, parsed_screenshot_price, separate_article_oem,
                                       screenshot_article_fields, manual_confirmation_applies, FIELDS, TEXT_LIMITS)

MAX_IMAGE_BYTES = 500_000
MAX_SHOTS = 3

def append_screenshot_evidence(existing, encoded):
    """Add new evidence; revoke stale verification only when the set changes.

    Returning the untouched snapshot for an identical repeated paste avoids
    misleading audit timestamps and duplicate writes.
    """
    shots = [s for s in existing.get('manual_screenshots', [])
             if isinstance(s, str) and s.startswith('data:image/jpeg;base64,')]
    if encoded in shots:
        return existing, False
    if len(shots) >= MAX_SHOTS:
        raise ValueError('Для пробной карточки доступно до 3 скриншотов.')
    updated = {**existing, 'manual_screenshots': shots + [encoded]}
    updated.pop('manual_confirmed_at', None)
    updated.pop('manual_confirmed_by', None)
    if updated.get('photo_origin') == 'cropped_from_manual_screenshot':
        updated.pop('images', None)
        updated.pop('photo_origin', None)
    return updated, True



def _is_selected_card(offer, source_file, product_id):
    """Only attach screenshot evidence to the selected authoritative card.

    Older comparison materials are supported without editing historical prices.
    """
    if not product_id:
        return False
    srr = srr_review_snapshot(offer, source_file)
    if srr:
        return srr['product_id'] == product_id
    if source_file:
        return (
            KaspiPriceAudit.objects.filter(
                offer=offer, source_filename=source_file,
                product_id=product_id).exists()
            or BuyingComparisonMaterial.objects.filter(
                offer=offer, source_filename=source_file,
                kaspi_product_id=product_id).exists()
        )
    return PermanentBuyingItem.objects.filter(
        offer=offer, product_id=product_id).exists()


@access('sales', 'admin')
@require_POST
def paste_kaspi_screenshot(request, pk):
    offer = get_object_or_404(Offer, pk=pk,
                              pk__in=eligible_comparison_offer_ids())
    record = PermanentBuyingItem.objects.filter(offer=offer).first()
    photo = request.FILES.get('screenshot')
    if photo is None or photo.size > 3_000_000:
        return JsonResponse({'error': 'Вставьте скриншот размером до 3 МБ.'}, status=400)
    try:
        image = Image.open(photo)
        image.verify()
        photo.seek(0)
        image = Image.open(photo)
        if image.width > 3500 or image.height > 3500 or image.width < 20 or image.height < 20:
            raise ValueError('Недопустимый размер изображения.')
        if image.width * image.height > 8_000_000:
            raise ValueError('Слишком большое изображение.')
        image = image.convert('RGB')
        image.thumbnail((1600, 1600))
        buffer = io.BytesIO()
        image.save(buffer, format='JPEG', quality=78, optimize=True)
        data = buffer.getvalue()
        if len(data) > MAX_IMAGE_BYTES:
            return JsonResponse({'error': 'Слишком большой скриншот. Выделите меньшую область.'}, status=400)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        return JsonResponse({'error': 'Не удалось прочитать изображение: ' + str(exc)[:110]}, status=400)

    source_file = str(request.POST.get('source_file') or '').strip()[:255]
    product_id = str(request.POST.get('product_id') or '').strip()[:80]
    # Unpublished items may attach evidence only to the exact second-export
    # audit or a still-unverified SRR card explicitly named in the first export.
    srr = srr_review_snapshot(offer, source_file)
    if not record and not _is_selected_card(offer, source_file, product_id):
        return JsonResponse({'error': 'Этот товар пока не допущен к сравнению.'}, status=403)
    if not _is_selected_card(offer, source_file, product_id):
        return JsonResponse({
            'error': 'Карточка Kaspi не соответствует выбранному товару и выгрузке. Обновите страницу.',
        }, status=400)
    audit = KaspiPriceAudit.objects.filter(
        offer=offer, source_filename=source_file,
        product_id=product_id).first() if source_file else None
    # Screenshot evidence must be associated with an audited URL, not a
    # user-submitted address that could belong to another card.
    existing_material = BuyingComparisonMaterial.objects.filter(
        offer=offer, source_filename=source_file,
        kaspi_product_id=product_id).first()
    url = ((audit.card_url if audit else '') or
           (existing_material.kaspi_url if existing_material else '') or
           (record.kaspi_url if record and not source_file else ''))[:2048]
    encoded = 'data:image/jpeg;base64,' + base64.b64encode(data).decode('ascii')
    with transaction.atomic():
        material, _ = BuyingComparisonMaterial.objects.select_for_update().get_or_create(
            offer=offer, source_filename=source_file, kaspi_product_id=product_id,
            defaults={'supplier_url': offer.supplier_url or '',
                      'kaspi_url': url or (record.kaspi_url if record else '')})
        existing = material.kaspi_data if isinstance(material.kaspi_data, dict) else {}
        try:
            updated, changed = append_screenshot_evidence(existing, encoded)
        except ValueError as exc:
            return JsonResponse({'error': str(exc)}, status=400)
        # Repeated paste is idempotent: it must not revoke a previous review,
        # change checked_at, or overwrite the prior manual confirmation.
        if changed:
            material.kaspi_data = updated
            material.kaspi_status = 'manual_pending'
            material.kaspi_error = ''
            material.save(update_fields=['kaspi_data', 'kaspi_status', 'kaspi_error', 'checked_at'])
    return JsonResponse({'ok': True, 'changed': changed, 'count': len(updated['manual_screenshots']), 'image': encoded,
                         'message': ('Скриншот сохранён. Характеристики требуют подтверждения.'
                                     if changed else 'Этот скриншот уже сохранён.')})


def _target(request, pk):
    offer = get_object_or_404(Offer, pk=pk,
                              pk__in=eligible_comparison_offer_ids())
    source_file = str(request.POST.get('source_file') or '').strip()[:255]
    product_id = str(request.POST.get('product_id') or '').strip()[:80]
    srr = srr_review_snapshot(offer, source_file)
    if not _is_selected_card(offer, source_file, product_id):
        from django.http import Http404
        raise Http404('Эта карточка не допущена к обработке.')
    material = get_object_or_404(BuyingComparisonMaterial,
                                 offer=offer, source_filename=source_file,
                                 kaspi_product_id=product_id)
    if not _is_selected_card(offer, source_file, product_id):
        from django.http import Http404
        raise Http404('Карточка Kaspi не соответствует выбранной выгрузке.')
    return offer, material


@access('sales', 'admin')
@require_POST
def recognize_kaspi_screenshots(request, pk):
    offer, material = _target(request, pk)
    details = material.kaspi_data if isinstance(material.kaspi_data, dict) else {}
    screenshots = [i for i in details.get('manual_screenshots', [])
                   if isinstance(i, str) and i.startswith('data:image/jpeg;base64,')][:3]
    try:
        result = recognize_screenshots(screenshots, article=offer.article, brand=offer.brand)
    except ValueError as exc:
        return JsonResponse({'error': str(exc)}, status=503)
    result = separate_article_oem(screenshot_article_fields(result), offer.article)
    proposed_box = result.pop('product_photo_box', None)
    preview = crop_photo(screenshots, proposed_box) if proposed_box else None
    answer = {
        'photo_box': proposed_box if preview else None,
        'photo_preview': preview or '', 'ok': True, 'fields': result,
        'article_matches': article_agrees(result.get('article'), offer.article),
        'brand_matches': result.get('brand', '').casefold() == offer.brand.casefold(),
        'auto_saved': False,
    }
    if request.POST.get('auto_apply') == 'yes':
        response = _save_screenshot_fields(request, offer, material, result,
            photo_box=proposed_box, automatic=True,
            expected_screenshots=screenshots)
        saved = json.loads(response.content)
        answer['auto_saved'] = response.status_code == 200
        answer['message' if answer['auto_saved'] else 'auto_error'] = (
            saved.get('message') or saved.get('error'))
    return JsonResponse(answer)


@access('sales', 'admin')
@require_POST
def confirm_kaspi_screenshots(request, pk):
    offer, material = _target(request, pk)
    details = material.kaspi_data if isinstance(material.kaspi_data, dict) else {}
    if not details.get('manual_screenshots'):
        return JsonResponse({'error': 'Нет сохранённых скриншотов.'}, status=400)
    try:
        payload = json.loads(request.body.decode('utf-8')) if request.content_type == 'application/json' else {
            field: request.POST.get(field, '') for field in FIELDS
        }
        if not isinstance(payload, dict):
            raise ValueError()
    except (ValueError, UnicodeError, json.JSONDecodeError):
        return JsonResponse({'error': 'Неверный формат данных.'}, status=400)
    return _save_screenshot_fields(request, offer, material, payload,
        photo_box=request.POST.get('photo_box', ''))


def _save_screenshot_fields(request, offer, material, payload, *, photo_box=None,
                            automatic=False, expected_screenshots=None):
    """Apply only this offer/export/card; OCR is not a human identity review."""
    if automatic:
        current = BuyingComparisonMaterial.objects.get(pk=material.pk)
        current_audit = KaspiPriceAudit.objects.filter(offer=offer,
            source_filename=current.source_filename, product_id=current.kaspi_product_id).first()
        if manual_confirmation_applies(current, current_audit):
            return JsonResponse({'ok': True, 'message': 'Ручное подтверждение уже сохранено.'})
    fields = {field: str(payload.get(field) or '').strip()[:TEXT_LIMITS[field]]
              for field in FIELDS}
    fields = separate_article_oem(screenshot_article_fields(fields), offer.article)
    if automatic and not article_agrees(fields['article'], offer.article):
        observed = fields['article'] or 'не распознан'
        left_right = (article_agrees(observed[:-1], offer.article[:-1])
                      and {observed[-1:].casefold(), offer.article[-1:].casefold()} == {'l', 'r'})
        explanation = 'L/R — разные детали. ' if left_right else ''
        return JsonResponse({'error':
            f'Цена и данные не обновлены. Артикул Kaspi: {observed}; '
            f'у поставщика: {offer.article}. ' + explanation +
            'Проверьте артикул на скриншоте и исправьте распознавание '
            'или загрузите скриншот точного товара.'}, status=400)
    if automatic and fields['brand'].casefold() != offer.brand.casefold():
        return JsonResponse({'error': f'Цена и данные не обновлены. Бренд Kaspi: {fields["brand"] or "не распознан"}; '
                             f'у поставщика: {offer.brand}. Проверьте бренд на скриншоте.'}, status=400)
    if not automatic and not (fields['brand'] and fields['article']):
        return JsonResponse({'error': 'Заполните бренд и артикул перед сохранением.'}, status=400)
    try:
        price = parsed_screenshot_price(fields['screenshot_price']) if fields['screenshot_price'] else None
        product_id = fields['screenshot_product_id']
        if product_id and (not product_id.isascii() or not product_id.isdecimal()):
            raise ValueError('Код товара Kaspi должен содержать только цифры.')
    except ValueError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    with transaction.atomic():
        material = BuyingComparisonMaterial.objects.select_for_update().get(pk=material.pk)
        existing = material.kaspi_data if isinstance(material.kaspi_data, dict) else {}
        if automatic and current_audit and manual_confirmation_applies(material, current_audit):
            return JsonResponse({'ok': True, 'message': 'Ручное подтверждение уже сохранено.'})
        if expected_screenshots is not None and existing.get('manual_screenshots', []) != expected_screenshots:
            return JsonResponse({'error': 'Скриншоты изменились во время распознавания. Повторите распознавание.'}, status=409)
        if automatic:
            # A partial screenshot must not erase previously saved attributes.
            fields = {key: value or str(existing.get(key) or '')
                      for key, value in fields.items() if key in FIELDS}
            # Brand/article above were checked against the actual OCR, before merging.
        audit = KaspiPriceAudit.objects.select_for_update().filter(
            offer=offer, source_filename=material.source_filename,
            product_id=material.kaspi_product_id).first()
        if product_id and product_id != material.kaspi_product_id and price is None:
            return JsonResponse({'error': 'На скриншоте другая карточка, но полная цена не распознана. Уточните цену вручную.'}, status=400)
        if price is not None and audit is None:
            return JsonResponse({'error': 'Нет расчёта для этой выгрузки и карточки. Цена не сохранена.'}, status=400)
        if price is not None:
            from decimal import Decimal
            from .catalog_paging import net_buying_profit
            previous = {key: str(getattr(audit, key)) for key in (
                'min_price', 'profit', 'roi', 'product_id', 'card_url', 'seller_name',
                'card_title', 'identity_status', 'observed_at')}
            if audit.cost_snapshot <= 0:
                return JsonResponse({'error': 'Для расчёта требуется закупочная цена.'}, status=400)
            audit.min_price = price
            audit.profit = net_buying_profit(price, audit.cost_snapshot,
                audit.commission_snapshot, audit.expenses_snapshot).quantize(Decimal('.01'))
            audit.roi = (audit.profit * 100 / audit.cost_snapshot).quantize(Decimal('.0001'))
            audit.identity_status = 'needs_review' if automatic else 'verified'
            if price != Decimal(previous['min_price']) or (product_id and product_id != audit.product_id):
                audit.minimum_review_status = 'needs_review'
                audit.minimum_reviewed_at = None
                audit.minimum_review_evidence = {}
            if price != Decimal(previous['min_price']) or (product_id and product_id != audit.product_id):
                audit.seller_name = ''
                supplier_evidence = {key: value for key, value in (audit.price_evidence or {}).items()
                    if key.startswith('supplier_') or key in ('application', 'selection_request_id', 'price_batch_id')}
                audit.price_evidence = {**supplier_evidence, 'source': 'screenshot', 'material_id': material.pk,
                    'observed_at': timezone.now().isoformat(), 'coverage': 'single_card_screenshot'}
            if product_id:
                if BuyingComparisonMaterial.objects.filter(offer=offer,
                        source_filename=material.source_filename,
                        kaspi_product_id=product_id).exclude(pk=material.pk).exists():
                    return JsonResponse({'error': 'Для этого кода уже есть сохранённая карточка. Откройте её для исправления.'}, status=409)
                import re
                audit.product_id = product_id
                audit.card_url = re.sub(r'-\d+/?$', '-' + product_id + '/', audit.card_url)
                if not audit.card_url.endswith('-' + product_id + '/'):
                    audit.card_url = 'https://kaspi.kz/shop/p/product-' + product_id + '/'
                material.kaspi_product_id = product_id
                material.kaspi_url = audit.card_url
            audit.card_title = fields['name'] or audit.card_title
            audit.save()
            Activity.objects.create(user=request.user, action='kaspi_screenshot_price', details={
                'offer': offer.pk, 'source': material.source_filename,
                'previous': previous, 'price': str(price), 'product_id': audit.product_id,
                'material': material.pk, 'automatic': automatic})
        if not automatic:
            if audit:
                audit.identity_status = 'verified'
                audit.save(update_fields=['identity_status'])
            Activity.objects.create(user=request.user, action='kaspi_identity_review', details={
                'offer': offer.pk, 'source': material.source_filename,
                'product_id': material.kaspi_product_id, 'status': 'verified',
                'method': 'confirm_and_save',
                'supplier_brand': offer.brand, 'supplier_article': offer.article,
                'confirmed_brand': fields['brand'], 'confirmed_article': fields['article']})
        screenshots = [
            s for s in existing.get('manual_screenshots', [])
            if isinstance(s, str) and s.startswith('data:image/jpeg;base64,')
        ][:MAX_SHOTS]
        selected_box = photo_box_from_request(json.dumps(photo_box) if isinstance(photo_box, list) else photo_box or '', len(screenshots))
        photo = crop_photo(screenshots, selected_box) if selected_box else None
        # Explicit manager confirmation applies this observation to the scoped calculation.
        saved = {
            **existing, **{k: v for k, v in fields.items() if k != 'screenshot_price'},
            'screenshot_price': price_from_image(fields['screenshot_price']) or existing.get('screenshot_price', ''),
            'price_applied': price is not None or existing.get('price_applied', False),
        }
        if automatic:
            saved.pop('manual_confirmed_at', None)
            saved.pop('manual_confirmed_by', None)
            saved.update(auto_applied_at=timezone.now().isoformat(), auto_applied_by=request.user.pk)
        else:
            saved.update(manual_confirmed_at=timezone.now().isoformat(), manual_confirmed_by=request.user.pk,
                         manual_confirmed_article=offer.article,
                         manual_confirmed_brand=offer.brand,
                         manual_identity_decision='verified')
        if photo:
            previous = existing.get('images')
            old_remote = [v for v in previous if isinstance(v, str) and
                          v.startswith('https://')] if isinstance(previous, list) else []
            saved['images'] = [photo] + old_remote[:7]
            saved['photo_origin'] = 'cropped_from_manual_screenshot'
        material.kaspi_data = saved
        material.kaspi_status = 'screenshot_extracted' if automatic else 'manual_verified'
        material.kaspi_error = ''
        material.save(update_fields=['kaspi_data', 'kaspi_status', 'kaspi_error', 'checked_at', 'kaspi_product_id', 'kaspi_url'])
    return JsonResponse({'ok': True, 'identity_status': 'needs_review' if automatic else 'verified',
        'message': ('Данные Kaspi заполнены автоматически.' if automatic else
                    'Совпадение подтверждено. Данные сохранены.') +
                   (' Цена применена к расчёту.' if price is not None else '')})


@access('sales', 'admin')
@require_POST
def manage_kaspi_screenshot(request, pk):
    """Delete one screenshot or explicitly duplicate one; never touch price fields.

    A deliberate duplicate differs from accidental re-pasting, which is idempotent.
    """
    offer, material = _target(request, pk)
    action = str(request.POST.get('action') or '').strip()
    if action not in ('delete', 'duplicate'):
        return JsonResponse({'error': 'Неизвестное действие со скриншотом.'}, status=400)
    try:
        index = int(request.POST.get('index', ''))
    except (ValueError, TypeError):
        return JsonResponse({'error': 'Неверный номер скриншота.'}, status=400)
    with transaction.atomic():
        material = BuyingComparisonMaterial.objects.select_for_update().get(pk=material.pk)
        details = material.kaspi_data if isinstance(material.kaspi_data, dict) else {}
        shots = [s for s in details.get('manual_screenshots', [])
                 if isinstance(s, str) and s.startswith('data:image/jpeg;base64,')][:MAX_SHOTS]
        if not 0 <= index < len(shots):
            return JsonResponse({'error': 'Скриншот не найден. Обновите страницу.'}, status=404)
        if action == 'duplicate':
            if len(shots) >= MAX_SHOTS:
                return JsonResponse({'error': 'Для пробной карточки доступно до 3 скриншотов.'}, status=400)
            shots.insert(index + 1, shots[index])
        else:
            shots.pop(index)
        # Editing evidence revokes prior manual verification until re-confirmed.
        data = {**details, 'manual_screenshots': shots}
        if data.get('photo_origin') == 'cropped_from_manual_screenshot':
            data.pop('images', None)
            data.pop('photo_origin', None)
        data.pop('manual_confirmed_at', None)
        data.pop('manual_confirmed_by', None)
        material.kaspi_data = data
        material.kaspi_status = 'manual_pending' if shots else 'pending'
        material.kaspi_error = ''
        material.save(update_fields=['kaspi_data', 'kaspi_status', 'kaspi_error', 'checked_at'])
    return JsonResponse({'ok': True, 'count': len(shots),
                         'message': ('Скриншот удалён.' if action == 'delete'
                                     else 'Копия скриншота сохранена.')})


@access('sales', 'admin')
@require_POST
def review_kaspi_identity(request, pk):
    """Explicit human identity decision for one audited source/card pair.

    Does not change any recorded supplier or Kaspi price, or automatically
    admit a candidate to the permanent buying register.
    """
    offer = get_object_or_404(Offer, pk=pk)
    source = str(request.POST.get('source_file') or '').strip()[:255]
    product = str(request.POST.get('product_id') or '').strip()[:80]
    audit = get_object_or_404(KaspiPriceAudit, offer=offer,
                              source_filename=source, product_id=product)
    status = str(request.POST.get('identity_status') or '').strip()
    if status not in ('verified', 'needs_review', 'mismatch'):
        return JsonResponse({'error': 'Неизвестный статус соответствия.'}, status=400)
    # The explicit manager decision is authoritative for this source/card.
    # Financial/availability checks belong to procurement, not identity review.
    with transaction.atomic():
        audit = KaspiPriceAudit.objects.select_for_update().get(pk=audit.pk)
        before = audit.identity_status
        material = BuyingComparisonMaterial.objects.select_for_update().filter(offer=offer,
            source_filename=source, kaspi_product_id=product).first()
        if status == 'verified':
            if material is None:
                material = BuyingComparisonMaterial.objects.create(offer=offer,
                    source_filename=source, kaspi_product_id=product, kaspi_url=audit.card_url)
            data = material.kaspi_data if isinstance(material.kaspi_data, dict) else {}
            if not manual_confirmation_applies(material, audit):
                material.kaspi_data = {**data, 'manual_identity_decision': 'verified',
                    'manual_confirmed_at': timezone.now().isoformat(),
                    'manual_confirmed_by': request.user.pk,
                    'manual_confirmed_article': offer.article,
                    'manual_confirmed_brand': offer.brand}
                material.kaspi_status = 'manual_verified'
                material.save(update_fields=['kaspi_data', 'kaspi_status', 'checked_at'])
        elif material and isinstance(material.kaspi_data, dict):
            material.kaspi_data = {**material.kaspi_data, 'manual_identity_decision': status}
            material.save(update_fields=['kaspi_data'])
        if before != status:
            audit.identity_status = status
            audit.save(update_fields=['identity_status'])
            Activity.objects.create(
                user=request.user, action='kaspi_identity_review',
                details={'offer': offer.pk, 'source': source, 'product_id': product,
                         'previous_status': before, 'status': status})
    messages.success(request, {
        'verified': 'Совпадение подтверждено. Финансовые условия перед закупкой проверяются повторно.',
        'needs_review': 'Карточка оставлена на проверку.',
        'mismatch': 'Карточка помечена «Не соответствует». Закупка заблокирована.',
    }[status])
    return redirect(reverse('procurement:comparison', args=[offer.pk]) + '?' +
                    urlencode({'apify_source': source}))
