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
        if not hasattr(request, '_office_basket_count'):
            request._office_basket_count = Selection.objects.filter(user=request.user, offer__supplier__name__in=ACTIVE_SUPPLIER_NAMES).count()
        count = request._office_basket_count
    from .staff_access import allowed
    from django.urls import reverse
    menu = [
        ('suppliers','Прайсы Omega','procurement:supplier_price_comparison'),
        ('profitable','Выгодные к закупке','procurement:dashboard'),
        ('basket','Список закупки','procurement:basket'),
        ('purchases','Закупки и поступления','inventory:purchases'),
        ('transfers','Перемещения','inventory:transfers'),
        ('stock','Товары и остатки','inventory:items'),
        ('reconciliation','Сверка остатков','inventory:updates'),
        ('kaspi','Товары для Kaspi','procurement:kaspi_products'),
        ('repricing','Репрайсинг','repricer:dashboard'),
        ('salary','Зарплата Рашида','inventory:rashid_salary'),
        ('employees','Сотрудники и права','procurement:users'),
    ]
    # Existing users without a matrix keep the original navigation predicates.
    from .staff_access import profile
    employee = profile(request.user)
    links = []
    for section, label, name in menu:
        visible = allowed(request.user,section)
        if section == 'purchases': visible = visible or allowed(request.user, 'receipts')
        if employee is None and not request.user.is_superuser:
            if section == 'employees': visible = role == 'admin'
            elif name.startswith('inventory:'): visible = accounting
            elif section == 'repricing': visible = bool(request.user.is_authenticated and request.user.is_staff)
            else: visible = role is not None
        if section == 'salary':
            from inventory.payroll import may_read_payroll
            visible = may_read_payroll(request.user)
        if visible:
            url = reverse(name) + ('?supplier=&mode=best' if section == 'profitable' else '')
            if section == 'purchases' and employee is not None and not allowed(request.user, 'purchases'):
                url += '?tab=receipts'
            current = bool(match and getattr(match, 'view_name', '')==name)
            if section == 'purchases' and match:
                current = current or (match.namespace == 'inventory' and match.url_name in {'receipts','purchase_register_detail','goods_new','goods_detail','goods_edit','purchase_action'}) or (match.namespace == 'procurement' and match.url_name in {'purchase_detail','purchase_receive'})
            links.append({'section':section,'label':label,'url':url,'current':current})
    return {'office_links':links, 'can_access_procurement': role is not None,
            'can_access_accounting': accounting,
            'agparts_role': role,
            'agparts_can_manage': role in ('sales', 'admin'),
            'agparts_basket_count': count,
            'office_can_view_orders': accounting and (employee is None or allowed(request.user, 'purchases')),
            'office_can_view_receipts': accounting and (employee is None or allowed(request.user, 'receipts')),
            'office_can_add_receipts': accounting and (employee is None or allowed(request.user, 'receipts', 'add')),
            'office_can_configure_profit': (role is not None if employee is None else allowed(request.user, 'settings'))}
