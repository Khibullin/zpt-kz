"""Supplier invoices awaiting warehouse accounting; never warehouse balances."""
from .models import GoodsDocument

PENDING_NOTE = 'Рапида ещё не оприходовала; в Kaspi загружены не все товары. Отсутствие в файлах не является недостачей.'


def pending_documents(user=None):
    rows = GoodsDocument.objects.filter(kind='receipt', evidence_only=True).order_by('-date', '-pk')
    if user is not None:
        from procurement.staff_access import allowed
        if not allowed(user, 'receipts', 'view'):
            return rows.none()
        if not user.is_superuser:
            rows = rows.filter(created_by=user)
    return rows


def pending_keys(documents):
    return {(str(row.get('brand', '')).strip().casefold(), str(row.get('article', '')).strip().casefold())
            for doc in documents for row in doc.source_lines if row.get('article')}


def add_pending_notes(analysis, documents):
    if not analysis:
        return
    keys = pending_keys(documents)
    for row in analysis['comparisons']:
        article = str(row.get('article') or row.get('code') or '').strip().casefold()
        brand = str(row.get('brand') or '').strip().casefold()
        if (brand, article) in keys:
            row['pending_receipt_note'] = PENDING_NOTE
            row['needs_review'] = True
