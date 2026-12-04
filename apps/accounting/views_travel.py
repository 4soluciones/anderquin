import decimal
from datetime import datetime, time

from django.contrib import messages
from django.db import transaction
from django.db.models import Prefetch, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.hrm.models import Worker
from apps.hrm.views import get_subsidiary_by_user
from apps.users.permissions import get_access

from .models import Cash, CashFlow, DriverAdvance, DriverExpense, TravelExpenseType


def person_name(worker):
    employee = worker.employee
    if not employee:
        return 'Trabajador %s' % worker.pk
    parts = [employee.names, employee.paternal_last_name, employee.maternal_last_name]
    name = ' '.join(part for part in parts if part).strip()
    return name or ('Trabajador %s' % worker.pk)


def parse_date(raw):
    return datetime.strptime((raw or '').strip(), '%Y-%m-%d').date()


def parse_amount(raw):
    text = (raw or '').strip().replace(' ', '').replace(',', '')
    if not text:
        raise ValueError('Ingrese un monto.')
    amount = decimal.Decimal(text)
    if amount <= 0:
        raise ValueError('El monto debe ser mayor a cero.')
    return amount.quantize(decimal.Decimal('0.01'))


def cash_block_reason(cash, on_date):
    flows = CashFlow.objects.filter(cash=cash, transaction_date__date=on_date)
    label = on_date.strftime('%d/%m/%Y')
    if not flows.filter(type='A').exists():
        return 'La caja no tiene apertura el %s.' % label
    if flows.filter(type='C').exists():
        return 'La caja está cerrada el %s.' % label
    return ''


def create_cash_flow(cash, on_date, amount, description, movement_type, user):
    moment = timezone.make_aware(datetime.combine(on_date, time(12, 0)))
    return CashFlow.objects.create(
        transaction_date=moment,
        cash=cash,
        description=description[:200],
        document_type_attached='V',
        type=movement_type,
        subtotal=amount,
        total=amount,
        igv=decimal.Decimal('0.00'),
        user=user,
        operation_type='0',
    )


def attach_totals(advance):
    expenses = list(advance.expenses.all())
    zero = decimal.Decimal('0.00')
    advance.expense_rows = expenses
    advance.registered_total = sum((item.amount for item in expenses if item.status != 'O'), zero)
    advance.validated_total = sum((item.amount for item in expenses if item.status == 'V'), zero)
    advance.pending_count = sum(1 for item in expenses if item.status == 'P')
    advance.observed_count = sum(1 for item in expenses if item.status == 'O')
    advance.difference = advance.amount - advance.validated_total
    advance.available = advance.amount - advance.registered_total
    return advance


def finance_or_redirect(request):
    access = get_access(request.user)
    if access.is_developer or 'finanzas' in access.modules:
        return None
    messages.error(request, 'No tiene permiso para administrar viáticos.')
    return redirect('dashboard')


def advance_queryset():
    return DriverAdvance.objects.select_related(
        'worker', 'worker__employee', 'worker__user', 'cash', 'subsidiary', 'assigned_by', 'validated_by'
    ).prefetch_related(
        Prefetch('expenses', queryset=DriverExpense.objects.select_related('expense_type'))
    )


def available_cashes(user):
    cashes = Cash.objects.filter(accounting_account__code__startswith='101')
    subsidiary = get_subsidiary_by_user(user)
    if subsidiary:
        cashes = cashes.filter(subsidiary=subsidiary)
    return cashes.order_by('name'), subsidiary


def travel_advance_list(request):
    denied = finance_or_redirect(request)
    if denied:
        return denied

    today = timezone.localdate()
    queryset = advance_queryset().exclude(status='X')
    status = (request.GET.get('status') or '').strip()
    driver_id = (request.GET.get('driver') or '').strip()
    date_from = (request.GET.get('date_from') or '').strip()
    date_to = (request.GET.get('date_to') or '').strip()
    if not request.GET:
        date_from = today.replace(day=1).isoformat()
        date_to = today.isoformat()

    if status in dict(DriverAdvance.STATUS_CHOICES):
        queryset = queryset.filter(status=status)
    if driver_id.isdigit():
        queryset = queryset.filter(worker_id=int(driver_id))
    if date_from:
        try:
            queryset = queryset.filter(assignment_date__gte=parse_date(date_from))
        except ValueError:
            date_from = ''
    if date_to:
        try:
            queryset = queryset.filter(assignment_date__lte=parse_date(date_to))
        except ValueError:
            date_to = ''

    advances = [attach_totals(item) for item in queryset]
    assigned = sum((item.amount for item in advances), decimal.Decimal('0.00'))
    validated = sum((item.validated_total for item in advances), decimal.Decimal('0.00'))
    cashes, subsidiary = available_cashes(request.user)
    conductors = Worker.objects.filter(
        employee_category__is_driver=True
    ).select_related('employee', 'user').order_by('employee__paternal_last_name', 'employee__names', 'id')

    return render(request, 'accounting/travel_advance_list.html', {
        'advances': advances,
        'conductors': conductors,
        'cashes': cashes,
        'subsidiary': subsidiary,
        'statuses': DriverAdvance.STATUS_CHOICES,
        'filters': {
            'status': status,
            'driver': driver_id,
            'date_from': date_from,
            'date_to': date_to,
        },
        'summary': {
            'count': len(advances),
            'assigned': assigned,
            'validated': validated,
            'open': sum(1 for item in advances if item.status == 'A'),
            'review': sum(1 for item in advances if item.status == 'R'),
            'settled': sum(1 for item in advances if item.status == 'C'),
        },
        'today': today.isoformat(),
    })


@require_POST
def travel_advance_create(request):
    denied = finance_or_redirect(request)
    if denied:
        return denied

    try:
        cash = Cash.objects.get(id=int(request.POST.get('cash') or 0))
        worker = Worker.objects.select_related('employee', 'employee_category', 'user').get(
            id=int(request.POST.get('worker') or 0))
        on_date = parse_date(request.POST.get('assignment_date'))
        amount = parse_amount(request.POST.get('amount'))
    except (Cash.DoesNotExist, Worker.DoesNotExist, ValueError, TypeError):
        messages.error(request, 'Revise la caja, el conductor, la fecha y el monto.')
        return redirect('accounting:travel_advance_list')

    destination = (request.POST.get('destination') or '').strip()
    concept = (request.POST.get('concept') or '').strip()
    if not destination:
        messages.error(request, 'Indique el destino o la ruta del viaje.')
        return redirect('accounting:travel_advance_list')
    if not worker.is_driver():
        messages.error(request, 'El anticipo solo se entrega a un empleado de tipo conductor.')
        return redirect('accounting:travel_advance_list')
    if not worker.user_id:
        messages.error(request, 'El conductor no tiene usuario. Asígnelo en Recursos Humanos para que registre sus gastos.')
        return redirect('accounting:travel_advance_list')

    reason = cash_block_reason(cash, on_date)
    if reason:
        messages.error(request, reason)
        return redirect('accounting:travel_advance_list')

    description = 'ANTICIPO VIATICO %s - %s' % (person_name(worker), destination)
    with transaction.atomic():
        flow = create_cash_flow(cash, on_date, amount, description, 'S', request.user)
        DriverAdvance.objects.create(
            worker=worker,
            cash=cash,
            subsidiary=cash.subsidiary or get_subsidiary_by_user(request.user),
            amount=amount,
            assignment_date=on_date,
            destination=destination,
            concept=concept,
            status='A',
            assigned_by=request.user,
            cash_flow=flow,
        )
    messages.success(
        request,
        'Anticipo entregado. %s ya puede registrar sus gastos con el usuario %s.' % (
            person_name(worker), worker.user.username),
    )
    return redirect('accounting:travel_advance_list')


def travel_advance_detail(request, pk):
    denied = finance_or_redirect(request)
    if denied:
        return denied
    advance = get_object_or_404(advance_queryset(), pk=pk)
    attach_totals(advance)
    return render(request, 'accounting/travel_advance_detail.html', {
        'advance': advance,
        'driver_name': person_name(advance.worker),
        'today': timezone.localdate().isoformat(),
    })


@require_POST
def travel_expense_review(request, pk):
    denied = finance_or_redirect(request)
    if denied:
        return denied
    advance = get_object_or_404(DriverAdvance, pk=pk)
    if advance.status != 'R':
        messages.error(request, 'Los gastos se validan cuando el conductor termina de registrar.')
        return redirect('accounting:travel_advance_detail', pk=advance.pk)

    expense = get_object_or_404(DriverExpense, pk=request.POST.get('expense_id') or 0, advance=advance)
    decision = request.POST.get('decision')
    note = (request.POST.get('review_note') or '').strip()
    if decision == 'V':
        expense.status = 'V'
        expense.review_note = note
        expense.save(update_fields=['status', 'review_note'])
        messages.success(request, 'Gasto validado.')
    elif decision == 'O':
        if not note:
            messages.error(request, 'Escriba el motivo de la observación.')
            return redirect('accounting:travel_advance_detail', pk=advance.pk)
        expense.status = 'O'
        expense.review_note = note
        expense.save(update_fields=['status', 'review_note'])
        messages.success(request, 'Gasto observado.')
    else:
        messages.error(request, 'Decisión no reconocida.')
    return redirect('accounting:travel_advance_detail', pk=advance.pk)


@require_POST
def travel_advance_return(request, pk):
    denied = finance_or_redirect(request)
    if denied:
        return denied
    advance = get_object_or_404(DriverAdvance, pk=pk)
    if advance.status != 'R':
        messages.error(request, 'Solo se puede devolver un viático que está en revisión.')
        return redirect('accounting:travel_advance_detail', pk=advance.pk)
    advance.status = 'A'
    advance.submitted_at = None
    advance.save(update_fields=['status', 'submitted_at'])
    advance.expenses.update(status='P')
    messages.success(request, 'El viático volvió al conductor para que corrija sus gastos.')
    return redirect('accounting:travel_advance_detail', pk=advance.pk)


@require_POST
def travel_advance_settle(request, pk):
    denied = finance_or_redirect(request)
    if denied:
        return denied
    advance = get_object_or_404(
        DriverAdvance.objects.select_related('worker', 'worker__employee', 'cash'), pk=pk)
    if advance.status != 'R':
        messages.error(request, 'El conductor todavía no termina el registro.')
        return redirect('accounting:travel_advance_detail', pk=advance.pk)
    if advance.expenses.filter(status__in=['P', 'O']).exists():
        messages.error(request, 'Valide o devuelva los gastos pendientes y observados antes del cuadre.')
        return redirect('accounting:travel_advance_detail', pk=advance.pk)

    try:
        on_date = parse_date(request.POST.get('settlement_date'))
    except ValueError:
        messages.error(request, 'Indique la fecha en la que el cuadre entra a caja.')
        return redirect('accounting:travel_advance_detail', pk=advance.pk)

    reason = cash_block_reason(advance.cash, on_date)
    if reason:
        messages.error(request, reason)
        return redirect('accounting:travel_advance_detail', pk=advance.pk)

    validated = advance.expenses.filter(status='V').aggregate(total=Sum('amount'))['total'] or decimal.Decimal('0.00')
    difference = (advance.amount - validated).quantize(decimal.Decimal('0.01'))
    driver = person_name(advance.worker)
    note = (request.POST.get('observation') or '').strip()

    if difference > 0:
        movement = 'E'
        total = difference
        description = 'CUADRE VIATICO DEVOLUCION %s - %s' % (driver, advance.destination)
        result = 'La devolución de S/ %s entró a la caja.' % total
    elif difference < 0:
        movement = 'S'
        total = abs(difference)
        description = 'CUADRE VIATICO REEMBOLSO %s - %s' % (driver, advance.destination)
        result = 'El reembolso de S/ %s salió de la caja.' % total
    else:
        movement = 'E'
        total = decimal.Decimal('0.00')
        description = 'CUADRE VIATICO EN CERO %s - %s' % (driver, advance.destination)
        result = 'El viático cuadró exacto y quedó registrado en la caja.'

    with transaction.atomic():
        flow = create_cash_flow(advance.cash, on_date, total, description, movement, request.user)
        advance.status = 'C'
        advance.settlement_date = on_date
        advance.settlement_cash_flow = flow
        advance.validated_by = request.user
        advance.settled_at = timezone.now()
        advance.observation = note
        advance.save(update_fields=[
            'status', 'settlement_date', 'settlement_cash_flow', 'validated_by', 'settled_at', 'observation'])
    messages.success(request, result)
    return redirect('accounting:travel_advance_detail', pk=advance.pk)


@require_POST
def travel_advance_cancel(request, pk):
    denied = finance_or_redirect(request)
    if denied:
        return denied
    advance = get_object_or_404(DriverAdvance.objects.select_related('cash'), pk=pk)
    if advance.status != 'A':
        messages.error(request, 'Solo se anula un anticipo que el conductor todavía no envió.')
        return redirect('accounting:travel_advance_detail', pk=advance.pk)
    if advance.expenses.exists():
        messages.error(request, 'El conductor ya registró gastos. No se puede anular el anticipo.')
        return redirect('accounting:travel_advance_detail', pk=advance.pk)
    reason = cash_block_reason(advance.cash, advance.assignment_date)
    if reason:
        messages.error(request, reason + ' No se puede retirar la salida de caja.')
        return redirect('accounting:travel_advance_detail', pk=advance.pk)

    with transaction.atomic():
        flow = advance.cash_flow
        advance.status = 'X'
        advance.cash_flow = None
        advance.save(update_fields=['status', 'cash_flow'])
        if flow:
            flow.delete()
    messages.success(request, 'Anticipo anulado. La salida volvió a la caja.')
    return redirect('accounting:travel_advance_list')


def driver_advances_for(user):
    return advance_queryset().filter(worker__user=user).exclude(status='X')


def driver_travel_home(request):
    advances = [attach_totals(item) for item in driver_advances_for(request.user)]
    is_driver = Worker.objects.filter(user=request.user, employee_category__is_driver=True).exists()
    if not is_driver and not advances:
        messages.info(request, 'Esta pantalla es para conductores registrados en Recursos Humanos.')
        access = get_access(request.user)
        if access.is_developer or 'finanzas' in access.modules:
            return redirect('accounting:travel_advance_list')
        return redirect('dashboard')
    open_advances = [item for item in advances if item.status == 'A']
    return render(request, 'accounting/driver_travel_home.html', {
        'advances': advances,
        'open_advances': open_advances,
        'today': timezone.localdate().isoformat(),
    })


def own_advance(request, pk):
    advance = driver_advances_for(request.user).filter(pk=pk).first()
    if advance:
        return advance
    messages.error(request, 'No encontramos ese viático en su usuario.')
    return None


def driver_travel_detail(request, pk):
    advance = own_advance(request, pk)
    if advance is None:
        return redirect('accounting:driver_travel_home')
    attach_totals(advance)
    return render(request, 'accounting/driver_travel_detail.html', {
        'advance': advance,
        'expense_types': TravelExpenseType.objects.filter(is_active=True),
        'today': timezone.localdate().isoformat(),
    })


@require_POST
def driver_expense_save(request, pk):
    advance = own_advance(request, pk)
    if advance is None:
        return redirect('accounting:driver_travel_home')
    if advance.status != 'A':
        messages.error(request, 'Este viático ya no admite gastos nuevos.')
        return redirect('accounting:driver_travel_detail', pk=advance.pk)
    try:
        expense_type = TravelExpenseType.objects.get(id=int(request.POST.get('expense_type') or 0), is_active=True)
        on_date = parse_date(request.POST.get('expense_date'))
        amount = parse_amount(request.POST.get('amount'))
    except (TravelExpenseType.DoesNotExist, ValueError, TypeError):
        messages.error(request, 'Elija el tipo, la fecha y un monto mayor a cero.')
        return redirect('accounting:driver_travel_detail', pk=advance.pk)
    concept = (request.POST.get('concept') or '').strip().upper()
    if not concept:
        messages.error(request, 'Escriba el concepto del gasto.')
        return redirect('accounting:driver_travel_detail', pk=advance.pk)
    DriverExpense.objects.create(
        advance=advance,
        expense_type=expense_type,
        expense_date=on_date,
        concept=concept[:180],
        amount=amount,
        status='P',
    )
    messages.success(request, 'Gasto registrado.')
    return redirect('accounting:driver_travel_detail', pk=advance.pk)


@require_POST
def driver_expense_delete(request, pk, expense_id):
    advance = own_advance(request, pk)
    if advance is None:
        return redirect('accounting:driver_travel_home')
    if advance.status != 'A':
        messages.error(request, 'Ya no puede modificar estos gastos.')
        return redirect('accounting:driver_travel_detail', pk=advance.pk)
    deleted, _unused = DriverExpense.objects.filter(pk=expense_id, advance=advance).delete()
    if deleted:
        messages.success(request, 'Gasto eliminado.')
    return redirect('accounting:driver_travel_detail', pk=advance.pk)


@require_POST
def driver_advance_submit(request, pk):
    advance = own_advance(request, pk)
    if advance is None:
        return redirect('accounting:driver_travel_home')
    if advance.status != 'A':
        messages.error(request, 'Este viático ya fue enviado.')
        return redirect('accounting:driver_travel_detail', pk=advance.pk)
    advance.status = 'R'
    advance.submitted_at = timezone.now()
    advance.save(update_fields=['status', 'submitted_at'])
    messages.success(request, 'Listo. Administración revisará sus gastos y hará el cuadre.')
    return redirect('accounting:driver_travel_detail', pk=advance.pk)
