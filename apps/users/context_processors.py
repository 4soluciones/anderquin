from apps.users.permissions import get_access


def navigation_permissions(request):
    """Expone en las plantillas qué módulos puede ver el usuario."""
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return {
            'can_see': {},
            'can_manage_permissions': False,
            'has_module_access': False,
            'user_permission_names': [],
        }

    access = get_access(user)
    return {
        'can_see': {module: True for module in access.modules},
        'can_manage_permissions': access.can_manage,
        'has_module_access': bool(access.modules),
        'user_permission_names': access.role_names,
    }
