from django.contrib import admin
from .models import PayrollCalculation
from .payroll import may_read_payroll


@admin.register(PayrollCalculation)
class PayrollCalculationAdmin(admin.ModelAdmin):
    list_display = ('period', 'preliminary', 'created_at', 'created_by')
    fields = ('period', 'preliminary', 'payload', 'created_at', 'created_by', 'digest')
    readonly_fields = ('created_at', 'created_by', 'digest')

    def has_module_permission(self, request):
        return may_read_payroll(request.user)

    def has_view_permission(self, request, obj=None):
        return may_read_payroll(request.user)

    def has_add_permission(self, request):
        return may_read_payroll(request.user)

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        obj.created_by = request.user
        super().save_model(request, obj, form, change)
