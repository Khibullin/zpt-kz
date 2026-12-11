"""Catalogue identities and warehouse aliases resolve through one product link."""
from collections import defaultdict
import hashlib
import json

from django.core.exceptions import ValidationError
from django.db import transaction
from catalog.models import ProductKaspiListing
from .models import Item, ItemAlias, StockSnapshot, ImportBatch, KaspiMappingReview
from .matching import candidate_articles


def catalog_links():
    result = {}
    owners = defaultdict(set)
    for item in Item.objects.exclude(catalog_product=None).only('pk', 'catalog_product_id'):
        owners[item.catalog_product_id].add(item.pk)
    for listing in ProductKaspiListing.objects.filter(product_id__in=owners):
        for code in (listing.master_sku, listing.merchant_sku):
            if code:
                result.setdefault(code, set()).update(owners[listing.product_id])
    return {code: next(iter(ids)) for code, ids in result.items() if len(ids) == 1}


def group_basis(item, rows):
    codes=[r['code'] for r in rows]
    aliases=dict(ItemAlias.objects.filter(source='kaspi',item=item,code__in=codes).values_list('code','multiplier'))
    return {'unit':item.unit,'product':item.catalog_product_id,
            'multipliers':{c:aliases.get(c,1) for c in codes},
            'names':{r['code']:r.get('name','') for r in rows}}


def group_quantity(item, rows):
    """Never infer allocation merely because the sum happens to match Rapida."""
    if len(rows) == 1:
        return rows[0]['qty'], False
    review = item.kaspi_reviews.order_by('-pk').first()
    codes = sorted(r['code'] for r in rows)
    if not review or review.basis!=group_basis(item,rows) or review.mode != item.kaspi_stock_mode or sorted(review.codes) != codes:
        return None, False
    values = [r['qty'] for r in rows]
    if None in values:
        return None, False
    if item.kaspi_stock_mode == 'allocated':
        return sum(values), True
    if item.kaspi_stock_mode == 'shared' and len(set(values)) == 1:
        return values[0], True
    return None, False


def review_groups():
    batch = ImportBatch.objects.filter(kind='stock').defer('original_data').order_by('-as_of','-pk').first()
    if not batch:
        return []
    items = list(Item.objects.exclude(article='').order_by('article'))
    by_article = defaultdict(list)
    for item in items:
        by_article[item.article].append(item)
    groups = defaultdict(list)
    links = catalog_links()
    aliases = {a.code:a.item_id for a in ItemAlias.objects.filter(source='kaspi')}
    for snapshot in StockSnapshot.objects.filter(batch=batch).order_by('sku'):
        candidates = candidate_articles(snapshot.sku, snapshot.name, by_article)
        owner = aliases.get(snapshot.sku, links.get(snapshot.sku))
        item = next((i for i in items if i.pk == owner), None) if owner else (
            by_article[candidates[0]][0] if len(candidates)==1 and len(by_article[candidates[0]])==1 else None)
        if item:
            groups[item.pk].append(dict(code=snapshot.sku, name=snapshot.name, qty=snapshot.quantity,
                                        linked=bool(owner)))
    result=[]
    for item in items:
        rows=groups[item.pk]
        if len(rows)<2:continue
        payload=[batch.pk,item.pk,[(r['code'],r['name'],r['qty'],r['linked']) for r in rows]]
        value,confirmed=group_quantity(item,rows)
        result.append(dict(item=item,rows=rows,confirmed=confirmed,value=value,
            fingerprint=hashlib.sha256(json.dumps(payload,ensure_ascii=False).encode()).hexdigest()))
    return result


@transaction.atomic
def confirm_group(item_id, mode, fingerprint, note, user):
    if mode not in ('allocated','shared') or not note.strip():
        raise ValidationError('Выберите схему остатка и укажите основание проверки товара.')
    item=Item.objects.select_for_update().get(pk=item_id)
    group=next((g for g in review_groups() if g['item'].pk==item.pk),None)
    if not group or group['fingerprint']!=fingerprint:
        raise ValidationError('Карточки или исходный файл изменились. Обновите страницу.')
    if not item.catalog_product_id or item.unit=='pending':
        raise ValidationError('Сначала подтвердите товар каталога и единицу учёта.')
    if mode=='shared' and len({r['qty'] for r in group['rows']})!=1:
        raise ValidationError('Для общего остатка количества SKU должны совпадать. Разница остаётся на проверке.')
    if any(r['qty'] is None for r in group['rows']):
        raise ValidationError('В файле отсутствует количество.')
    for row in group['rows']:
        other=ProductKaspiListing.objects.filter(master_sku=row['code']).exclude(product_id=item.catalog_product_id)
        alias=ItemAlias.objects.filter(source='kaspi',code=row['code']).first()
        if other.exists() or (alias and (alias.item_id!=item.pk or alias.multiplier!=1)):
            raise ValidationError('SKU уже связан с другим товаром или упаковкой. Проверьте привязку.')
        ProductKaspiListing.objects.get_or_create(product_id=item.catalog_product_id,master_sku=row['code'],
            defaults={'merchant_sku':item.article,'publish_to_kaspi':False})
        ItemAlias.objects.get_or_create(source='kaspi',code=row['code'],
            defaults={'item':item,'multiplier':1,'confirmed_by':user})
    item.kaspi_stock_mode=mode
    item.save(update_fields=['kaspi_stock_mode'])
    KaspiMappingReview.objects.create(item=item,mode=mode,codes=[r['code'] for r in group['rows']],
                                    note=note.strip()[:500],created_by=user,basis=group_basis(item,group['rows']))
