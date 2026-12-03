"""Email registration, ownership verification and standard Django password flows."""
import logging
from datetime import timedelta
from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm, PasswordResetForm, SetPasswordForm, PasswordChangeForm
from django.core.validators import MinLengthValidator
from django.contrib.auth.views import PasswordResetView, PasswordResetConfirmView, PasswordChangeView
from django.core import signing
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods
from procurement.models import EmployeeAccess, OfficeAuthAttempt, Activity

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


class RegistrationForm(EmployeePasswordMixin, UserCreationForm):
    email = forms.EmailField(label='Email — логин', max_length=150)
    first_name = forms.CharField(label='Имя', max_length=150)
    last_name = forms.CharField(label='Фамилия', max_length=150)
    class Meta:
        model = get_user_model()
        fields = ('first_name','last_name','email','password1','password2')
    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if get_user_model().objects.filter(Q(username__iexact=email)|Q(email__iexact=email)).exists() or EmployeeAccess.objects.filter(email=email).exists():
            raise forms.ValidationError('Адрес уже используется. Войдите или воспользуйтесь восстановлением пароля.')
        return email
    def clean(self):
        self.instance.username = self.cleaned_data.get('email','')
        return super().clean()


class EmailForm(forms.Form):
    email = forms.EmailField(label='Email', max_length=150)


def send_verification(employee):
    token = signing.dumps({'id':employee.pk, 'nonce':str(employee.verification_nonce)}, salt='office-email')
    url = settings.OFFICE_PUBLIC_ORIGIN + reverse('office_verify_email', args=[token])
    send_mail('Подтвердите email для ZPT.KZ',
              'Для подтверждения email перейдите по ссылке (действует 24 часа):\n'+url+
              '\n\nПосле подтверждения руководитель назначит права доступа.',
              settings.DEFAULT_FROM_EMAIL, [employee.email], fail_silently=False)


@never_cache
@sensitive_post_parameters('password1','password2')
@require_http_methods(['GET','POST'])
def register(request):
    form = RegistrationForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST':
        if throttled(request,'register',request.POST.get('email',''),limit=5,seconds=3600):
            return render(request,'office/account_form.html',{'title':'Регистрация','notice':'Слишком много попыток. Повторите позже.'},status=429)
        if form.is_valid():
            try:
                with transaction.atomic():
                    user = form.save(commit=False)
                    user.username = user.email = form.cleaned_data['email']
                    user.is_staff = user.is_superuser = False
                    user.save()
                    employee = EmployeeAccess.objects.create(user=user,email=user.email)
                    Activity.objects.create(user=user,action='employee_registered',details={})
            except IntegrityError:
                form.add_error('email','Адрес уже используется. Войдите или восстановите пароль.')
            else:
                try: send_verification(employee)
                except Exception:
                    logger.warning('Office verification delivery failed', exc_info=False)
                    return render(request,'office/account_form.html',{'title':'Аккаунт создан','notice':'Письмо сейчас не удалось отправить. Запросите подтверждение email повторно.','resend':True},status=503)
                return render(request,'office/account_form.html',{'title':'Подтвердите email','notice':'Письмо со ссылкой отправлено на вашу почту. После подтверждения руководитель назначит права доступа.','resend':True})
    return render(request,'office/account_form.html',{'title':'Регистрация сотрудника','form':form,'submit':'Зарегистрироваться'})


@never_cache
@require_http_methods(['GET','POST'])
def verify_email(request, token):
    try:
        data = signing.loads(token, salt='office-email', max_age=86400)
        employee = EmployeeAccess.objects.get(pk=data['id'],verification_nonce=data['nonce'],email_verified=False,user__is_active=True)
    except (signing.BadSignature,EmployeeAccess.DoesNotExist,ValueError,KeyError):
        return render(request,'office/account_form.html',{'title':'Ссылка недействительна','notice':'Ссылка истекла или уже использована. Запросите подтверждение повторно.','resend':True},status=400)
    if request.method == 'POST':
        with transaction.atomic():
            updated = EmployeeAccess.objects.filter(pk=employee.pk,email_verified=False,verification_nonce=data['nonce']).update(email_verified=True)
            if updated: Activity.objects.create(user=employee.user,action='employee_email_verified',details={})
        return render(request,'office/account_form.html',{'title':'Email подтверждён','notice':'Теперь можно войти. Рабочие разделы станут доступны после назначения прав руководителем.'})
    return render(request,'office/account_form.html',{'title':'Подтвердите email','notice':employee.email,'submit':'Подтвердить email','confirmation':True})


@never_cache
@require_http_methods(['GET','POST'])
def resend_verification(request):
    form = EmailForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        email = form.cleaned_data['email'].lower()
        if throttled(request,'verification',email,limit=4,seconds=3600):
            return HttpResponse('Слишком много запросов. Повторите позже.',status=429)
        employee = EmployeeAccess.objects.filter(email=email,email_verified=False,user__is_active=True).first()
        try:
            if employee: send_verification(employee)
        except Exception:
            logger.warning('Office verification delivery failed',exc_info=False)
            return render(request,'office/account_form.html',{'title':'Подтверждение email','notice':'Отправка писем временно недоступна. Повторите позже.','resend':True},status=503)
        return render(request,'office/account_form.html',{'title':'Проверьте почту','notice':'Если адрес ожидает подтверждения, письмо отправлено.'})
    return render(request,'office/account_form.html',{'title':'Повторить подтверждение email','form':form,'submit':'Отправить ссылку'})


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
