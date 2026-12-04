from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.models import User
from django.db import transaction
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.generic.edit import FormView

from apps.hrm.models import Worker
from apps.users.models import Role, UserRole
from apps.users.permissions import get_access

from .forms import FormLogin

class Login(FormView):
    template_name = 'login.html'
    form_class = FormLogin
    success_url = reverse_lazy('dashboard')

    @method_decorator(csrf_protect)
    @method_decorator(never_cache)
    def dispatch(self,request,*args,**kwargs):
        if request.user.is_authenticated:
            return HttpResponseRedirect(self.get_success_url())
        else:
            return super(Login,self).dispatch(request,*args,**kwargs)

    def form_valid(self,form):
        login(self.request,form.get_user())
        return super(Login,self).form_valid(form)

def logoutUser(request):
    logout(request)
    return HttpResponseRedirect('/accounts/login/')


def _person_name(user, worker):
    employee = getattr(worker, 'employee', None) if worker else None
    if employee is not None:
        parts = [
            employee.names or '',
            employee.paternal_last_name or '',
            employee.maternal_last_name or '',
        ]
        full = ' '.join(part for part in parts if part).strip()
        if full:
            return full
    return user.get_full_name().strip() or user.username


def user_permissions(request):
    """El administrador asigna uno o varios permisos visibles. El de desarrollador no se lista."""
    if not get_access(request.user).can_manage:
        messages.warning(request, 'Solo un administrador puede asignar permisos.')
        return redirect('dashboard')

    if request.method == 'POST':
        target = User.objects.filter(
            pk=request.POST.get('user_id'),
            is_active=True,
            is_superuser=False,
        ).exclude(user_roles__role__code='superuser').first()
        if target is None:
            messages.warning(request, 'Ese usuario no se puede modificar desde aquí.')
            return redirect('users:user_permissions')

        selected = Role.objects.filter(
            is_assignable=True,
            pk__in=request.POST.getlist('roles'),
        )
        if target.pk == request.user.pk and not selected.filter(code='admin').exists():
            if get_access(request.user).role_codes.intersection({'admin'}) and not request.user.is_superuser:
                messages.warning(request, 'No puedes quitarte el permiso de administrador.')
                return redirect('users:user_permissions')

        with transaction.atomic():
            UserRole.objects.filter(user=target, role__is_assignable=True).delete()
            UserRole.objects.bulk_create([
                UserRole(user=target, role=role) for role in selected
            ])
        if hasattr(target, '_nav_access'):
            delattr(target, '_nav_access')
        messages.success(request, 'Permisos actualizados para %s.' % target.username)
        return redirect('users:user_permissions')

    roles = list(Role.objects.filter(is_assignable=True).order_by('order', 'name'))
    users = list(
        User.objects.filter(is_active=True, is_superuser=False)
        .exclude(user_roles__role__code='superuser')
        .distinct()
        .order_by('username')
    )
    workers = {
        worker.user_id: worker
        for worker in Worker.objects.filter(user__in=users).select_related('employee').order_by('id')
    }
    assigned = {}
    for user_id, role_id in UserRole.objects.filter(
        user__in=users, role__is_assignable=True
    ).values_list('user_id', 'role_id'):
        assigned.setdefault(user_id, set()).add(role_id)

    rows = []
    for user in users:
        worker = workers.get(user.id)
        role_ids = assigned.get(user.id, set())
        rows.append({
            'user': user,
            'name': _person_name(user, worker),
            'role_ids': role_ids,
            'role_names': [role.name for role in roles if role.id in role_ids],
        })
    rows.sort(key=lambda row: (row['name'].lower(), row['user'].username.lower()))

    return render(request, 'users/user_permissions.html', {
        'rows': rows,
        'roles': roles,
    })
