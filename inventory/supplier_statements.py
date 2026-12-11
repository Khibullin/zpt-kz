"""Read supplier evidence without attributing a shared advance to one order."""
from io import BytesIO
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from .models import SupplierStatement
from .permissions import accounting_access


def visible_statements(user):
    from procurement.staff_access import profile, allowed
    rows = SupplierStatement.objects.defer('data').select_related('supplier').prefetch_related('lines')
    if profile(user) is not None and not allowed(user, 'purchases', 'view'):
        return rows.none()
    return rows if user.is_superuser else rows.filter(created_by=user)


@never_cache
@accounting_access
def statement_file(request, pk):
    statement = get_object_or_404(visible_statements(request.user), pk=pk)
    response = FileResponse(BytesIO(bytes(statement.data)), as_attachment=True, filename=statement.filename)
    response['X-Content-Type-Options'] = 'nosniff'
    return response
