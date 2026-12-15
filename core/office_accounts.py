"""Closed employee onboarding and standard Django password flows."""
import logging
from datetime import timedelta
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordResetForm, SetPasswordForm, PasswordChangeForm
from django.core.validators import MinLengthValidator
from django.contrib.auth.views import PasswordResetView, PasswordResetConfirmView, PasswordChangeView
from django.db.models import F
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods
from procurement.models import EmployeeAccess, OfficeAuthAttempt

logger = logging.getLogger(__name__)


def throttled(request, purpose, identity='', limit=6, seconds=900):
    """Shared DB counters across workers; never store raw email or IP."""
    now = timezone.now()
    bucket = int(now.timestamp()) // seconds
    for identity_value in ('ip:'+request.META.get('REMOTE_ADDR',''), 'identity:'+identity.strip().lower()):
        key = salted_hmac('office-rate', f'{purpose}:{bucket}:{identity_value}').hexdigest()
        attempt, _ = OfficeAuthAttempt.objects.get_or_create(key=key, defaults={'expires_at':now+timedelta(seconds=seconds*2)})
        OfficeAuthAttempt.objects.filter(pk=attempt.pk).update(count=F('count')+1)
        attempt.refresh_from_db(fields=['count'])
        ceiling = limit * 10 if identity_value.startswith('ip:') else limit
        if attempt.count > ceiling: return True
    OfficeAuthAttempt.objects.filter(expires_at__lt=now).delete()
    return False


def login_identifier(value):
    value = value.strip()
    if '@' not in value:
        return value
    value = value.lower()
    accounts = list(get_user_model().objects.filter(email__iexact=value).values_list('username',flat=True)[:2])
    return accounts[0] if len(accounts) == 1 else value


class EmployeePasswordMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields.get('password1', self.fields.get('new_password1'))
        field.validators.append(MinLengthValidator(8, message='Используйте пароль не короче 8 символов.'))
        field.help_text = 'Не менее 8 символов. Можно использовать длинную фразу; распространённые и полностью числовые пароли не принимаются.'


class OfficeSetPasswordForm(EmployeePasswordMixin, SetPasswordForm):
    pass


class OfficeChangePasswordForm(EmployeePasswordMixin, PasswordChangeForm):
    pass


def registration_closed(request):
    return render(request, 'office/account_form.html', {
        'title': 'Свободная регистрация закрыта',
        'notice': 'Учётные записи сотрудников создаёт только руководитель. Обратитесь к нему за персональным приглашением.',
    }, status=403)


@never_cache
@sensitive_post_parameters('password1', 'password2')
@require_http_methods(['GET', 'POST'])
def register(request):
    # Keep old URLs inert, including direct bot POSTs and bookmarked forms.
    return registration_closed(request)


@never_cache
@require_http_methods(['GET', 'POST'])
def verify_email(request, token):
    # Old self-registration tokens no longer activate unsolicited accounts.
    return registration_closed(request)


@never_cache
@require_http_methods(['GET', 'POST'])
def resend_verification(request):
    # Do not send mail for accounts left by public registration.
    return registration_closed(request)


class OfficePasswordResetForm(PasswordResetForm):
    def get_users(self, email):
        return (user for user in super().get_users(email) if
                (user.is_superuser or EmployeeAccess.objects.filter(user=user,email_verified=True,enabled=True).exists()))


class OfficePasswordResetView(PasswordResetView):
    form_class = OfficePasswordResetForm
    template_name = 'office/account_form.html'
    email_template_name = 'office/password_reset_email.txt'
    subject_template_name = 'office/password_reset_subject.txt'
    success_url = reverse_lazy('office_password_reset_done')
    extra_context = {'title':'Восстановление пароля','submit':'Отправить ссылку'}
    @method_decorator(sensitive_post_parameters())
    def post(self, request, *args, **kwargs):
        if throttled(request,'password-reset',request.POST.get('email',''),limit=4,seconds=3600):
            return HttpResponse('Слишком много запросов. Повторите позже.',status=429)
        try: return super().post(request,*args,**kwargs)
        except Exception:
            logger.warning('Office password reset delivery failed',exc_info=False)
            return render(request,'office/account_form.html',{'title':'Восстановление пароля','notice':'Отправка писем временно недоступна. Повторите позже.'},status=503)
    def form_valid(self, form):
        from urllib.parse import urlsplit
        origin = urlsplit(settings.OFFICE_PUBLIC_ORIGIN)
        form.save(use_https=origin.scheme=='https',domain_override=origin.netloc,
                  email_template_name=self.email_template_name, subject_template_name=self.subject_template_name,
                  from_email=settings.DEFAULT_FROM_EMAIL,request=self.request)
        return redirect(self.success_url)


class OfficePasswordResetConfirmView(PasswordResetConfirmView):
    form_class = OfficeSetPasswordForm
    template_name = 'office/account_form.html'
    success_url = reverse_lazy('office_password_reset_complete')
    extra_context = {'title':'Новый пароль','submit':'Сохранить пароль'}


@method_decorator(login_required(login_url=reverse_lazy('office_login')), name='dispatch')
class OfficePasswordChangeView(PasswordChangeView):
    form_class = OfficeChangePasswordForm
    login_url = reverse_lazy('office_login')
    template_name = 'office/account_form.html'
    success_url = reverse_lazy('office_password_change_done')
    extra_context = {'title':'Смена пароля','submit':'Сохранить пароль'}
