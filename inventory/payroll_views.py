from decimal import Decimal, ROUND_HALF_UP
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import PayrollCalculation
from .payroll import may_read_payroll, summarize


@login_required(login_url='office_login')
@require_safe
@never_cache
def rashid_salary(request):
    if not may_read_payroll(request.user):
        return render(request, 'procurement/access_denied.html', status=403)
    reports = PayrollCalculation.objects.order_by('-period', '-created_at', '-pk')
    selected = reports.filter(pk=request.GET.get('version')).first() if request.GET.get('version', '').isdigit() else None
    selected = selected or reports.first()
    context = {'reports': reports, 'report': selected}
    if selected:
        context['totals'] = summarize(selected.payload)
        # Render derived values from the bases, never trust a pasted subtotal.
        for row in selected.payload['rows']:
            base = None
            if row['group'] == 'Китай':
                base = Decimal(row['value'])
            elif row['group'] == 'Омега':
                base = Decimal(row['value']) - Decimal(row['cost'])
                row['markup'] = str(base)
            row['bonus'] = str((base * Decimal('.20')).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)) if base is not None else None
        context['groups'] = [(label, [r for r in selected.payload['rows'] if r['group'] == label])
                             for label in ('Китай', 'Омега', 'Не определено')]
    response = render(request, 'inventory/rashid_salary.html', context)
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Referrer-Policy'] = 'same-origin'
    return response
