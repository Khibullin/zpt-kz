"""Price-control access without granting site administration to managers."""
from functools import wraps
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from procurement.permissions import workspace_role


def can_manage_repricing(user):
    from procurement.staff_access import profile, allowed
    if not user.is_superuser and profile(user) is not None:
        return allowed(user, 'repricing')
    return bool(user.is_authenticated and user.is_active and (
        user.is_staff or (workspace_role(user)=='sales' and user.has_perm('repricer.manage_repricing'))
    ))


def repricer_access(view):
    @login_required(login_url='office_login')
    @wraps(view)
    def wrapped(request,*args,**kwargs):
        if not can_manage_repricing(request.user):
            return render(request,'procurement/access_denied.html',status=403)
        return view(request,*args,**kwargs)
    return wrapped
