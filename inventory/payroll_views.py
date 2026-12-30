import copy
import re
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from zipfile import BadZipFile

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from .models import PayrollCalculation, PayrollSalesSource
from .payroll import may_read_payroll, summarize
from .payroll_forms import SalaryUploadForm
from .payroll_import import upload_sales, month_end


def report_end(report):
    end = report.payload.get('period_end')
    if end:
        return min(date.fromisoformat(end), month_end(report.period))
    dates = re.findall(r'\d{2}\.\d{2}\.\d{4}', report.payload.get('source_period', ''))
    return min(datetime.strptime(dates[-1], '%d.%m.%Y').date(), month_end(report.period)) if dates else None


@login_required(login_url='office_login')
@require_http_methods(['GET', 'HEAD', 'POST'])
@never_cache
def rashid_salary(request):
    if not may_read_payroll(request.user):
        return render(request, 'procurement/access_denied.html', status=403)
    form = None
    status = 200
    if request.method == 'POST':
        form = SalaryUploadForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                upload = form.cleaned_data['sales_file']
                saved, created = upload_sales(upload.read(), upload.name, form.cleaned_data['month'], request.user)
            except ValidationError as exc:
                form.add_error(None, exc)
            except (ValueError, KeyError, TypeError, OSError):
                form.add_error(None, 'Не удалось прочитать отчёт. Проверьте формат исходного файла Kaspi.')
            except BadZipFile:
                form.add_error('sales_file', 'Файл повреждён или не является XLSX.')
            else:
                messages.success(request, 'Месяц пересчитан. Предыдущая версия сохранена.' if created else
                                 'Этот расчёт уже сохранён. Повторная версия не создана.')
                return redirect(f'{request.path}?version={saved.pk}')
        status = 400
    reports = list(PayrollCalculation.objects.select_related('sales_source').defer('sales_source__original_data').order_by('-period', '-created_at', '-pk'))
    selected = next((r for r in reports if str(r.pk) == request.GET.get('version')), None)
    requested_month = request.POST.get('month') if request.method == 'POST' else request.GET.get('month')
    try:
        period = datetime.strptime(requested_month, '%Y-%m').date() if requested_month else None
    except (TypeError, ValueError):
        period = None
    period = selected.period if selected else period or (reports[0].period if reports else timezone.localdate().replace(day=1))
    selected = selected or next((r for r in reports if r.period == period), None)
    if form is None:
        form = SalaryUploadForm(initial={'month': period.strftime('%Y-%m')})
    months, seen, versions = [], set(), []
    summaries = {r.pk: summarize(r.payload) for r in reports}
    for report in reports:
        if report.period not in seen:
            seen.add(report.period)
            months.append(dict(report=report, totals=summaries[report.pk], count=sum(r.period == report.period for r in reports)))
    older_total = None
    for report in reversed([r for r in reports if r.period == period]):
        amount = summaries[report.pk]['salary']
        versions.append(dict(report=report, amount=amount, delta=None if older_total is None else amount - older_total, through=report_end(report)))
        older_total = amount
    versions.reverse()
    context = dict(reports=reports, report=selected, upload_form=form, months=months, versions=versions,
                   selected_period=period, latest_version=versions[0]['report'].pk if versions else None)
    if selected:
        context['totals'] = summaries[selected.pk]
        display_rows = copy.deepcopy(selected.payload['rows'])
        for row in display_rows:
            base = None
            if row['group'] == 'Китай':
                base = Decimal(row['value'])
            elif row['group'] == 'Омега':
                base = Decimal(row['value']) - Decimal(row['cost'])
                row['markup'] = str(base)
            row['bonus'] = str((base * Decimal('.20')).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)) if base is not None else None
        context['groups'] = [(label, [r for r in display_rows if r['group'] == label]) for label in ('Китай', 'Омега', 'Не определено')]
        context['has_source'] = bool(selected.sales_source_id or PayrollSalesSource.objects.filter(digest=selected.payload['source_digest']).exists())
    response = render(request, 'inventory/rashid_salary.html', context, status=status)
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Referrer-Policy'] = 'same-origin'
    return response


@login_required(login_url='office_login')
@require_safe
@never_cache
def salary_source(request, pk):
    if not may_read_payroll(request.user):
        return render(request, 'procurement/access_denied.html', status=403)
    report = get_object_or_404(PayrollCalculation, pk=pk)
    source = report.sales_source or PayrollSalesSource.objects.filter(digest=report.payload['source_digest']).first()
    if source is None:
        raise Http404('Исходный файл этой версии ещё не загружен.')
    response = FileResponse(BytesIO(bytes(source.original_data)), as_attachment=True, filename=source.filename,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response
