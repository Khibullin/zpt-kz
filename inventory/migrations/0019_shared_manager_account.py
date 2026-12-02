"""Owner-authorized shared manager login; password is set privately after creation."""
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import migrations

USERNAME='zpt_managers'
SOURCE='owner_shared_manager_20261202'


def create_shared_manager(apps,schema_editor):
    db=schema_editor.connection.alias
    User=apps.get_model(settings.AUTH_USER_MODEL)
    Activity=apps.get_model('procurement','Activity')
    existing=User.objects.using(db).filter(username=USERNAME).first()
    if existing:
        if Activity.objects.using(db).filter(user_id=existing.pk,action=SOURCE).exists():return
        raise RuntimeError('Shared manager username already exists; existing account was not changed.')
    owner=User.objects.using(db).filter(username='admin',is_active=True,is_superuser=True).first()
    if not owner:raise RuntimeError('Expected owner account not found; shared manager was not created.')
    # An unusable password prevents sign-in until the owner sets a password privately.
    user=User.objects.using(db).create(username=USERNAME,first_name='Общий доступ менеджеров',
        is_active=True,is_staff=False,is_superuser=False,password=make_password(None))
    apps.get_model('procurement','Membership').objects.using(db).create(user_id=user.pk,role='sales',active=True)
    ContentType=apps.get_model('contenttypes','ContentType')
    Permission=apps.get_model('auth','Permission')
    for app,model,code,name in [
        ('inventory','stockdocument','manage_accounting','Работа в учёте товаров и денег в качестве менеджера'),
        ('repricer','productkaspilisting','manage_repricing','Работа с контролем цен Kaspi'),
    ]:
        content_type,_=ContentType.objects.using(db).get_or_create(app_label=app,model=model)
        permission,_=Permission.objects.using(db).get_or_create(content_type=content_type,codename=code,defaults={'name':name})
        user.user_permissions.add(permission)
    Preferences=apps.get_model('procurement','Preferences')
    source=Preferences.objects.using(db).filter(user_id=owner.pk).first()
    Preferences.objects.using(db).create(user_id=user.pk,
        commission=source.commission if source else None,expenses=source.expenses if source else None)
    Activity.objects.using(db).create(user_id=user.pk,action=SOURCE,
        details={'authorized_by':owner.pk,'role':'sales','password_setup_required':True})


def deactivate_shared_manager(apps,schema_editor):
    db=schema_editor.connection.alias
    User=apps.get_model(settings.AUTH_USER_MODEL)
    Activity=apps.get_model('procurement','Activity')
    ids=Activity.objects.using(db).filter(action=SOURCE).values_list('user_id',flat=True)
    User.objects.using(db).filter(username=USERNAME,pk__in=ids).update(is_active=False)


class Migration(migrations.Migration):
    dependencies=[('inventory','0018_post_omega_second_purchase'),
                  ('procurement','0158_activity_history_metadata'),('repricer','0016_kaspiactivesourcefile'),
                  migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations=[migrations.RunPython(create_shared_manager,deactivate_shared_manager)]
