"""One office permission policy, enforced before views including direct URLs."""
from django.core.exceptions import ValidationError
from django.shortcuts import render
from .models import EmployeeAccess

ACTIONS = (('view', 'Просмотр'), ('add', 'Добавление / загрузка'), ('change', 'Изменение'), ('delete', 'Удаление'), ('export', 'Excel / скачивание'))
SECTIONS = (
    ('stock', 'Товары и остатки'), ('suppliers', 'Прайсы Omega'),
    ('preparation', 'Подготовка товаров к закупке'), ('profitable', 'Выгодные к закупке'),
    ('basket', 'Список закупки'), ('kaspi', 'Товары для Kaspi'), ('repricing', 'Репрайсинг'),
    ('reconciliation', 'Сверка остатков'), ('purchases', 'Закупки и поступления: заказы'),
    ('receipts', 'Закупки и поступления: приёмка и документы'), ('transfers', 'Перемещения'),
    ('reports', 'Сводка и отчёты'), ('settings', 'Параметры расчёта выгодности'),
    ('money', 'Сверка остатков: финансовые источники'),
    ('employees', 'Сотрудники и права'),
)
KIND_SECTION = {'receipt':'receipts', 'transfer':'transfers', 'sale':'sales', 'return':'sales',
                'opening':'stock', 'adjustment':'stock', 'writeoff':'stock', 'supplier_return':'purchases'}


def permitted_kinds(user, action='view'):
    from inventory.retired_sections import RETIRED_KINDS
    if user.is_superuser or profile(user) is None:
        return [kind for kind in KIND_SECTION if kind not in RETIRED_KINDS]
    return [kind for kind, section in KIND_SECTION.items() if kind not in RETIRED_KINDS and allowed(user, section, action)]


ACCOUNTING = {'stock', 'reconciliation', 'purchases', 'receipts', 'transfers', 'sales', 'money', 'reports', 'settings'}


def profile(user):
    if not user.is_authenticated:
        return None
    if not hasattr(user, '_office_access_profile'):
        user._office_access_profile = EmployeeAccess.objects.filter(user=user).first()
    return user._office_access_profile


def allowed(user, section, action='view'):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    employee = profile(user)
    if employee is not None:
        return bool(employee.email_verified and employee.enabled and
                    'view' in employee.grants.get(section, []) and
                    action in employee.grants.get(section, []))
    # Compatibility for existing non-employee staff. New employees never gain staff.
    from .permissions import workspace_role
    legacy_admin = workspace_role(user) == 'admin'
    if section == 'employees':
        return legacy_admin
    return bool(legacy_admin or user.is_staff)


def can_create_employee(user):
    """Employee-add grants alone do not make a delegated employee a leader."""
    from .permissions import workspace_role
    return workspace_role(user) == 'admin' and allowed(user, 'employees', 'add')


def requirements(request, kwargs):
    """Explicit route inventory; an unclassified route is denied for managed staff."""
    match = request.resolver_match
    ns, name = match.namespace, match.url_name
    action = 'view' if request.method in ('GET', 'HEAD', 'OPTIONS') else 'change'
    section = None
    if ns == 'repricer':
        section = 'repricing' if name in {'work_report','dashboard','guide_rules','rules','apify_export','apify_output','apify_clear','apify_diagnostics','apify_api','apify_attach','apify_start','apify_step','product','save_price','save_prices','export','prepare_prices','upload_kaspi','manual_start','manual_step','manual_pause','manual_resume'} else None
        if name in {'export', 'apify_export', 'apify_diagnostics'}: action = 'export'
        elif name in {'upload_kaspi', 'apify_output'}: action = 'add'
        elif name == 'apify_clear': action = 'delete'
        elif name == 'prepare_prices' and request.method == 'POST' and request.POST.get('action','download') == 'download':
            return [('repricing','view'),('repricing','change'),('repricing','export')]
        elif name == 'work_report' and request.method == 'POST': action = 'change'
        elif name in {'manual_start','manual_step','manual_pause','manual_resume','apify_start','apify_step','apify_attach','prepare_prices','save_price','save_prices'}: action = 'change'
    elif ns == 'procurement':
        if name in {'users', 'invite_manager'}:
            section = 'employees'
            if name == 'invite_manager': action = 'add'
        elif name in {'supplier_detail','supplier_price_comparison','upload','kaspi_data'}:
            section = 'suppliers'
            if name in {'upload','kaspi_data'}: action = 'add'
            if name == 'supplier_price_comparison':
                if request.method == 'POST': action = 'add'
                elif request.GET.get('export') == '1' or request.GET.get('download'): action = 'export'
        elif name in {'selection_rules','omega_selection_rules_help','selection_excel','selection_apify_json','product_processing','monitoring_checkpoint','monitoring_checkpoint_success'}:
            section = 'preparation'
            if name in {'selection_excel','selection_apify_json'}: action = 'export'
            if name == 'monitoring_checkpoint': action = 'add'
        elif name in {'basket','basket_excel','select','select_many','remove','remove_selected','purchase_confirm','purchase_detail','purchase_excel','purchase_document','export','purchase_receive'}:
            section = 'basket'
            if name in {'basket_excel','purchase_excel','purchase_document','export'}: action = 'export'
            elif name in {'select','select_many','purchase_confirm'}: action = 'add'
            elif name in {'remove','remove_selected'}: action = 'delete'
            elif name == 'purchase_receive': section, action = 'receipts', 'add'
            elif name == 'purchase_detail' and request.POST.get('status') == 'cancelled': action = 'delete'
            if name in {'purchase_detail', 'purchase_excel', 'purchase_document'} and not allowed(request.user, 'basket', action):
                section = 'purchases'
        elif name in {'kaspi_products','kaspi_card_pricing','retail','retail_excel','draft','price_updates','price_update_retry_kaspi','price_review_queue','price_update_advance'}:
            section = 'kaspi'
            if name in {'retail_excel','price_review_queue'}: action = 'export'
        elif name == 'settings': section = 'settings'
        elif name in {'dashboard_rules','presence_detail','dashboard','detail','favorite','verify','refresh_shared_fitments','apify_review','comparison_first_ten','comparison_next_fifty','comparison_run_one','comparison','comparison_paste_screenshot','comparison_manage_screenshot','comparison_recognize_screenshots','comparison_confirm_screenshots','comparison_review_identity','eep_comparison'}:
            section = 'profitable'
            if name == 'dashboard' and request.GET.get('mode') not in (None, '', 'best'): section = 'suppliers'
            if name == 'comparison_paste_screenshot': action = 'add'
            if name == 'comparison_manage_screenshot' and request.POST.get('action') == 'delete': action = 'delete'
    elif ns == 'inventory':
        groups = {
            'stock': {'items','item_detail','stock','balances_at','search','prepare_openings'},
            'reconciliation': {'updates_rules','updates','comparison','reconciliation','prepare_items','confirm_mapping','delete_original','kaspi_group_review','evidence_template'},
            'purchases': {'purchases','purchase_register_detail','purchase_action','purchase_listing','restore_order','supplier_statement_file'},
            'receipts': {'receipts','documents','document_action','goods_new','goods_detail','goods_edit','journal','attachment','edit','cancel_document'},
            'transfers': {'transfers','archive_transfer','warehouse_new'},
            'sales': {'selling','sales','finance','sale_link'},
            'money': {'money','cash','transfer_money','cancel_cash','settlements','bank_check','financial_details'},
            'reports': {'overview','reports','operating_report','cost_report'},
            'settings': {'data','batch_file','upload'},
        }
        for key, names in groups.items():
            if name in names: section = key; break
        if name == 'purchases' and request.GET.get('tab') == 'receipts': section = 'receipts'
        if name == 'items' and request.GET.get('compare') == '1': section = 'reconciliation'
        if name in {'goods_new','create','edit'}:
            kind = kwargs.get('kind')
            section = {'transfer':'transfers','sale':'sales','return':'sales','cash':'money','account':'money','item':'stock','alias':'reconciliation','receipt':'receipts'}.get(kind, section)
        if name == 'create' and kwargs.get('kind') == 'document': section = KIND_SECTION.get(request.POST.get('kind'), 'receipts')
        if name == 'create' and section is None: section = 'settings'
        if name in {'goods_new','create','restore_order','upload','prepare_items','archive_transfer','prepare_openings','warehouse_new'}: action = 'add'
        if name == 'upload':
            kind = request.POST.get('kind', request.GET.get('kind'))
            section = 'money' if kind == 'sales' else 'reconciliation'
        if name in {'delete_original','cancel_document','cancel_cash'}: action = 'delete'
        if name == 'goods_detail' and request.method == 'POST':
            action = {'attach':'add','cancel':'delete'}.get(request.POST.get('action'), 'change')
        if name == 'purchase_action':
            verb = kwargs.get('action')
            if verb in {'delete','remove','restore'}: action = 'delete'
            if verb == 'payment': section = 'money'
        if name in {'attachment','batch_file','supplier_statement_file'}: action = 'export'
    extra = []
    if ns == 'inventory':
        from inventory.models import GoodsDocument, StockDocument, ImportBatch, DocumentAttachment, ImportPreview
        kind = None
        if name in {'goods_detail','goods_edit'}:
            kind = GoodsDocument.objects.filter(pk=kwargs.get('pk')).values_list('kind',flat=True).first()
        elif name in {'document_action','cancel_document','edit'} and kwargs.get('kind') not in {'cash','account','item'}:
            kind = StockDocument.objects.filter(pk=kwargs.get('pk')).values_list('kind',flat=True).first()
        elif name == 'attachment':
            kind = DocumentAttachment.objects.filter(pk=kwargs.get('pk')).values_list('document__kind',flat=True).first()
        if kind:
            section = KIND_SECTION.get(kind, section)
        if name == 'edit' and kwargs.get('kind') == 'document' and request.method == 'POST':
            target_section = KIND_SECTION.get(request.POST.get('kind'))
            if target_section: extra.extend([(target_section,'view'),(target_section,'change')])
        if name in {'batch_file','delete_original'}:
            kind = ImportBatch.objects.filter(pk=kwargs.get('pk')).values_list('kind',flat=True).first()
            section = 'money' if kind == 'sales' else 'reconciliation'
        if name == 'updates':
            if request.method == 'POST' and request.POST.get('action') == 'baseline':
                extra.append(('money','view'))
            is_sales = request.GET.get('section') == 'sales' or 'sales' in request.GET.getlist('source')
            if is_sales or 'sales_file' in request.FILES: extra.append(('money','view'))
            if request.method == 'POST':
                action = 'add'
                if request.POST.get('action') in {'stock_review','stock_confirm'}:
                    action = 'change'
                    extra.append(('stock','change'))
                    if request.POST.get('sales'): extra.append(('money','view'))
                if 'sales_file' in request.FILES: extra.append(('money','add'))
                preview_id = request.POST.get('preview_id') or request.GET.get('preview')
                if preview_id:
                    try:
                        has_sales = ImportPreview.objects.filter(pk=preview_id,user=request.user,files__kind='sales').exists()
                    except (ValueError, ValidationError):
                        has_sales = False
                    if has_sales: extra.extend([('money','view'),('money','add')])
            if request.method == 'GET' and request.GET.get('preview'):
                try:
                    if ImportPreview.objects.filter(pk=request.GET['preview'],user=request.user,files__kind='sales').exists(): extra.append(('money','view'))
                except (ValueError, ValidationError): pass
        if name in {'overview','reports','operating_report'}: extra.append(('money','view'))
        if name == 'purchase_action' and request.POST.get('delivery_stage') == 'cancelled': action = 'delete'
    if ns == 'procurement':
        if name == 'selection_rules' and request.method == 'POST':
            if request.FILES or request.POST.get('action') in {'upload','import','begin_apify_chunk_upload','append_apify_chunk_upload','import_apify','process_apify_batch'}: action = 'add'
            if request.POST.get('apify_generate'): extra.append(('preparation','export'))
        if name == 'kaspi_products':
            if request.GET.get('download_photo'): action = 'export'
            if request.POST.get('action') in {'remove_photo','delete_photo'}: action = 'delete'
        if name == 'comparison_manage_screenshot' and request.POST.get('action') in {'remove','delete'}: action = 'delete'
    if request.GET.get('export') or request.GET.get('download'):
        if request.method in ('GET', 'HEAD'):
            action = 'export'
        else:
            extra.append((section, 'export'))
    if ns == 'inventory' and name in {'documents','journal'}:
        kind = request.GET.get('kind') or kwargs.get('kind')
        section = KIND_SECTION.get(kind, section)
    if request.FILES and action == 'change':
        return [(section, 'view'), (section, 'change'), (section, 'add')] + extra
    return [(section, 'view'), (section, action)] + extra


class OfficePermissionMiddleware:
    def __init__(self, get_response): self.get_response = get_response
    def __call__(self, request): return self.get_response(request)
    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        from inventory.retired_sections import retired_request, removed_response
        if retired_request(request, view_kwargs):
            return removed_response()
        if match.namespace not in {'inventory','procurement','repricer'}:
            return None
        if match.namespace == 'procurement' and match.url_name in {'login','logout','accept_invitation','activate_invitation','kaspi_price_feed','kaspi_shared_image'}:
            return None
        if not request.user.is_authenticated or request.user.is_superuser:
            return None
        employee = profile(request.user)
        if employee is None:
            return None  # Legacy authorization remains in the destination's decorator.
        if not all(section and allowed(request.user, section, action) for section, action in requirements(request, view_kwargs)):
            return render(request, 'office/access_denied.html', status=403)
