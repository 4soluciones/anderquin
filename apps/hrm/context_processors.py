"""
Context processor para exponer la sucursal actual del usuario y la lista de sucursales
disponibles en todas las plantillas.
"""
from .models import Worker, Subsidiary, Establishment


def user_subsidiary(request):
    """Añade current_subsidiary, current_worker y subsidiary_set al contexto."""
    context = {
        'current_subsidiary': None,
        'current_worker': None,
        'subsidiary_set': [],
        'is_travel_driver': False,
    }
    if request.user.is_authenticated:
        try:
            worker = Worker.objects.filter(user=request.user).select_related('employee_category').order_by('-id').first()
            if worker:
                context['current_worker'] = worker
                establishment = Establishment.objects.filter(worker=worker).select_related('subsidiary').last()
                if establishment and establishment.subsidiary:
                    context['current_subsidiary'] = establishment.subsidiary
            context['is_travel_driver'] = Worker.objects.filter(
                user=request.user, employee_category__is_driver=True
            ).exists()
        except (Worker.DoesNotExist, AttributeError):
            pass
        if request.user.is_authenticated and not context.get('is_travel_driver'):
            try:
                from apps.accounting.models import DriverAdvance
                context['is_travel_driver'] = DriverAdvance.objects.filter(
                    worker__user=request.user, status__in=['A', 'R']
                ).exists()
            except Exception:
                context['is_travel_driver'] = False
        context['subsidiary_set'] = Subsidiary.objects.filter(is_address=False).order_by('id', 'serial')
    return context
