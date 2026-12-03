"""A navigation-only entry point; each destination retains its own access checks."""
from django import forms
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from django.core.exceptions import ValidationError
from django.shortcuts import render, redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from procurement.permissions import workspace_role
from inventory.permissions import can_access_accounting
from procurement.staff_access import profile, allowed
from .office_accounts import throttled, login_identifier


def office_access(user):
    employee = profile(user)
    if employee is not None and not user.is_superuser:
        return user.is_active and employee.email_verified and (employee.enabled or employee.version == 0)
    return user.is_authenticated and user.is_active and (user.is_staff or user.is_superuser or workspace_role(user) is not None)


class OfficeAuthenticationForm(AuthenticationForm):
    username = forms.CharField(label='Email — логин', widget=forms.TextInput(attrs={'autocomplete':'username'}))

    def clean_username(self):
        return login_identifier(self.cleaned_data['username'])

    def confirm_login_allowed(self,user):
        super().confirm_login_allowed(user)
        employee = profile(user)
        if employee is not None and not employee.email_verified:
            raise ValidationError('Подтвердите email по ссылке из письма. При необходимости запросите письмо повторно.')
        if not office_access(user):
            raise ValidationError('Доступ к служебному кабинету не выдан. Обратитесь к администратору.',code='office_access_denied')


class OfficeLoginView(LoginView):
    template_name='office/login.html'
    authentication_form=OfficeAuthenticationForm
    next_page='/office/'
    redirect_authenticated_user=True

    def post(self, request, *args, **kwargs):
        if throttled(request,'login',request.POST.get('username',''),limit=15):
            return render(request,'office/account_form.html',{'title':'Вход','notice':'Слишком много попыток входа. Повторите через 15 минут.'},status=429)
        return super().post(request,*args,**kwargs)


@never_cache
@login_required(login_url='office_login')
def office_home(request):
    if not office_access(request.user):
        return render(request,'office/denied.html',status=403)
    employee = profile(request.user)
    if employee is not None and not request.user.is_superuser:
        destinations = [('stock','inventory:items'),('reconciliation','inventory:updates'),
                        ('profitable','procurement:dashboard'),('basket','procurement:basket'),
                        ('preparation','procurement:selection_rules'),('suppliers','procurement:supplier_price_comparison'),
                        ('kaspi','procurement:kaspi_products'),('repricing','repricer:dashboard'),('purchases','inventory:purchases'),
                        ('receipts','inventory:receipts'),('transfers','inventory:transfers'),
                        ('sales','inventory:selling'),('money','inventory:money'),('reports','inventory:reports'),
                        ('settings','inventory:data'),('employees','procurement:users')]
        for section, destination in destinations:
            if allowed(request.user,section): return redirect(destination)
        return render(request,'office/account_form.html',{'title':'Ожидается предоставление доступа','notice':'Ваш email подтверждён. Руководитель назначит доступные разделы и действия.'})
    if can_access_accounting(request.user):
        return redirect('inventory:overview')
    if workspace_role(request.user) is not None:
        return redirect(reverse('procurement:dashboard') + '?supplier=&mode=best')
    if request.user.is_staff:
        return redirect('repricer:dashboard')
    return render(request,'office/denied.html',status=403)
