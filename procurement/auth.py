from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render

from .permissions import workspace_role


class WorkspaceAuthenticationForm(AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].label = 'Логин или email'

    def clean(self):
        from core.office_accounts import throttled
        if self.is_bound and self.request and throttled(self.request, 'login', self.data.get('username',''), limit=15):
            raise ValidationError('Слишком много попыток входа. Повторите через 15 минут.')
        return super().clean()

    def clean_username(self):
        from core.office_accounts import login_identifier
        return login_identifier(self.cleaned_data['username'])

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if workspace_role(user) is None:
            raise ValidationError('Доступ к кабинету закупок не выдан. Обратитесь к администратору ZPT.KZ.', code='workspace_access_denied')


class WorkspaceLoginView(LoginView):
    template_name = 'procurement/login.html'
    authentication_form = WorkspaceAuthenticationForm
    next_page = '/office/'

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            if workspace_role(request.user) is None:
                return render(request, 'procurement/access_denied.html', status=403)
            return redirect(self.get_success_url())
        return super().dispatch(request, *args, **kwargs)
