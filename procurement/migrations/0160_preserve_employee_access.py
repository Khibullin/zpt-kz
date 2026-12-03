from django.conf import settings
from django.db import migrations


def preserve(apps, schema_editor):
    db = schema_editor.connection.alias
    Employee = apps.get_model('procurement','EmployeeAccess')
    Membership = apps.get_model('procurement','Membership')
    Activity = apps.get_model('procurement','Activity')
    User = apps.get_model(settings.AUTH_USER_MODEL)
    # Explicit owner confirmation in this session; keep the admin username.
    owner = User.objects.using(db).filter(username='admin',is_superuser=True,is_active=True,email='').first()
    if owner:
        if User.objects.using(db).filter(email__iexact='rkhaibullin@gmail.com').exclude(pk=owner.pk).exists():
            raise RuntimeError('Owner email is already assigned; no accounts were overwritten.')
        User.objects.using(db).filter(pk=owner.pk,email='').update(email='rkhaibullin@gmail.com')
    actions = ['view','add','change','delete','export']
    buying = ['suppliers','preparation','profitable','basket','kaspi','settings']
    accounting = ['stock','reconciliation','purchases','receipts','transfers','sales','money','reports','settings']
    for member in Membership.objects.using(db).select_related('user'):
        user = member.user
        if user.is_superuser: continue
        grants = {}
        if member.role in ('sales','admin'):
            grants.update({section:list(actions) for section in buying})
        else:
            grants.update({section:['view'] for section in ['suppliers','profitable']})
            grants.update({'basket':list(actions),'settings':['view','change']})
        permission_names = set(user.user_permissions.values_list('content_type__app_label','codename'))
        group_names = set(user.groups.values_list('permissions__content_type__app_label','permissions__codename'))
        permission_names |= group_names
        if member.role == 'admin' or (member.role == 'sales' and ('inventory','manage_accounting') in permission_names):
            grants.update({section:list(actions) for section in accounting})
        if user.is_staff or ('repricer','manage_repricing') in permission_names:
            grants['repricing'] = list(actions)
        if member.role == 'admin': grants['employees'] = list(actions)
        if user.username == 'rasidhajbullin42@gmail.com' and not user.first_name and not user.last_name:
            User.objects.using(db).filter(pk=user.pk).update(first_name='Рашид',last_name='Хайбулин')
        active = member.active and user.is_active
        if user.username == 'zpt_managers':
            # Explicit owner decision: preserve records and keep shared login disabled.
            User.objects.using(db).filter(pk=user.pk).update(is_active=False)
            Membership.objects.using(db).filter(pk=member.pk).update(active=False)
            active = False
        employee, created = Employee.objects.using(db).get_or_create(user_id=user.pk, defaults={
            'email':user.email.strip().lower() or user.username,
            'email_verified':True, 'enabled':active,'grants':grants,
        })
        if created:
            Activity.objects.using(db).create(user_id=user.pk,action='employee_access_migrated',details={
                'enabled':active,'grants':grants,'source':'owner_20261203',
            })


class Migration(migrations.Migration):
    dependencies = [('procurement','0159_officeauthattempt_employeeaccess'),('inventory','0019_shared_manager_account')]
    operations = [migrations.RunPython(preserve, migrations.RunPython.noop)]
