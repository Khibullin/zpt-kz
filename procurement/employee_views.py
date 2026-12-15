"""Named employees and an explicit permission matrix."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .models import EmployeeAccess, Membership, Activity
from .staff_access import ACTIONS, SECTIONS, allowed, can_create_employee


class EmployeeForm(forms.Form):
    first_name = forms.CharField(label='Имя', max_length=150, required=False)
    last_name = forms.CharField(label='Фамилия', max_length=150, required=False)
    enabled = forms.BooleanField(label='Доступ к служебному кабинету включён', required=False)
    version = forms.IntegerField(widget=forms.HiddenInput)


@never_cache
@login_required(login_url='office_login')
@require_http_methods(['GET', 'POST'])
def employees(request):
    if not allowed(request.user, 'employees'):
        return render(request, 'office/access_denied.html', status=403)
    accounts = EmployeeAccess.objects.select_related('user').order_by('-enabled', '-email_verified', 'user__first_name', 'user__last_name', 'email')
    selected = request.POST.get('employee') if request.method == 'POST' else request.GET.get('employee')
    employee = get_object_or_404(accounts, pk=selected) if str(selected or '').isdigit() else accounts.first()
    form = None
    if employee:
        form = EmployeeForm(request.POST if request.method == 'POST' else None, initial={
            'first_name':employee.user.first_name, 'last_name':employee.user.last_name,
            'enabled':employee.enabled, 'version':employee.version,
        })
    status = 200
    if request.method == 'POST':
        if not employee or not allowed(request.user, 'employees', 'change'):
            return render(request, 'office/access_denied.html', status=403)
        if employee.user_id == request.user.pk or employee.user.is_superuser:
            return HttpResponse('Собственный доступ и доступ главного администратора здесь не изменяются.', status=400)
        requested = request.POST.getlist('grant')
        valid_keys = {f'{section}.{action}' for section, _ in SECTIONS for action, _ in ACTIONS}
        if any(key not in valid_keys for key in requested):
            return HttpResponse('Неизвестное разрешение.', status=400)
        grants = {section:[action for action, _ in ACTIONS if f'{section}.{action}' in requested] for section, _ in SECTIONS}
        # An action always implies view; no silently unusable action-only grants.
        for actions in grants.values():
            if actions and 'view' not in actions: actions.insert(0, 'view')
        if not request.user.is_superuser and any(not allowed(request.user, section, action) for section, actions in grants.items() for action in actions):
            return HttpResponse('Нельзя назначить права, которых нет у вас.', status=403)
        if form.is_valid():
            with transaction.atomic():
                locked = EmployeeAccess.objects.select_for_update().select_related('user').get(pk=employee.pk)
                if locked.user.is_superuser or locked.user_id == request.user.pk:
                    return HttpResponse('Изменение этого аккаунта запрещено.', status=400)
                if locked.version != form.cleaned_data['version']:
                    form.add_error(None, 'Права изменились в другой вкладке. Обновите страницу.')
                    status = 409
                elif form.cleaned_data['enabled'] and (not locked.email_verified or not locked.user.is_active):
                    form.add_error(None, 'Сначала сотрудник должен подтвердить email, а учётная запись должна быть активна.')
                    status = 400
                else:
                    before = {'enabled':locked.enabled, 'grants':locked.grants}
                    # Retired sections stay in the audit history and may still
                    # protect legacy source files used by reconciliation.
                    visible_sections = {section for section, _ in SECTIONS}
                    locked.grants = {**{key:value for key,value in locked.grants.items() if key not in visible_sections}, **grants}
                    locked.enabled = form.cleaned_data['enabled']
                    locked.version += 1
                    locked.save(update_fields=['grants','enabled','version','updated_at'])
                    locked.user.first_name = form.cleaned_data['first_name']
                    locked.user.last_name = form.cleaned_data['last_name']
                    locked.user.save(update_fields=['first_name','last_name'])
                    # Membership supports old procurement decorators; the matrix restricts actions.
                    Membership.objects.update_or_create(user=locked.user, defaults={'role':'sales','active':locked.enabled})
                    Activity.objects.create(user=request.user, action='employee_access_changed', details={
                        'employee_id':locked.user_id, 'before':before,
                        'after':{'enabled':locked.enabled,'grants':locked.grants},
                    })
                    messages.success(request, 'Права сотрудника сохранены.')
                    return redirect(f'{request.path}?employee={employee.pk}')
        else: status = 400
    values = set(request.POST.getlist('grant')) if request.method == 'POST' else {
        f'{section}.{action}' for section, actions in (employee.grants if employee else {}).items() for action in actions
    }
    editable = bool(employee and employee.user_id != request.user.pk and not employee.user.is_superuser and allowed(request.user, 'employees','change'))
    rows = [{'key':section, 'label':label, 'cells':[
        {'key':f'{section}.{action}', 'action':action, 'label':label, 'checked':f'{section}.{action}' in values,
         'disabled':not editable or not allowed(request.user,section,action)} for action, label in ACTIONS
    ]} for section, label in SECTIONS]
    return render(request, 'office/employees.html', {
        'accounts':accounts, 'employee':employee,'form':form, 'rows':rows, 'actions':ACTIONS,
        'editable':editable, 'can_invite':can_create_employee(request.user),
    }, status=status)
