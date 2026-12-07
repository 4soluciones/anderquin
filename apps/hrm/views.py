from django.db import DatabaseError, transaction
from django.shortcuts import render, redirect
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import TemplateView, View, CreateView, UpdateView, FormView
from django.forms.models import model_to_dict
from django.http import JsonResponse
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from http import HTTPStatus
from .models import *
from apps.sales.models import *
from apps.comercial.models import *
from apps.accounting.models import *
from .forms import *
import json
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models.fields.files import ImageFieldFile
from django.template import loader
from datetime import datetime
from django.contrib.auth.hashers import make_password
from apps.users.permissions import get_access
from django.db.models import Min, Sum, Max, Q, Count, F, Prefetch
from django.db.models.functions import Coalesce
# This is the default low-level cache.
from django.views.decorators.cache import cache_page
from django.core.cache import cache


class Home(TemplateView):
    """Dashboard principal del ERP con indicadores del proceso comercial."""

    template_name = 'home.html'

    def get_context_data(self, **kwargs):
        from decimal import Decimal
        from django.db.models import DecimalField, Value
        from django.db.models.functions import TruncMonth
        from django.utils import timezone
        from apps.buys.models import Purchase, PurchaseDetail
        from apps.sales.models import Requirement

        context = super().get_context_data(**kwargs)
        today = timezone.localdate()
        current_subsidiary = None
        try:
            current_subsidiary = get_subsidiary_by_user(self.request.user)
        except Exception:
            current_subsidiary = None

        order_qs = Order.objects.filter(order_type='V').exclude(status='A')
        if current_subsidiary:
            order_qs = order_qs.filter(subsidiary=current_subsidiary)

        purchase_qs = Purchase.objects.filter(status__in=['S', 'A'])
        if current_subsidiary:
            purchase_qs = purchase_qs.filter(subsidiary=current_subsidiary)

        month_sales = order_qs.filter(
            create_at__year=today.year, create_at__month=today.month
        ).aggregate(total=Coalesce(Sum('total'), Value(0), output_field=DecimalField(max_digits=14, decimal_places=2)))['total'] or Decimal('0')
        total_sales = order_qs.aggregate(
            total=Coalesce(Sum('total'), Value(0), output_field=DecimalField(max_digits=14, decimal_places=2))
        )['total'] or Decimal('0')
        month_orders = order_qs.filter(create_at__year=today.year, create_at__month=today.month).count()
        month_quotes = Order.objects.filter(
            order_type='T', create_at__year=today.year, create_at__month=today.month
        ).count()

        totals = order_qs.aggregate(
            total=Coalesce(Sum('total'), Value(0), output_field=DecimalField(max_digits=14, decimal_places=2)),
            paid=Coalesce(Sum('total_payed'), Value(0), output_field=DecimalField(max_digits=14, decimal_places=2)),
        )
        receivable = (totals['total'] or Decimal('0')) - (totals['paid'] or Decimal('0'))

        purchases_total = PurchaseDetail.objects.filter(
            purchase__in=purchase_qs
        ).aggregate(
            total=Coalesce(
                Sum(F('quantity') * F('price_unit')),
                Value(0),
                output_field=DecimalField(max_digits=16, decimal_places=2),
            )
        )['total'] or Decimal('0')

        low_stock_qs = ProductStore.objects.filter(stock__lte=5).select_related(
            'product', 'subsidiary_store__subsidiary'
        )
        if current_subsidiary:
            low_stock_qs = low_stock_qs.filter(subsidiary_store__subsidiary=current_subsidiary)

        requirements_qs = Requirement.objects.exclude(status__in=['3', '6'])
        if current_subsidiary:
            requirements_qs = requirements_qs.filter(subsidiary=current_subsidiary)

        # Ventas de los últimos seis meses para el gráfico del dashboard.
        chart_qs = order_qs.filter(create_at__isnull=False).annotate(month=TruncMonth('create_at')).values('month').annotate(
            total=Sum('total')
        ).order_by('month')
        chart_map = {item['month'].strftime('%Y-%m'): float(item['total'] or 0) for item in chart_qs if item['month']}
        chart_labels, chart_values = [], []
        year, month = today.year, today.month
        for offset in range(5, -1, -1):
            m = month - offset
            y = year
            while m <= 0:
                m += 12
                y -= 1
            key = f'{y:04d}-{m:02d}'
            chart_labels.append(['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic'][m - 1])
            chart_values.append(chart_map.get(key, 0))
        chart_max = max(chart_values) if chart_values else 0
        chart_bars = [
            {'label': label, 'value': value, 'height': (value / chart_max * 100) if chart_max else 0}
            for label, value in zip(chart_labels, chart_values)
        ]

        context.update({
            'subsidiary_set': Subsidiary.objects.filter(is_address=False).order_by('id', 'serial'),
            'current_subsidiary': current_subsidiary,
            'today': today,
            'month_sales': month_sales,
            'total_sales': total_sales,
            'month_orders': month_orders,
            'month_quotes': month_quotes,
            'receivable': receivable,
            'purchases_total': purchases_total,
            'pending_purchases': purchase_qs.filter(status='S').count(),
            'warehouse_purchases': purchase_qs.filter(status='A').count(),
            'low_stock': low_stock_qs.order_by('stock')[:6],
            'low_stock_count': low_stock_qs.count(),
            'requirements_pending': requirements_qs.count(),
            'recent_orders': order_qs.select_related('client').order_by('-id')[:7],
            'recent_purchases': purchase_qs.select_related('supplier').order_by('-id')[:7],
            'chart_bars': chart_bars,
        })
        return context

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self.get_context_data())


def get_sales_vs_expenses(subsidiary_obj=None, start_date=None, end_date=None):
    """Compara ventas y gastos por canal de venta.

    La implementación anterior agrupaba por ``distribution_mobil``, un modelo
    que fue retirado del proyecto junto con el módulo de reparto incompleto.
    Se conserva la estructura de salida (``i_sales``, ``i_expenses``, ``pk``,
    ``name``) pero agrupando por el campo vigente ``Order.sale_type``.
    """
    result = {}
    for key, label in Order.SALE_TYPE_CHOICES:
        result[key] = {
            'i_sales': '0.0',
            'i_expenses': '0.0',
            'pk': key,
            'name': label,
        }

    orders = Order.objects.filter(order_type='V')
    if start_date and end_date:
        orders = orders.filter(create_at__date__range=(start_date, end_date))
    if subsidiary_obj is not None:
        orders = orders.filter(subsidiary=subsidiary_obj)
    for row in orders.values('sale_type').annotate(total=Sum('total')):
        key = row['sale_type']
        if key in result and row['total']:
            result[key]['i_sales'] = str(float(round(row['total'], 2)))

    expenses = CashFlow.objects.filter(type='S', order__isnull=False)
    if start_date and end_date:
        expenses = expenses.filter(transaction_date__date__range=(start_date, end_date))
    if subsidiary_obj is not None:
        expenses = expenses.filter(order__subsidiary=subsidiary_obj)
    for row in expenses.values('order__sale_type').annotate(total=Sum('total')):
        key = row['order__sale_type']
        if key in result and row['total']:
            result[key]['i_expenses'] = str(float(round(row['total'], 2)))

    return result


# FUNCION PARA RECUPERAR EL USUARIO DE UNA SUCURSAL


def get_subsidiary_by_user_id(user_id):

    user_obj = User.objects.prefetch_related(
        Prefetch('worker_set__establishment_set__subsidiary'),
    ).get(id=user_id)

    worker_obj = user_obj.worker_set.all().last()
    establishment_obj = worker_obj.establishment_set.all().last()
    subsidiary_obj = establishment_obj.subsidiary
    return subsidiary_obj


def get_subsidiary_by_user(user_obj):
    # cache_key = 'subsidiary'
    # cache_time = 7200
    # data = cache.get(cache_key)
    # if not data:
    if user_obj is None:
        return None
    # Un usuario puede tener mas de un Worker registrado: se toma el establecimiento
    # mas reciente que tenga una sede asignada para no fallar con MultipleObjectsReturned.
    establishment_obj = Establishment.objects.filter(
        worker__user=user_obj, subsidiary__isnull=False
    ).select_related('subsidiary').order_by('-id').first()
    subsidiary = establishment_obj.subsidiary if establishment_obj else None
    # cache.set(cache_key, subsidiary, cache_time)
    return subsidiary


def get_employee_queryset():
    """Queryset optimizado para lista de empleados (prefetch/select_related)."""
    return Employee.objects.all().select_related(
        'document_type', 'document_issuing_country'
    ).prefetch_related(
        Prefetch(
            'worker_set',
            queryset=Worker.objects.select_related(
                'occupation_private_sector', 'occupation_public_sector', 'user', 'employee_category'
            ).prefetch_related(
                Prefetch(
                    'establishment_set',
                    queryset=Establishment.objects.select_related('subsidiary').order_by('-id')
                )
            ).order_by('-id')
        )
    ).order_by('-created_at')


# Create your views here.
class EmployeeList(View):
    model = Employee
    form_class = FormEmployee
    template_name = 'hrm/employee_list.html'

    def get_queryset(self):
        return get_employee_queryset()

    def get_context_data(self, **kwargs):
        contexto = {}
        contexto['employees'] = self.get_queryset()
        contexto['form'] = self.form_class
        return contexto

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self.get_context_data())


class JsonEmployeeList(View):
    def get(self, request):
        employees = get_employee_queryset()
        t = loader.get_template('hrm/employee_grid_list.html')
        c = {'employees': employees}
        return JsonResponse({'result': t.render(c, request)})


class ProfileView(View):
    """Perfil del empleado con enlaces a modelos relacionados."""
    template_name = 'hrm/profile.html'

    def get(self, request, *args, **kwargs):
        worker = None
        employee = None
        try:
            worker = Worker.objects.select_related(
                'employee', 'occupation_private_sector', 'occupation_public_sector', 'user', 'employee_category'
            ).prefetch_related(
                Prefetch('establishment_set', queryset=Establishment.objects.select_related('subsidiary').order_by('-id'))
            ).filter(user=request.user).order_by('-id').first()
            if worker:
                employee = worker.employee
        except Exception:
            pass
        return render(request, self.template_name, {
            'employee': employee,
            'worker': worker,
            'user': request.user,
        })


class PasswordChangeView(FormView):
    """Vista para cambio de contraseña del usuario."""
    template_name = 'hrm/settings_password.html'
    form_class = PasswordChangeForm

    def get_success_url(self):
        return reverse('hrm:password_change_done')

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        return kwargs

    def form_valid(self, form):
        form.save()
        update_session_auth_hash(self.request, form.user)
        return redirect('hrm:password_change_done')


class PasswordChangeDoneView(TemplateView):
    template_name = 'hrm/settings_password_done.html'


def _optional_date(value):
    value = (value or '').strip()
    return value or None


def _worker_error(message):
    return JsonResponse({'error': message}, status=HTTPStatus.BAD_REQUEST)


def labor_form_context(worker=None):
    period = type_period = establishment = None
    if worker is not None:
        period = Period.objects.filter(worker=worker, category='1', register_type='1').last()
        type_period = Period.objects.filter(worker=worker, category='1', register_type='2').last()
        establishment = Establishment.objects.filter(worker=worker).select_related('subsidiary').last()
    return {
        'worker': worker,
        'formatdate': datetime.now().strftime('%Y-%m-%d'),
        'form_worker': FormWorker(instance=worker) if worker else FormWorker(),
        'form_period': FormPeriod(instance=type_period) if type_period else FormPeriod(),
        'form_establishment': FormEstablishment(instance=establishment) if establishment else FormEstablishment(),
        'period1': period,
        'period2': type_period,
    }


def occupation_search(request):
    term = (request.GET.get('q') or '').strip()
    occupations = OccupationPrivateSector.objects.all()
    if len(term) < 2:
        occupations = occupations.none()
    else:
        occupations = occupations.filter(Q(name__icontains=term) | Q(id__icontains=term))
    results = [
        {'id': item.id, 'text': item.name}
        for item in occupations.order_by('name')[:20]
    ]
    return JsonResponse({'results': results})


def apply_worker_data(employee, post, worker=None):
    category_id = (post.get('employee_category') or '').strip()
    if not category_id:
        return None, 'Seleccione el tipo de empleado.'
    try:
        category = EmployeeCategory.objects.get(id=int(category_id))
    except (EmployeeCategory.DoesNotExist, ValueError):
        return None, 'El tipo de empleado no existe.'

    worker_type_id = (post.get('worker_type') or '').strip()
    if not worker_type_id:
        return None, 'Seleccione el tipo de trabajador.'
    try:
        worker_type = WorkerType.objects.get(id=worker_type_id)
    except WorkerType.DoesNotExist:
        return None, 'El tipo de trabajador no existe.'

    contract_id = (post.get('contract_type') or '').strip()
    if not contract_id:
        return None, 'Seleccione el tipo de contrato.'
    try:
        contract = ContractType.objects.get(id=contract_id)
    except ContractType.DoesNotExist:
        return None, 'El tipo de contrato no existe.'

    subsidiary_id = (post.get('subsidiary') or '').strip()
    if not subsidiary_id:
        return None, 'Seleccione la sede.'
    try:
        subsidiary = Subsidiary.objects.get(id=int(subsidiary_id))
    except (Subsidiary.DoesNotExist, ValueError):
        return None, 'La sede no existe.'

    occupation = None
    occupation_id = (post.get('occupation_private_sector') or '').strip()
    if occupation_id:
        try:
            occupation = OccupationPrivateSector.objects.get(id=occupation_id)
        except OccupationPrivateSector.DoesNotExist:
            return None, 'La ocupación no existe.'

    situation = None
    situation_id = (post.get('situation') or '').strip()
    if situation_id:
        try:
            situation = Situation.objects.get(id=situation_id)
        except Situation.DoesNotExist:
            return None, 'La situación no existe.'

    try:
        remuneration = float(post.get('initial_basic_remuneration') or 0)
    except ValueError:
        return None, 'La remuneración no es válida.'

    user_id = (post.get('user') or '').strip()
    create_user = post.get('create_user') is not None
    user_obj = worker.user if worker else None
    if user_id:
        try:
            user_obj = User.objects.get(id=int(user_id))
        except (User.DoesNotExist, ValueError):
            return None, 'El usuario no existe.'
        taken = Worker.objects.filter(user=user_obj)
        if worker is not None:
            taken = taken.exclude(pk=worker.pk)
        if taken.exists():
            return None, 'Este usuario ya está siendo utilizado por otro empleado.'
    elif create_user and user_obj is None:
        base = ((employee.names or 'u')[:1] + (employee.paternal_last_name or 'user')).lower().replace(' ', '')
        username = base + str(employee.id)
        while User.objects.filter(username=username).exists():
            username = username + 'x'
        user_obj = User(username=username, email=username + '@user.com')
        user_obj.set_password(employee.document_number or '123456')
        user_obj.save()

    if worker is None:
        worker = Worker(employee=employee)
    worker.employee_category = category
    worker.occupation_private_sector = occupation
    worker.contract_type = contract
    worker.periodicity = post.get('periodicity') or '1'
    worker.initial_basic_remuneration = remuneration
    worker.situation = situation
    worker.payment_type = post.get('payment_type') or '1'
    worker.user = user_obj
    worker.save()

    period = Period.objects.filter(worker=worker, category='1', register_type='1').last()
    if period is None:
        period = Period(worker=worker, category='1', register_type='1')
    period.start_or_restart_date = _optional_date(post.get('period_start_date'))
    period.ending_date = _optional_date(post.get('period_end_date'))
    period.save()

    type_period = Period.objects.filter(worker=worker, category='1', register_type='2').last()
    if type_period is None:
        type_period = Period(worker=worker, category='1', register_type='2')
    type_period.start_or_restart_date = _optional_date(post.get('worker_type_start_date')) or period.start_or_restart_date
    type_period.ending_date = _optional_date(post.get('worker_type_end_date'))
    type_period.worker_type = worker_type
    type_period.indicator_of_the_type_of_registration = str(worker_type.id)
    type_period.save()

    establishment = Establishment.objects.filter(worker=worker).last()
    if establishment is None:
        establishment = Establishment(worker=worker)
    establishment.subsidiary = subsidiary
    establishment.ruc_own = subsidiary.ruc
    establishment.save()

    return worker, None


class JsonEmployeeCreate(CreateView):
    model = Employee
    form_class = FormEmployee
    template_name = 'hrm/employee_create.html'

    def get_context_data(self, **kwargs):
        context = super(JsonEmployeeCreate, self).get_context_data(**kwargs)
        context.update(labor_form_context())
        return context

    def post(self, request):
        form = FormEmployee(request.POST, request.FILES)
        if not form.is_valid():
            return JsonResponse({
                'error': 'Revise los datos personales.',
                'form_invalid': form.errors,
            }, status=HTTPStatus.BAD_REQUEST)
        try:
            with transaction.atomic():
                employee = form.save()
                worker, error = apply_worker_data(employee, request.POST)
                if error:
                    raise ValueError(error)
        except ValueError as exc:
            return _worker_error(str(exc))
        return JsonResponse({'success': True, 'worker': worker.pk}, status=HTTPStatus.OK)


class JsonEmployeeUpdate(UpdateView):
    model = Employee
    form_class = FormEmployee
    template_name = 'hrm/employee_update.html'

    def get_context_data(self, **kwargs):
        context = super(JsonEmployeeUpdate, self).get_context_data(**kwargs)
        worker = Worker.objects.filter(employee=self.object).select_related('occupation_private_sector').order_by('-id').first()
        context.update(labor_form_context(worker))
        return context

    def post(self, request, pk):
        employee = self.model.objects.get(pk=pk)
        form = self.form_class(instance=employee, data=request.POST, files=request.FILES)
        if not form.is_valid():
            return JsonResponse({
                'error': 'Revise los datos personales.',
                'form_invalid': form.errors,
            }, status=HTTPStatus.BAD_REQUEST)
        worker = Worker.objects.filter(employee=employee).order_by('-id').first()
        try:
            with transaction.atomic():
                employee = form.save()
                worker, error = apply_worker_data(employee, request.POST, worker)
                if error:
                    raise ValueError(error)
        except ValueError as exc:
            return _worker_error(str(exc))
        return JsonResponse({'success': True, 'worker': worker.pk}, status=HTTPStatus.OK)


class ExtendedEncoder(DjangoJSONEncoder):
    def default(self, o):
        if isinstance(o, ImageFieldFile):
            return str(o)
        else:
            return super().default(o)


def get_worker_designation(request):
    return JsonResponse({
        'error': 'Los datos del trabajador se completan en el mismo formulario de registro o edición.',
    }, status=HTTPStatus.BAD_REQUEST)
    if request.method == 'GET':
        data = dict()
        pk = request.GET.get('pk', '')
        try:
            employee_obj = Employee.objects.get(id=pk)
        except Employee.DoesNotExist:
            data['error'] = "empleado no existe!"
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response
        # Worker_obj = Worker.objects.get(employee=employee_obj)
        form_obj = FormWorker()
        form_period_obj = FormPeriod()
        form_establishment_obj = FormEstablishment()
        form_payment_account_data_obj = FormPaymentAccountData()
        current_date = datetime.now()
        worker_types = WorkerType.objects.all()
        pensioner_regimes = PensionerRegime.objects.all()
        labor_regimes = LaborRegime.objects.all()
        occupational_categories = OccupationalCategory.objects.all()
        employee_categories = EmployeeCategory.objects.all()
        formatdate = current_date.strftime("%Y-%m-%d")
        print(formatdate)
        t = loader.get_template('hrm/employee_worker_designation.html')
        c = ({
            'employee': employee_obj,
            'form': form_obj,
            'form_period': form_period_obj,
            'formatdate': formatdate,
            'form_establishment': form_establishment_obj,
            'form_payment_account_data': form_payment_account_data_obj,
            'worker_types': worker_types,
            'pensioner_regimes': pensioner_regimes,
            'labor_regimes': labor_regimes,
            'occupational_categories': occupational_categories,
            'employee_categories': employee_categories,
        })

        return JsonResponse({
            'success': True,
            'form': t.render(c, request),
        })


def create_worker(request):
    if request.method == 'POST':
        try:
            employee = Employee.objects.get(id=int(request.POST.get('employee') or 0))
        except (Employee.DoesNotExist, ValueError):
            return _worker_error('El trabajador no existe.')
        try:
            with transaction.atomic():
                worker, error = apply_worker_data(employee, request.POST)
                if error:
                    raise ValueError(error)
        except ValueError as exc:
            return _worker_error(str(exc))
        return JsonResponse({'success': True}, status=HTTPStatus.OK)
    return _worker_error('Peticion incorrecta')


def get_establishment_code(request):
    if request.method == 'GET':
        id_subsidiary = request.GET.get('subsidiary', '')
        subsidiary_obj = Subsidiary.objects.get(id=int(id_subsidiary))
        return JsonResponse({
            'serial': subsidiary_obj.serial,
            'address': subsidiary_obj.address,
            'message': 'Codigo de sede recuperado.',
        }, status=HTTPStatus.OK)


def get_worker_establishment(request):
    if request.method == 'GET':
        pk = request.GET.get('pk', '')
        worker_obj = Worker.objects.prefetch_related(
            Prefetch('establishment_set', queryset=Establishment.objects.select_related('subsidiary').order_by('-id'))
        ).get(id=pk)
        form_establishment_obj = FormEstablishment()
        t = loader.get_template('hrm/worker_establishment.html')
        c = ({
            'worker': worker_obj,
            'form': form_establishment_obj,
        })
        return JsonResponse({
            'success': True,
            'form': t.render(c, request),
        })


def update_worker_establishment(request):
    if request.method == 'POST':
        worker = request.POST.get('worker')
        subsidiary = request.POST.get('subsidiary')
        if not worker or not subsidiary:
            return JsonResponse({'error': 'Datos incompletos'}, status=HTTPStatus.BAD_REQUEST)
        try:
            worker_obj = Worker.objects.get(id=int(worker), user=request.user)
            subsidiary_obj = Subsidiary.objects.get(id=int(subsidiary))
        except (Worker.DoesNotExist, Subsidiary.DoesNotExist, ValueError):
            return JsonResponse({'error': 'Trabajador o sucursal no válidos'}, status=HTTPStatus.BAD_REQUEST)

        establishment_obj = Establishment.objects.filter(worker=worker_obj).last()
        if not establishment_obj:
            establishment_obj = Establishment(
                worker=worker_obj,
                subsidiary=subsidiary_obj,
                ruc_own=subsidiary_obj.ruc,
            )
            establishment_obj.save()
        else:
            establishment_obj.subsidiary = subsidiary_obj
            establishment_obj.ruc_own = subsidiary_obj.ruc
            establishment_obj.save()

        return JsonResponse({'success': True}, status=HTTPStatus.OK)
    return JsonResponse({'error': 'Petición incorrecta'}, status=HTTPStatus.BAD_REQUEST)


def get_worker_user(request):
    if request.method == 'GET':
        pk = request.GET.get('pk', '')
        worker_obj = Worker.objects.get(id=pk)
        t = loader.get_template('hrm/worker_user.html')
        c = ({
            'worker': worker_obj,
        })
        return JsonResponse({
            'success': True,
            'form': t.render(c, request),
        })


def update_worker_user(request):
    if request.method == 'POST':

        worker = request.POST.get('worker')
        worker_obj = Worker.objects.get(id=int(worker))

        username = request.POST.get('username')
        password = request.POST.get('key')
        is_staff = False
        if request.POST.get('is_staff') is not None:
            is_staff = bool(request.POST.get('is_staff'))

        try:
            user_obj = User.objects.get(worker=worker_obj)
        except User.DoesNotExist:
            user_obj = None

        if user_obj is not None:
            if len(username) > 0:
                if user_obj.username != username:
                    user_obj.username = username
            if len(password) >= 6:
                user_obj.set_password(password)
        else:
            user_email = username + '@user.com'
            user_obj = User(
                username=username,
                email=user_email,
            )
            user_obj.set_password(password)
        user_obj.is_staff = is_staff
        try:
            user_obj.save()
        except DatabaseError as e:
            data = {'error': str(e)}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response
        worker_obj.user = user_obj
        worker_obj.save()
        return JsonResponse({
            'success': True,
            # 'form': t.render(c),
        }, status=HTTPStatus.OK)
    data = {'error': 'Peticion incorrecta'}
    response = JsonResponse(data)
    response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
    return response


def edit_worker_designation(request):
    return JsonResponse({
        'error': 'Los datos del trabajador se completan en el mismo formulario de registro o edición.',
    }, status=HTTPStatus.BAD_REQUEST)
    if request.method == 'GET':
        data = dict()
        pk = request.GET.get('pk', '')
        try:
            worker_obj = Worker.objects.get(id=pk)
        except Worker.DoesNotExist:
            data['error'] = "empleado no existe!"
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response
        # Período
        period_obj1 = Period.objects.filter(worker=worker_obj, category='1', register_type='1').last()
        # Tipo de trabajador
        period_obj2 = Period.objects.filter(worker=worker_obj, category='1', register_type='2').last()
        # Régimen de Aseguramiento de Salud
        period_obj3 = Period.objects.filter(worker=worker_obj, category='1', register_type='3').last()
        # Régimen pensionario
        period_obj4 = Period.objects.filter(worker=worker_obj, category='1', register_type='4').last()

        establishment_obj = Establishment.objects.filter(worker=worker_obj).last()
        payment_account_data_obj = PaymentAccountData.objects.filter(worker=worker_obj).last()

        form_obj = FormWorker()
        form_period_obj = FormPeriod()
        form_establishment_obj = FormEstablishment()
        form_payment_account_data_obj = FormPaymentAccountData()
        current_date = datetime.now()
        worker_types = WorkerType.objects.all()
        pensioner_regimes = PensionerRegime.objects.all()
        labor_regimes = LaborRegime.objects.all()
        occupational_categories = OccupationalCategory.objects.all()
        employee_categories = EmployeeCategory.objects.all()
        formatdate = current_date.strftime("%Y-%m-%d")

        t = loader.get_template('hrm/employee_worker_update_designation.html')
        c = ({
            'worker': worker_obj,
            'period1': period_obj1,
            'period2': period_obj2,
            'period3': period_obj3,
            'period4': period_obj4,
            'establishment': establishment_obj,
            'payment_account': payment_account_data_obj,
            'form': form_obj,
            'form_period': form_period_obj,
            'formatdate': formatdate,
            'form_establishment': form_establishment_obj,
            'form_payment_account_data': form_payment_account_data_obj,
            'worker_types': worker_types,
            'pensioner_regimes': pensioner_regimes,
            'labor_regimes': labor_regimes,
            'occupational_categories': occupational_categories,
            'employee_categories': employee_categories,
        })

        return JsonResponse({
            'success': True,
            'form': t.render(c, request),
        })


def update_worker(request):
    if request.method == 'POST':
        try:
            worker = Worker.objects.select_related('employee').get(id=int(request.POST.get('worker') or 0))
        except (Worker.DoesNotExist, ValueError):
            return _worker_error('El trabajador no existe.')
        try:
            with transaction.atomic():
                worker, error = apply_worker_data(worker.employee, request.POST, worker)
                if error:
                    raise ValueError(error)
        except ValueError as exc:
            return _worker_error(str(exc))
        return JsonResponse({'success': True}, status=HTTPStatus.OK)
    return _worker_error('Peticion incorrecta')


def _admin_required(request):
    if not get_access(request.user).can_manage:
        return JsonResponse(
            {'error': 'Solo un administrador puede realizar esta acción.'},
            status=HTTPStatus.FORBIDDEN,
        )
    return None


def _employee_account(employee_id):
    try:
        employee = Employee.objects.get(pk=int(employee_id))
    except (Employee.DoesNotExist, ValueError, TypeError):
        return None, 'El trabajador no existe.'
    worker = (
        Worker.objects.select_related('user')
        .filter(employee=employee, user__isnull=False)
        .order_by('-id')
        .first()
    )
    if worker is None or worker.user_id is None:
        return None, 'Este trabajador no tiene usuario.'
    return worker.user, None


def _protect_account(request, account):
    if account.is_superuser and not request.user.is_superuser:
        return 'No puedes modificar la cuenta de un superusuario.'
    return None


def employee_set_password(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'Petición incorrecta'}, status=HTTPStatus.BAD_REQUEST)
    denied = _admin_required(request)
    if denied:
        return denied
    password = (request.POST.get('password') or '').strip()
    confirm = (request.POST.get('password_confirm') or '').strip()
    if len(password) < 6:
        return JsonResponse(
            {'error': 'La contraseña debe tener al menos 6 caracteres.'},
            status=HTTPStatus.BAD_REQUEST,
        )
    if password != confirm:
        return JsonResponse({'error': 'Las contraseñas no coinciden.'}, status=HTTPStatus.BAD_REQUEST)
    account, error = _employee_account(request.POST.get('employee'))
    if error:
        return JsonResponse({'error': error}, status=HTTPStatus.BAD_REQUEST)
    protected = _protect_account(request, account)
    if protected:
        return JsonResponse({'error': protected}, status=HTTPStatus.FORBIDDEN)
    account.set_password(password)
    account.save(update_fields=['password'])
    if account.pk == request.user.pk:
        update_session_auth_hash(request, account)
    return JsonResponse({'success': True}, status=HTTPStatus.OK)


def employee_toggle_active(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'Petición incorrecta'}, status=HTTPStatus.BAD_REQUEST)
    denied = _admin_required(request)
    if denied:
        return denied
    account, error = _employee_account(request.POST.get('employee'))
    if error:
        return JsonResponse({'error': error}, status=HTTPStatus.BAD_REQUEST)
    protected = _protect_account(request, account)
    if protected:
        return JsonResponse({'error': protected}, status=HTTPStatus.FORBIDDEN)
    if account.pk == request.user.pk and account.is_active:
        return JsonResponse(
            {'error': 'No puedes desactivar tu propio usuario.'},
            status=HTTPStatus.BAD_REQUEST,
        )
    account.is_active = not account.is_active
    account.save(update_fields=['is_active'])
    return JsonResponse({'success': True, 'is_active': account.is_active}, status=HTTPStatus.OK)


def get_subsidiary(request):
    user_id = request.user.id
    user_obj = User.objects.get(id=user_id)
    subsidiary_set = Subsidiary.objects.all().order_by('id', 'serial')
    subsidiary_obj = get_subsidiary_by_user(user_obj)
    return render(request, 'hrm/get_subsidiaries.html', {
        'subsidiary_obj': subsidiary_obj,
        'subsidiary_set': subsidiary_set,
        'districts': District.objects.all().select_related('province', 'province__department')
    })


def new_subsidiary(request):
    if request.method == 'POST':
        serial = request.POST.get('serial', '')
        name = request.POST.get('name', '')
        address = request.POST.get('address', '')
        district_id = request.POST.get('district_id', '')
        is_principal = request.POST.get('is_principal', '')
        district_obj = District.objects.get(id=int(district_id))
        _is_principal = False
        if is_principal:
            _is_principal = True

        Subsidiary.objects.create(serial=serial, name=name, address=address, is_subsidiary=True,
                                  business_name='INDUSTRIAS ANDERQUIN EMPRESA INDIVIDUAL DE RESPONSABILIDAD LIMITADA',
                                  district=district_obj, is_main=_is_principal)

        return JsonResponse({
            'success': True,
            'message': 'Sede Creada'
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error contactar con sistemas'}, status=HTTPStatus.BAD_REQUEST)


def modal_subsidiary_edit(request):
    if request.method == 'GET':
        pk = int(request.GET.get('pk', ''))
        subsidiary_obj = Subsidiary.objects.get(id=pk)
        t = loader.get_template('hrm/subsidiary_update.html')
        c = ({
            'subsidiary_obj': subsidiary_obj,
            'districts': District.objects.all().select_related('province', 'province__department')
        })
        return JsonResponse({
            'form': t.render(c, request),
        })


@csrf_exempt
def update_subsidiary(request):
    if request.method == 'POST':
        subsidiary = request.POST.get('subsidiary', '')
        subsidiary_serial = request.POST.get('subsidiary_serial', '')
        subsidiary_name = request.POST.get('subsidiary_name', '')
        subsidiary_address = request.POST.get('subsidiary_address', '')
        district = request.POST.get('district', '')
        is_main = request.POST.get('is_main', '')
        _is_main = False
        if is_main:
            _is_main = True
        subsidiary_obj = Subsidiary.objects.get(id=subsidiary)
        district_obj = District.objects.get(id=int(district))
        subsidiary_obj.serial = subsidiary_serial
        subsidiary_obj.name = subsidiary_name
        subsidiary_obj.address = subsidiary_address
        subsidiary_obj.district = district_obj
        subsidiary_obj.is_main = _is_main
        subsidiary_obj.is_subsidiary = True
        subsidiary_obj.save()

        return JsonResponse({
            'success': True,
            'message': 'SEDE ACTUALIZADA'
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error contactar con sistemas'}, status=HTTPStatus.BAD_REQUEST)
