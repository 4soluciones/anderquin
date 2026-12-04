from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import Resolver404, resolve

from apps.users.permissions import get_access, url_is_allowed


class ModuleAccessMiddleware(object):
    """Impide abrir por URL un módulo que el usuario no tiene asignado."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not self._allowed(request):
            return self._deny(request)
        return self.get_response(request)

    def _allowed(self, request):
        path = request.path_info or '/'
        if path.startswith('/static/') or path.startswith('/media/'):
            return True

        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return True

        if path.startswith('/admin'):
            return get_access(user).is_developer

        try:
            match = resolve(path)
        except Resolver404:
            return True

        return url_is_allowed(user, match.namespace, match.url_name)

    def _deny(self, request):
        is_ajax = request.META.get('HTTP_X_REQUESTED_WITH') == 'XMLHttpRequest'
        accepts_json = 'application/json' in request.META.get('HTTP_ACCEPT', '')
        if is_ajax or accepts_json:
            return JsonResponse(
                {'detail': 'No tiene permiso para acceder a este módulo.'},
                status=403,
            )
        messages.warning(request, 'No tiene permiso para acceder a ese módulo.')
        return redirect('dashboard')
