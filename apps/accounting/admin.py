from django.contrib import admin

from .models import DriverAdvance, DriverExpense, TravelExpenseType


class TravelExpenseTypeAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'icon', 'order', 'is_active')
    list_editable = ('order', 'is_active')


class DriverExpenseInline(admin.TabularInline):
    model = DriverExpense
    extra = 0


class DriverAdvanceAdmin(admin.ModelAdmin):
    list_display = ('id', 'worker', 'assignment_date', 'amount', 'status', 'cash')
    list_filter = ('status', 'assignment_date')
    inlines = [DriverExpenseInline]


admin.site.register(TravelExpenseType, TravelExpenseTypeAdmin)
admin.site.register(DriverAdvance, DriverAdvanceAdmin)
