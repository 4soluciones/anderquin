from django.contrib.auth.decorators import login_required
from django.urls import path

from apps.users.views import user_permissions

urlpatterns = [
    path('permisos/', login_required(user_permissions), name='user_permissions'),
]
