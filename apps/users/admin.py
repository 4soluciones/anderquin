from django.contrib import admin

from apps.users.models import Role, UserRole


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'is_assignable', 'order')
    list_filter = ('is_assignable',)
    search_fields = ('name', 'code')
    ordering = ('order', 'name')


@admin.register(UserRole)
class UserRoleAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'assigned_at')
    list_filter = ('role',)
    search_fields = ('user__username', 'role__name')
    autocomplete_fields = ('user',)
