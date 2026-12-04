from django.contrib.auth.models import User
from django.db import models


class Role(models.Model):
    """Permiso de negocio. Un usuario puede tener varios y sus módulos se suman."""

    code = models.CharField('Código', max_length=30, unique=True)
    name = models.CharField('Nombre', max_length=80)
    description = models.CharField('Descripción', max_length=255, blank=True)
    is_assignable = models.BooleanField(
        'Se asigna desde Configuración',
        default=True,
        help_text='El permiso de desarrollador permanece oculto en la pantalla de configuración.',
    )
    order = models.PositiveSmallIntegerField('Orden', default=0)

    class Meta:
        verbose_name = 'Permiso'
        verbose_name_plural = 'Permisos'
        ordering = ['order', 'name']

    def __str__(self):
        return self.name


class UserRole(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='user_roles', verbose_name='Usuario')
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name='user_roles', verbose_name='Permiso')
    assigned_at = models.DateTimeField('Asignado el', auto_now_add=True)

    class Meta:
        verbose_name = 'Permiso de usuario'
        verbose_name_plural = 'Permisos de usuario'
        unique_together = ('user', 'role')

    def __str__(self):
        return '%s · %s' % (self.user, self.role)
