"""Read supplier evidence without attributing a shared advance to one order."""
from io import BytesIO
from django.http import FileResponse
from django.db.models import Exists, OuterRef, Q
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from .models import SupplierStatement
from .permissions import accounting_access


def visible_statements(user):
    from procurement.staff_access import profile, allowed
    rows = SupplierStatement.objects.defer('data').select_related('supplier').prefetch_related('lines')
    if profile(user) is not None and not allowed(user, 'purchases', 'view'):
        return rows.none()
    rows = rows if user.is_superuser else rows.filter(created_by=user)
    newer = rows.filter(supplier_id=OuterRef('supplier_id'), buyer=OuterRef('buyer')).filter(
        Q(as_of__gt=OuterRef('as_of')) | Q(as_of=OuterRef('as_of'), pk__gt=OuterRef('pk')))
    return rows.annotate(is_current=~Exists(newer))


def balance_totals(statements):
    """One latest snapshot per supplier/buyer; old acts never count twice."""
    totals = {}
    for statement in statements:
        if statement.is_current:
            row = totals.setdefault(statement.supplier_id, {'supplier': statement.supplier.name, 'amount': 0})
            row['amount'] += statement.closing_advance
    return list(totals.values())


def unique_invoice_lines(lines):
    """The act's 31981 and cabinet's 00ТК-031981 reference one invoice."""
    result = {}
    for line in lines:
        if line.kind == 'invoice':
            reference = line.reference.removeprefix('00ТК-').lstrip('0')
            result[(reference, line.date, line.amount)] = line
    return list(result.values())


@never_cache
@accounting_access
def statement_file(request, pk):
    statement = get_object_or_404(visible_statements(request.user), pk=pk)
    response = FileResponse(BytesIO(bytes(statement.data)), as_attachment=True, filename=statement.filename)
    response['X-Content-Type-Options'] = 'nosniff'
    return response
