from .models import Membership


def workspace_role(user):
    if not user.is_authenticated or not user.is_active:
        return None
    if user.is_superuser:
        return Membership.Role.ADMIN
    return Membership.objects.filter(user=user, active=True).values_list('role', flat=True).first()


def navigation_access(request):
    from inventory.permissions import can_access_accounting
    role = workspace_role(request.user)
    accounting = can_access_accounting(request.user)
    count = None
    match = getattr(request, 'resolver_match', None)
    if role is not None and match and (match.namespace in ('inventory', 'procurement', 'repricer') or match.url_name == 'office_home'):
        from .models import Selection
        from .suppliers import ACTIVE_SUPPLIER_NAMES
        count = Selection.objects.filter(user=request.user, offer__supplier__name__in=ACTIVE_SUPPLIER_NAMES).count()
    from .staff_access import allowed
    from django.urls import reverse
    menu = [
        ('reports','Сводка','inventory:overview'),
        ('suppliers','Поставщики и прайсы','procurement:supplier_price_comparison'),
        ('profitable','Выгодные к закупке','procurement:dashboard'),
        ('basket','Список закупки','procurement:basket'),
        ('preparation','Подготовка товаров к закупке','procurement:selection_rules'),
        ('purchases','Учёт закупок','inventory:purchases'),
        ('receipts','Поступления','inventory:receipts'),
        ('transfers','Перемещения','inventory:transfers'),
        ('stock','Товары и остатки','inventory:items'),
        ('reconciliation','Сверка остатков','inventory:updates'),
        ('sales','Продажи и возвраты','inventory:selling'),
        ('money','Деньги и расчёты','inventory:money'),
        ('kaspi','Товары для Kaspi','procurement:kaspi_products'),
        ('repricing','Контроль цен Kaspi','repricer:dashboard'),
        ('settings','Данные и настройки','inventory:data'),
        ('employees','Сотрудники и права','procurement:users'),
    ]
    # Existing users without a matrix keep the original navigation predicates.
    from .staff_access import profile
    employee = profile(request.user)
    links = []
    for section, label, name in menu:
        visible = allowed(request.user,section)
        if employee is None and not request.user.is_superuser:
            if section == 'employees': visible = role == 'admin'
            elif name.startswith('inventory:'): visible = accounting
            elif section == 'repricing': visible = bool(request.user.is_authenticated and request.user.is_staff)
            else: visible = role is not None
        if visible:
            url = reverse(name) + ('?supplier=&mode=best' if section == 'profitable' else '')
            links.append({'section':section,'label':label,'url':url,'current':bool(match and getattr(match, 'view_name', '')==name)})
    return {'office_links':links, 'can_access_procurement': role is not None,
            'can_access_accounting': accounting,
            'agparts_role': role,
            'agparts_can_manage': role in ('sales', 'admin'),
            'agparts_basket_count': count}
