from django.urls import path
from django.views.generic import RedirectView
from . import comparison_views
from . import update_views, evidence_views
from core.interface_rules import reconciliation_rules, salary_rules
from .payroll_views import rashid_salary, salary_source
from . import purchasing
from . import supplier_statements
from . import views, document_views, matching_views, tools_views
from . import workspace_views as workspace
app_name = 'inventory'
urlpatterns = [
    path('rashid-salary/', rashid_salary, name='rashid_salary'),
    path('rashid-salary/source/<int:pk>/', salary_source, name='salary_source'),
    path('rashid-salary/rules/', salary_rules, name='rashid_salary_rules'),
    path('warehouses/new/', workspace.warehouse_new, name='warehouse_new'),
    path('updates/groups/confirm/',evidence_views.review_group,name='kaspi_group_review'),
    path('updates/template/<str:kind>/',evidence_views.evidence_template,name='evidence_template'),
    path('updates/rules/', reconciliation_rules, name='updates_rules'),
    path('updates/', update_views.updates, name='updates'),
    path('updates/original/<int:pk>/delete/', update_views.delete_original, name='delete_original'),
    path('comparison/', RedirectView.as_view(pattern_name='inventory:updates', permanent=False), name='comparison'),
    path('search/', workspace.search, name='search'),
    path('archive-transfer/', workspace.archive_transfer, name='archive_transfer'),
    path('balances-at/', workspace.balances_at, name='balances_at'),
    path('restore-order/', workspace.restore_order, name='restore_order'),
    path('receipts/', workspace.receipts_redirect, name='receipts'),
    path('transfers/', workspace.journal, {'kind':'transfer'}, name='transfers'),
    path('journal/', workspace.journal, name='journal'),
    path('goods/new/<str:kind>/', workspace.new_document, name='goods_new'),
    path('goods/<int:pk>/', workspace.goods_detail, name='goods_detail'),
    path('goods/<int:pk>/edit/', workspace.edit_goods, name='goods_edit'),
    path('attachments/<int:pk>/', workspace.attachment, name='attachment'),
    path('items/<int:pk>/', workspace.item_detail, name='item_detail'),
    path('reports/', workspace.hub, {'section':'reports'}, name='reports'),
    path('data/', workspace.hub, {'section':'data'}, name='data'),
    path('money/', workspace.hub, {'section':'money'}, name='money'),
    path('selling/', workspace.hub, {'section':'sales'}, name='selling'),
    path('batches/<int:pk>/file/', workspace.batch_file, name='batch_file'),
    path('sales/<int:pk>/link/', workspace.sale_link, name='sale_link'),
    path('purchases/',purchasing.purchases,name='purchases'),
    path('purchases/statements/<int:pk>/file/',supplier_statements.statement_file,name='supplier_statement_file'),
    path('purchases/<int:pk>/',purchasing.purchase_register_detail,name='purchase_register_detail'),
    path('purchases/<int:pk>/action/<str:action>/',purchasing.purchase_action,name='purchase_action'),
    path('purchases/<int:pk>/listing/<int:line>/',purchasing.listing,name='purchase_listing'),
    path('cash/check/',tools_views.bank_check,name='bank_check'),
    path('documents/<int:pk>/amounts/',tools_views.financial_details,name='financial_details'),
    path('edit/<str:kind>/<int:pk>/',tools_views.edit,name='edit'),
    path('documents/<int:pk>/cancel/',tools_views.cancel_document,name='cancel_document'),
    path('cash/transfer/',tools_views.transfer_money,name='transfer_money'),
    path('cash/<int:pk>/cancel/',tools_views.cancel_cash,name='cancel_cash'),
    path('openings/',tools_views.prepare_openings,name='prepare_openings'),
    path('settlements/',tools_views.settlements,name='settlements'),
    path('results/',tools_views.operating_report,name='operating_report'),
    path('reconciliation/',matching_views.reconciliation,name='reconciliation'),
    path('reconciliation/prepare/',matching_views.prepare,name='prepare_items'),
    path('reconciliation/confirm/',matching_views.confirm,name='confirm_mapping'),
    path('costs/',document_views.cost_report,name='cost_report'),
    path('items/',document_views.items,name='items'),
    path('documents/',document_views.documents,name='documents'),
    path('documents/<int:pk>/action/',document_views.document_action,name='document_action'),
    path('cash/',document_views.cash,name='cash'),
    path('new/<str:kind>/',document_views.create,name='create'),
path('',workspace.overview,name='overview'),path('stock/',views.dashboard,{'section':'stock'},name='stock'),path('sales/',views.dashboard,{'section':'sales'},name='sales'),path('finance/',views.dashboard,{'section':'finance'},name='finance'),path('upload/',views.upload,name='upload')]
