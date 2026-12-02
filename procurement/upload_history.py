"""Upload filters use recorded intake dates, never a price's last edit time."""
from zoneinfo import ZoneInfo

from django.db.models import F, JSONField, CharField, Value, Q, Exists, OuterRef
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Coalesce, NullIf
from django.utils import timezone

from .catalog_paging import MIN_PROFITABLE_COST, MIN_PROFITABLE_ROI
from .models import Activity, KaspiPriceAudit

LOCAL_ZONE = ZoneInfo('Asia/Qyzylorda')


def upload_history(supplier=None):
    sources = KaspiPriceAudit.objects.all()
    if supplier:
        sources = sources.filter(offer__supplier=supplier)
    # Existing uploads are backfilled once by migration. The fallback only
    # serves legacy/bulk-created records without derived metadata.
    metadata = Coalesce(F('history_metadata'), F('details'), output_field=JSONField())
    source = Coalesce(
        NullIf(KeyTextTransform('audit_source', '_history_details'), Value('')),
        KeyTextTransform('filename', '_history_details'), output_field=CharField())
    events = (Activity.objects.filter(action__in=(
        'apify_upload_session', 'manual_buying_upload'))
        .annotate(_history_details=metadata, _source=source)
        .filter(Exists(sources.filter(source_filename=OuterRef('_source'))) |
                (Q(action='manual_buying_upload', _history_details__schema_version=2) &
                 (Q(_history_details__supplier_id=supplier.pk) if supplier else Q())))
        .defer('details')
        .order_by('-created_at', '-pk'))
    result = []
    for event in events.iterator(chunk_size=100):
        # Manual uploads retain the complete supplier/monitoring payload in
        # details. The dropdown needs only label and filename, not every row.
        d = event._history_details or {}
        if event.action == 'apify_upload_session':
            from .apify_profitable_publish import complete_session
            event.details = d  # Small session metadata, in memory only.
            if not complete_session(event):
                continue
        result.append({
            'id': event.pk, 'source': event._source,
            'label': d.get('label') or d.get('filename') or event._source,
            'uploaded_at': event.created_at,
        })
    return result


def resolve_upload_filter(request, supplier=None):
    history = upload_history(supplier)
    selected = request.GET.get('upload', '').strip()
    chosen = []
    if selected == 'latest':
        chosen = history[:1]
    elif selected == 'today':
        today = timezone.now().astimezone(LOCAL_ZONE).date()
        chosen = [h for h in history
                  if h['uploaded_at'].astimezone(LOCAL_ZONE).date() == today]
    elif selected:
        chosen = [h for h in history if str(h['id']) == selected]
    # [] must remain an empty scope, never silently become the full catalogue.
    request.buying_upload_sources = list(dict.fromkeys(h['source'] for h in chosen)) if selected else None
    request.buying_upload_history = {}
    for entry in history:
        request.buying_upload_history.setdefault(entry['source'], entry)
    for entry in chosen:
        request.buying_upload_history[entry['source']] = entry
    request.buying_upload_selected = selected
    options = history[:30]
    for entry in chosen:
        if entry not in options:
            options.append(entry)
    return options, chosen


def upload_review(request, supplier=None):
    sources = getattr(request, 'buying_upload_sources', None)
    if sources is None:
        return None
    audits = KaspiPriceAudit.objects.filter(source_filename__in=sources).select_related('offer')
    if supplier:
        audits = audits.filter(offer__supplier=supplier)
    rows, eligible, total = [], 0, 0
    for audit in audits.order_by('offer__article', 'pk').iterator(chunk_size=100):
        total += 1
        reasons = financial_reasons(audit)
        eligible += not reasons
        if len(rows) < 40:
            rows.append({'audit': audit, 'reason': '; '.join(reasons) or 'Финансовые условия пройдены'})
    from .manual_monitoring_upload import pending_upload_entries
    pending = pending_upload_entries(sources, supplier)
    fitment = [r for r in pending if r['status'] == 'fitment_review']
    missing = [r for r in pending if r['status'] != 'fitment_review']
    total += len(missing)
    return {'total': total, 'eligible': eligible, 'excluded': total - eligible, 'rows': rows,
            'unconfirmed': len(missing), 'fitment_review': fitment}


def annotate_upload_dates(request, rows):
    history = getattr(request, 'buying_upload_history', {})
    for row in rows:
        event = history.get(row.get('audit_file'))
        if event:
            row['uploaded_at'] = event['uploaded_at']


def financial_reasons(audit):
    """Explain admission gates without changing saved audit or register data."""
    from .analysis import stock_status
    reasons = []
    if audit.cost_snapshot < MIN_PROFITABLE_COST:
        reasons.append('Закупка ниже 1 000 ₸')
    if audit.profit < 1000:
        reasons.append('Прибыль ниже 1 000 ₸')
    if audit.roi < MIN_PROFITABLE_ROI:
        reasons.append('Доходность ниже 50%')
    stock = (audit.price_evidence or {}).get('supplier_stock', audit.offer.stock)
    if stock_status(str(stock)) != 'in_stock':
        reasons.append('Наличие не подтверждено')
    return reasons
