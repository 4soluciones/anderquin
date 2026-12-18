from django.contrib.auth.decorators import login_required
from django.db.models.functions import Coalesce, Concat
from django.shortcuts import render
from django.contrib.auth.models import User
from apps.hrm.views import get_subsidiary_by_user
from apps.hrm.models import Worker, WorkerType, Employee, Subsidiary
from apps.buys.models import Purchase, PurchaseDetail, CreditNote, CreditNoteDetail
from .models import *
import decimal
from apps.sales.models import Subsidiary, SubsidiaryStore, Order, OrderDetail, TransactionPayment, LoanPayment, \
    Supplier, Client, ProductDetail, SupplierAddress, Product, Unit, Kardex, ProductStore, Batch
from django.template import loader, Context
from django.http import JsonResponse
from http import HTTPStatus
from django.shortcuts import render
from django.views.generic import TemplateView
from django.views.decorators.csrf import csrf_exempt
from datetime import datetime
from django.db import DatabaseError, IntegrityError, transaction
import json
import re
from django.core import serializers
from django.db.models import Min, Sum, F, Prefetch, Subquery, OuterRef, Value, Q, Exists, DecimalField
from django.views.decorators.clickjacking import xframe_options_exempt


class Home(TemplateView):
    template_name = 'accounting/home.html'

    def get_context_data(self, **kwargs):
        from django.contrib.auth.models import User as AuthUser
        from django.utils import timezone
        from decimal import Decimal

        context = super().get_context_data(**kwargs)
        user_obj = AuthUser.objects.filter(pk=self.request.user.pk).first()
        subsidiary_obj = None
        if user_obj:
            try:
                subsidiary_obj = get_subsidiary_by_user(user_obj)
            except Exception:
                subsidiary_obj = None

        purchase_qs = Purchase.objects.filter(status__in=['S', 'A'])
        if subsidiary_obj:
            purchase_qs = purchase_qs.filter(subsidiary=subsidiary_obj)

        pending_purchase_qs = purchase_qs.filter(status='S', bill_number__isnull=False)
        purchases_total = PurchaseDetail.objects.filter(
            purchase__in=pending_purchase_qs
        ).aggregate(total=Coalesce(Sum(F('quantity') * F('price_unit')), Value(0), output_field=DecimalField(max_digits=30, decimal_places=2)))['total'] or Decimal('0')

        cash_qs = Cash.objects.all()
        if subsidiary_obj:
            cash_qs = cash_qs.filter(subsidiary=subsidiary_obj)
        cash_balance = Decimal('0')
        for cash_obj in cash_qs:
            try:
                cash_balance += Decimal(cash_obj.current_balance() or 0)
            except Exception:
                cash_balance += Decimal(cash_obj.initial or 0)

        context.update({
            'subsidiary_obj': subsidiary_obj,
            'purchase_count': purchase_qs.count(),
            'purchase_pending_count': purchase_qs.filter(status='S').count(),
            'purchase_warehouse_count': purchase_qs.filter(status='A').count(),
            'purchases_pending_total': purchases_total,
            'bills_pending_count': Bill.objects.filter(status='S').count(),
            'credit_notes_count': CreditNote.objects.filter(status='E').count(),
            'cash_count': cash_qs.count(),
            'bank_count': cash_qs.filter(accounting_account__code__startswith='104').count(),
            'cash_balance': cash_balance,
            'recent_purchases': purchase_qs.select_related('supplier').order_by('-id')[:8],
            'today': timezone.localdate(),
        })
        return context


@xframe_options_exempt
def get_purchases_list(request):
    if request.method == 'GET':
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        purchases_store = Purchase.objects.filter(subsidiary=subsidiary_obj, status='A')
        supplies_set = Supplier.objects.all()
        mydate = datetime.now()
        formatdate = mydate.strftime("%Y-%m-%d")

        return render(request, 'accounting/purchase_list.html', {
            'purchases_store': purchases_store,
            'supplies_set': supplies_set,
            'date': formatdate,
        })


def _filter_bills_by_search(bill_set, search):
    """Filtra facturas por número (serie-correlativo), pedido, proveedor o RUC.

    Cada palabra ingresada debe coincidir con alguno de los campos, de modo
    que "F528 0173684" encuentre la factura F528-0173684.
    """
    search = str(search or '').strip()
    if not search:
        return bill_set

    normalized, tokens = _split_search_tokens(search)
    bill_set = bill_set.annotate(
        full_number=Concat(
            Coalesce('serial', Value('')),
            Value('-'),
            Coalesce('correlative', Value(''))
        )
    )

    token_query = Q()
    for token in tokens:
        token_query &= (
            Q(full_number__icontains=token) |
            Q(serial__icontains=token) |
            Q(correlative__icontains=token) |
            Q(order_number__icontains=token) |
            Q(supplier__name__icontains=token) |
            Q(supplier__business_name__icontains=token) |
            Q(supplier__ruc__icontains=token)
        )

    query = Q(full_number__icontains=normalized)
    if tokens:
        query |= token_query
    return bill_set.filter(query).distinct()


@xframe_options_exempt
def get_purchases_bill_suggestions(request):
    """Sugerencias ligeras para el buscador de facturas del reporte."""
    if request.method != 'GET':
        return JsonResponse({'results': []}, status=HTTPStatus.OK)

    term = str(request.GET.get('term', '')).strip()
    if not term:
        return JsonResponse({'results': []}, status=HTTPStatus.OK)

    bill_set = _filter_bills_by_search(Bill.objects.all(), term)
    bill_set = bill_set.select_related('supplier').order_by('-register_date')[:8]

    results = []
    for bill in bill_set:
        number = f"{bill.serial or ''}-{bill.correlative or ''}".strip('-')
        supplier_name = '-'
        if bill.supplier:
            supplier_name = bill.supplier.business_name or bill.supplier.name or '-'
        results.append({
            'id': bill.id,
            'number': number or str(bill.id),
            'supplier': supplier_name,
            'date': bill.register_date.strftime('%d/%m/%Y') if bill.register_date else '-',
            'status': 'Pagada' if bill.status_pay == 'C' else 'Pendiente',
        })

    return JsonResponse({'results': results}, status=HTTPStatus.OK)


@xframe_options_exempt
def get_purchases_by_date(request):
    if request.method == 'GET':
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        start_date = request.GET.get('start-date', '')
        end_date = request.GET.get('end-date', '')
        pk = request.GET.get('pk', '')
        payment_status = request.GET.get('payment_status', 'all')
        search = request.GET.get('search', '')
        subsidiary_obj = get_subsidiary_by_user(user_obj)

        # 'all' (o vacío) muestra las facturas de todos los proveedores
        if pk and pk != 'all':
            supplier_obj = Supplier.objects.get(id=pk)
            bill_set = Bill.objects.filter(supplier=supplier_obj)
        else:
            bill_set = Bill.objects.all()

        bill_set = bill_set.select_related('supplier', 'store_destiny__subsidiary')

        # La búsqueda por factura ignora el rango de fechas para encontrar el
        # comprobante sin importar cuándo fue registrado.
        if str(search or '').strip():
            bill_set = _filter_bills_by_search(bill_set, search)
        else:
            if start_date and end_date:
                bill_set = bill_set.filter(register_date__range=[start_date, end_date])
            elif start_date:
                bill_set = bill_set.filter(register_date__gte=start_date)
            elif end_date:
                bill_set = bill_set.filter(register_date__lte=end_date)

        bill_set = _prefetch_bill_payments(bill_set)
        
        # Filtrar facturas según el estado de pago usando status_pay
        if payment_status == 'paid':
            # Solo facturas completamente pagadas (status_pay = 'C')
            bill_set = bill_set.filter(status_pay='C')
        elif payment_status == 'pending':
            # Solo facturas pendientes (status_pay = 'P')
            bill_set = bill_set.filter(status_pay='P')
        
        bill_set = bill_set.order_by('register_date')

        return JsonResponse({
            'grid': get_dict_purchases(bill_set),
        }, status=HTTPStatus.OK)


@xframe_options_exempt
def get_purchases_paid_by_date(request):
    if request.method == 'GET':
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        start_date = request.GET.get('start-date', '')
        end_date = request.GET.get('end-date', '')
        pk = request.GET.get('pk', '')
        search = request.GET.get('search', '')
        subsidiary_obj = get_subsidiary_by_user(user_obj)

        # Obtener solo facturas completamente pagadas usando status_pay
        # 'all' (o vacío) muestra las facturas de todos los proveedores
        if pk and pk != 'all':
            supplier_obj = Supplier.objects.get(id=pk)
            bill_set = Bill.objects.filter(supplier=supplier_obj, status_pay='C')
        else:
            bill_set = Bill.objects.filter(status_pay='C')

        bill_set = bill_set.select_related('supplier', 'store_destiny__subsidiary')

        # La búsqueda por factura ignora el rango de fechas para encontrar el
        # comprobante sin importar cuándo fue registrado.
        if str(search or '').strip():
            bill_set = _filter_bills_by_search(bill_set, search)
        else:
            if start_date and end_date:
                bill_set = bill_set.filter(register_date__range=[start_date, end_date])
            elif start_date:
                bill_set = bill_set.filter(register_date__gte=start_date)
            elif end_date:
                bill_set = bill_set.filter(register_date__lte=end_date)

        bill_set = _prefetch_bill_payments(bill_set)
        bill_set = bill_set.order_by('register_date')

        return JsonResponse({
            'grid': get_dict_purchases_paid(bill_set),
        }, status=HTTPStatus.OK)


def _prefetch_bill_payments(bill_set):
    return bill_set.prefetch_related(
        Prefetch(
            'loanpayment_set',
            queryset=LoanPayment.objects.select_related('payment_group', 'payment_group__cash'),
        )
    )


def _money(value):
    return decimal.Decimal(str(value or 0)).quantize(decimal.Decimal('0.01'))


def _bill_missing(bill):
    missing = _money(bill.bill_total_total) - _money(bill.repay_loan())
    if missing < 0:
        return decimal.Decimal('0.00')
    return missing


def _group_payload(group):
    if group is None:
        return None
    file_url = ''
    if group.file:
        try:
            file_url = group.file.url
        except Exception:
            file_url = ''
    return {
        'id': group.id,
        'total': group.total,
        'operation_date': group.operation_date,
        'operation_code': group.operation_code or '-',
        'observation': group.observation or '',
        'description': group.description or '',
        'cash_name': group.cash.name if group.cash_id else '-',
        'file_url': file_url,
    }


def _exclusive_group(loan_payments):
    if not loan_payments:
        return None
    group = None
    group_ids = set()
    for lp in loan_payments:
        if not lp.payment_group_id:
            return None
        group_ids.add(lp.payment_group_id)
        group = lp.payment_group
    if len(group_ids) != 1:
        return None
    return group


def _purchase_blocks(dictionary):
    grouped = {}
    for item in dictionary:
        gid = item.get('group_id')
        if gid:
            grouped.setdefault(gid, []).append(item)
    multi = {gid for gid, items in grouped.items() if len(items) > 1}
    blocks = []
    seen = set()
    for item in dictionary:
        gid = item.get('group_id')
        if gid in multi:
            if gid in seen:
                continue
            seen.add(gid)
            bills = grouped[gid]
            blocks.append({
                'kind': 'group',
                'group': bills[0]['group'],
                'bills': bills,
                'rowspan': len(bills),
            })
        else:
            blocks.append({'kind': 'single', 'bill': item})
    return blocks


def _fill_bill_payments(new, bill):
    loan_payment_models = list(bill.loanpayment_set.all())
    exclusive = _exclusive_group(loan_payment_models)
    cash_name = '-'
    if exclusive and exclusive.cash_id:
        cash_name = exclusive.cash.name
    cash_flow_set = CashFlow.objects.filter(bill_id=bill.id)
    if cash_flow_set.exists() and cash_flow_set.first().cash_id:
        cash_name = cash_flow_set.first().cash.name
    sum_payed = 0
    for lp in loan_payment_models:
        _payment_type = '-'
        _operation_code = '-'
        transaction_payment_set = lp.transactionpayment_set.all()
        if transaction_payment_set.exists():
            last_tx = transaction_payment_set.last()
            _payment_type = last_tx.type
            _operation_code = last_tx.operation_code if last_tx.operation_code is not None else '-'
        sum_payed += lp.pay
        group_total = None
        if lp.payment_group_id and lp.payment_group is not None:
            group_total = lp.payment_group.total
        new.get('loan_payment_set').append({
            'id': lp.id,
            'cash_name': cash_name,
            'date': lp.operation_date,
            'operation_code': _operation_code,
            'pay': round(lp.pay, 2),
            'type': lp.type,
            'file': lp.file,
            'observation': lp.observation,
            'payment_method': _payment_type,
            'group_id': lp.payment_group_id,
            'group_total': group_total,
        })
    new['has_payment'] = bool(loan_payment_models)
    new['group_id'] = exclusive.id if exclusive else None
    new['group'] = _group_payload(exclusive)
    return sum_payed


def get_dict_purchases(bill_set):
    dictionary = []

    sum_total = 0
    sum_total_loan_pay = 0
    sum_total_difference = 0
    # transaction_date = ''

    for b in bill_set:

        has_payment = False
        repay_loan = decimal.Decimal(b.repay_loan())
        bill_total = decimal.Decimal(b.bill_total_total)
        days_difference = 0
        if bill_total != repay_loan:
            expiration_date = datetime.strptime(str(b.expiration_date), '%Y-%m-%d')
            date_now = datetime.now()
            difference_date = date_now - expiration_date
            days_difference = difference_date.days
        sum_payed = 0
        missing_payment = round(bill_total, 2) - round(repay_loan, 2)
        new = {
            'id': b.id,
            'register_date': b.register_date,
            'expiration_date': b.expiration_date,
            'days_difference': days_difference,
            'order_number': b.order_number,
            'serial': b.serial,
            'correlative': str(b.correlative).zfill(7),
            'supplier_name': b.supplier.name,
            'bill_base_total': b.bill_base_total,
            'bill_igv_total': b.bill_igv_total,
            'bill_total': b.bill_total_total,
            'missing_payment': missing_payment,
            'sum_quantity_invoice': b.sum_quantity_invoice(),
            'sum_quantity_purchased': b.sum_quantity_purchased(),
            'loan_payment_set': [],
            'has_payment': '',
            'difference_payed': 0,
            'group_id': None,
            'group': None,
        }
        sum_payed = _fill_bill_payments(new, b)
        difference_payed = decimal.Decimal(b.bill_total_total) - decimal.Decimal(sum_payed)
        new['difference_payed'] = round(difference_payed, 2)
        sum_total_loan_pay = sum_total_loan_pay + sum_payed

        dictionary.append(new)

        sum_total = sum_total + b.bill_total_total

    tpl = loader.get_template('accounting/purchase_grid.html')
    context = ({
        'dictionary': dictionary,
        'blocks': _purchase_blocks(dictionary),
        'sum_total': sum_total,
        'sum_total_loan_pay': round(sum_total_loan_pay, 2),
        'sum_total_difference': round(sum_total - sum_total_loan_pay, 2),
        # 'rowspan': len(dictionary)
    })
    return tpl.render(context)


def get_dict_purchases_paid(bill_set):
    dictionary = []

    sum_total = 0
    sum_total_loan_pay = 0
    sum_total_difference = 0

    for b in bill_set:
        has_payment = False
        repay_loan = decimal.Decimal(b.repay_loan())
        bill_total = decimal.Decimal(b.bill_total_total)
        days_difference = 0
        if bill_total != repay_loan:
            expiration_date = datetime.strptime(str(b.expiration_date), '%Y-%m-%d')
            date_now = datetime.now()
            difference_date = date_now - expiration_date
            days_difference = difference_date.days
        sum_payed = 0
        missing_payment = round(bill_total, 2) - round(repay_loan, 2)
        
        # Solo incluir facturas completamente pagadas
        if missing_payment == 0:
            new = {
                'id': b.id,
                'register_date': b.register_date,
                'expiration_date': b.expiration_date,
                'days_difference': days_difference,
                'order_number': b.order_number,
                'serial': b.serial,
                'correlative': str(b.correlative).zfill(7),
                'supplier_name': b.supplier.name,
                'bill_base_total': b.bill_base_total,
                'bill_igv_total': b.bill_igv_total,
                'bill_total': b.bill_total_total,
                'missing_payment': missing_payment,
                'sum_quantity_invoice': b.sum_quantity_invoice(),
                'sum_quantity_purchased': b.sum_quantity_purchased(),
                'loan_payment_set': [],
                'has_payment': '',
                'difference_payed': 0,
                'group_id': None,
                'group': None,
                'is_paid': True  # Marcar como pagada
            }
            sum_payed = _fill_bill_payments(new, b)
            difference_payed = decimal.Decimal(b.bill_total_total) - decimal.Decimal(sum_payed)
            new['difference_payed'] = round(difference_payed, 2)
            sum_total_loan_pay = sum_total_loan_pay + sum_payed

            dictionary.append(new)

            sum_total = sum_total + b.bill_total_total

    tpl = loader.get_template('accounting/purchase_grid_paid.html')
    context = ({
        'dictionary': dictionary,
        'blocks': _purchase_blocks(dictionary),
        'sum_total': sum_total,
        'sum_total_loan_pay': round(sum_total_loan_pay, 2),
        'sum_total_difference': round(sum_total - sum_total_loan_pay, 2),
    })
    return tpl.render(context)


def get_purchases_pay(request):
    if request.method == 'GET':
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        start_date = request.GET.get('start-date', '')
        end_date = request.GET.get('end-date', '')
        bill_id = request.GET.get('bill_id', '')
        bill_obj = Bill.objects.get(id=int(bill_id))
        # purchase_obj = Purchase.objects.get(id=int(purchase_id))
        # detail_purchase_obj = PurchaseDetail.objects.filter(purchase=purchase_obj)
        cash_set = Cash.objects.filter(accounting_account__code__startswith='101')
        cash_deposit_set = Cash.objects.filter(accounting_account__code__startswith='104')
        # all_cashes = Cash.objects.filter(Q(accounting_account__code__startswith='101') | Q(accounting_account__code__startswith='104'))
        all_cashes = Cash.objects.all()
        credit_note_pending_set = CreditNote.objects.filter(
            status='P', purchase__supplier=bill_obj.supplier
        ).select_related('purchase').distinct()
        if not credit_note_pending_set.exists():
            credit_note_pending_set = CreditNote.objects.filter(status='P')
        mydate = datetime.now()
        formatdate = mydate.strftime("%Y-%m-%d")
        tpl = loader.get_template('accounting/new_pay_purchase.html')
        context = ({
            'choices_payments': TransactionPayment._meta.get_field('type').choices,
            # 'detail_purchase': detail_purchase_obj,
            'bill': bill_obj,
            'total_debt': '{:,}'.format(round(decimal.Decimal(bill_obj.bill_total_total), 2)),
            'choices_account': cash_set,
            'choices_account_bank': cash_deposit_set,
            'all_cashes': all_cashes,
            'date': formatdate,
            'start_date': start_date,
            'end_date': end_date,
            'accounts_supplier': bill_obj.supplier.supplieraccounts_set.all(),
            'credit_note_pending_set': credit_note_pending_set,
        })

        return JsonResponse({
            'grid': tpl.render(context, request),

        }, status=HTTPStatus.OK)


def new_payment_purchase(request):
    if request.method == 'POST':
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)

        payment_method = str(request.POST.get('payment_method'))

        bill_id = int(request.POST.get('bill'))
        bill_obj = Bill.objects.get(id=bill_id)
        bill_pay = 0
        formatdate = ''
        code_operation = '-'
        if payment_method == 'M':
            cash = int(request.POST.get('cash'))
            cash_obj = Cash.objects.get(id=cash)
            bill_pay = decimal.Decimal(request.POST.get('bill-pay').replace(',', ''))
            way_to_pay = str(request.POST.get('way_to_pay'))
            pay_date = str(request.POST.get('pay_date'))
            date_converter = datetime.strptime(pay_date, '%Y-%m-%d').date()
            formatdate = date_converter.strftime("%d/%m/%y")
            pay_description = str(request.POST.get('pay_description'))
            code_operation = str(request.POST.get('code_operation'))
            observation = request.POST.get('observation')
            file = request.FILES.get('file', False)

            if way_to_pay == 'E':
                cash_flow_obj = CashFlow(
                    transaction_date=pay_date,
                    document_type_attached='O',
                    description=pay_description,
                    bill=bill_obj,
                    type='S',
                    total=bill_pay,
                    cash=cash_obj,
                    user=user_obj
                )
                cash_flow_obj.save()

                loan_payment_obj = LoanPayment(
                    pay=bill_pay,
                    type='C',
                    bill=bill_obj,
                    observation=observation
                )
                if file:
                    loan_payment_obj.file = file

                loan_payment_obj.save()

                transaction_payment_obj = TransactionPayment(
                    payment=bill_pay,
                    type=way_to_pay,
                    loan_payment=loan_payment_obj
                )
                transaction_payment_obj.save()

            if way_to_pay == 'D':
                cash_flow_obj = CashFlow(
                    transaction_date=pay_date,
                    document_type_attached='O',
                    description=pay_description,
                    bill=bill_obj,
                    type='R',
                    operation_code=code_operation,
                    total=bill_pay,
                    cash=cash_obj,
                    user=user_obj
                )
                cash_flow_obj.save()

                loan_payment_obj = LoanPayment(
                    pay=bill_pay,
                    type='C',
                    bill=bill_obj,
                    operation_date=pay_date,
                    observation=observation
                )
                if file:
                    loan_payment_obj.file = file

                loan_payment_obj.save()

                transaction_payment_obj = TransactionPayment(
                    payment=bill_pay,
                    type=way_to_pay,
                    loan_payment=loan_payment_obj,
                    operation_code=code_operation
                )
                transaction_payment_obj.save()

        elif payment_method == 'C':
            credit_serial = str(request.POST.get('credit-serial', '')).strip()
            credit_number = str(request.POST.get('credit-number', '')).strip()
            credit_search_val = request.POST.get('credit-search', '')

            if credit_serial == '' and credit_number == '' and credit_search_val:
                credit_search = int(credit_search_val)
                credit_note_obj = CreditNote.objects.get(id=credit_search)
                credit_total = decimal.Decimal(str(credit_note_obj.get_total()))
                credit_note_date = credit_note_obj.issue_date.strftime('%Y-%m-%d') if credit_note_obj.issue_date else datetime.now().strftime('%Y-%m-%d')
                credit_note_obj.bill = bill_obj
                credit_note_obj.status = 'E'
                credit_note_obj.save()
            else:
                credit_note_date = str(request.POST.get('credit-note-date'))
                credit_note_motive = str(request.POST.get('credit-note-motive'))
                credit_code = str(request.POST.get('credit-code'))
                credit_quantity = str(request.POST.get('credit-quantity'))
                credit_unit = str(request.POST.get('credit-unit'))
                credit_description = str(request.POST.get('credit-description'))
                credit_price_unit = decimal.Decimal(request.POST.get('credit-price-unit', '0').replace(',', ''))
                credit_total = decimal.Decimal(request.POST.get('credit-total', '0').replace(',', ''))
                credit_note_obj = CreditNote.objects.create(
                    credit_note_serial=credit_serial,
                    credit_note_number=credit_number,
                    issue_date=credit_note_date,
                    bill=bill_obj,
                    motive=credit_note_motive,
                    status='E'
                )

                CreditNoteDetail.objects.create(code=credit_code, quantity=credit_quantity, total=credit_total,
                                                description=credit_description, price_unit=credit_price_unit,
                                                credit_note=credit_note_obj)

            nc_ref = f"{credit_note_obj.credit_note_serial or ''}-{credit_note_obj.credit_note_number or ''}"
            loan_payment_obj = LoanPayment.objects.create(pay=credit_total, type='C', bill=bill_obj,
                                                          operation_date=credit_note_date,
                                                          observation='Nota de crédito ' + nc_ref)

            TransactionPayment.objects.create(payment=credit_total, loan_payment=loan_payment_obj, type='C',
                                              operation_code=nc_ref)
            code_operation = nc_ref
            date_converter = datetime.strptime(credit_note_date, '%Y-%m-%d').date()
            formatdate = date_converter.strftime("%d/%m/%y")
            bill_pay = credit_total

        # Actualizar status_pay después de registrar el pago
        # Recargar el objeto bill para obtener los pagos actualizados
        bill_obj.refresh_from_db()
        repay_loan = decimal.Decimal(bill_obj.repay_loan())
        bill_total = decimal.Decimal(bill_obj.bill_total_total)
        missing_payment = round(bill_total, 2) - round(repay_loan, 2)
        
        # Si el pago está completo, actualizar status_pay a 'C' (COMPLETADA)
        if missing_payment == 0:
            bill_obj.status_pay = 'C'
        else:
            bill_obj.status_pay = 'P'
        bill_obj.save()

        return JsonResponse({
            'message': 'Pago registrado con exito.',
            'pay': round(bill_pay, 2),
            'pay_date': formatdate,
            'cod_op': code_operation,

        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def get_grouped_payment(request):
    if request.method != 'GET':
        return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)
    raw_ids = request.GET.get('ids', '')
    try:
        id_list = [int(part) for part in raw_ids.split(',') if part.strip()]
    except ValueError:
        return JsonResponse({'message': 'Facturas inválidas.'}, status=HTTPStatus.BAD_REQUEST)
    if len(id_list) < 1:
        return JsonResponse({'message': 'Seleccione al menos una factura.'}, status=HTTPStatus.BAD_REQUEST)

    bills = list(
        Bill.objects.filter(id__in=id_list).select_related('supplier').order_by('expiration_date', 'register_date', 'id')
    )
    if len(bills) != len(set(id_list)):
        return JsonResponse({'message': 'Alguna factura ya no está disponible.'}, status=HTTPStatus.BAD_REQUEST)
    supplier_ids = {bill.supplier_id for bill in bills}
    if len(supplier_ids) != 1:
        return JsonResponse({'message': 'El depósito agrupa facturas de un solo proveedor.'}, status=HTTPStatus.BAD_REQUEST)

    rows = []
    total_missing = decimal.Decimal('0.00')
    for bill in bills:
        missing = _bill_missing(bill)
        if missing <= 0:
            continue
        rows.append({
            'id': bill.id,
            'serial': bill.serial,
            'correlative': str(bill.correlative).zfill(7) if bill.correlative else '',
            'register_date': bill.register_date,
            'expiration_date': bill.expiration_date,
            'bill_total': bill.bill_total_total,
            'missing': missing,
        })
        total_missing += missing
    if len(rows) < 1:
        return JsonResponse({'message': 'Las facturas seleccionadas no tienen saldo pendiente.'}, status=HTTPStatus.BAD_REQUEST)

    supplier = bills[0].supplier
    mydate = datetime.now()
    tpl = loader.get_template('accounting/grouped_pay_purchase.html')
    context = {
        'supplier': supplier,
        'rows': rows,
        'total_missing': total_missing,
        'bill_count': len(rows),
        'all_cashes': Cash.objects.all(),
        'date': mydate.strftime('%Y-%m-%d'),
    }
    return JsonResponse({'grid': tpl.render(context, request)}, status=HTTPStatus.OK)


def new_grouped_payment(request):
    if request.method != 'POST':
        return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)
    user_obj = User.objects.get(id=request.user.id)
    try:
        id_list = [int(part) for part in request.POST.getlist('bill_id') if str(part).strip()]
        deposit_total = _money(request.POST.get('deposit_total', '0').replace(',', ''))
        cash_id = int(request.POST.get('cash'))
        way_to_pay = str(request.POST.get('way_to_pay') or '')
        pay_date = str(request.POST.get('pay_date') or '')
        datetime.strptime(pay_date, '%Y-%m-%d')
    except (ValueError, TypeError, decimal.InvalidOperation):
        return JsonResponse({'error': 'Revise el monto, la cuenta y la fecha.'}, status=HTTPStatus.BAD_REQUEST)

    if way_to_pay not in ('E', 'D'):
        return JsonResponse({'error': 'Seleccione contado o depósito.'}, status=HTTPStatus.BAD_REQUEST)
    if deposit_total <= 0:
        return JsonResponse({'error': 'Ingrese un monto mayor a cero.'}, status=HTTPStatus.BAD_REQUEST)
    if len(id_list) < 1:
        return JsonResponse({'error': 'No hay facturas en el depósito.'}, status=HTTPStatus.BAD_REQUEST)

    code_operation = str(request.POST.get('code_operation') or '').strip() or '-'
    observation = str(request.POST.get('observation') or '').strip()
    description = str(request.POST.get('pay_description') or '').strip()
    uploaded = request.FILES.get('file', False)

    try:
        with transaction.atomic():
            bills = list(
                Bill.objects.select_for_update().filter(id__in=id_list).order_by('expiration_date', 'register_date', 'id')
            )
            if len(bills) != len(set(id_list)):
                return JsonResponse({'error': 'Alguna factura ya no está disponible.'}, status=HTTPStatus.BAD_REQUEST)
            supplier_ids = {bill.supplier_id for bill in bills}
            if len(supplier_ids) != 1:
                return JsonResponse({'error': 'El depósito agrupa facturas de un solo proveedor.'}, status=HTTPStatus.BAD_REQUEST)

            pending = []
            total_missing = decimal.Decimal('0.00')
            for bill in bills:
                missing = _bill_missing(bill)
                if missing <= 0:
                    continue
                pending.append((bill, missing))
                total_missing += missing
            if not pending:
                return JsonResponse({'error': 'Las facturas seleccionadas no tienen saldo pendiente.'}, status=HTTPStatus.BAD_REQUEST)
            if deposit_total > total_missing:
                return JsonResponse({'error': 'El depósito no puede ser mayor al saldo seleccionado.'}, status=HTTPStatus.BAD_REQUEST)

            cash_obj = Cash.objects.get(id=cash_id)
            supplier = Supplier.objects.get(id=bills[0].supplier_id)
            left = deposit_total
            allocations = []
            for bill, missing in pending:
                if left <= 0:
                    break
                apply_amount = missing if missing <= left else left
                allocations.append((bill, apply_amount))
                left = _money(left - apply_amount)
            if not allocations:
                return JsonResponse({'error': 'No se pudo repartir el depósito.'}, status=HTTPStatus.BAD_REQUEST)

            refs = ', '.join(
                '{}-{}'.format(bill.serial or '', str(bill.correlative or '').zfill(7))
                for bill, _amount in allocations
            )
            if not description:
                description = 'PAGO AGRUPADO {}: {}'.format(supplier.name, refs)
            description = description[:200]
            if not observation:
                observation = 'Depósito agrupado de {} facturas'.format(len(allocations))

            group = BillPaymentGroup.objects.create(
                supplier=supplier,
                cash=cash_obj,
                total=deposit_total,
                operation_date=pay_date,
                operation_code=code_operation[:45],
                description=description,
                observation=observation[:200],
                way_to_pay=way_to_pay,
                user=user_obj,
            )
            if uploaded:
                group.file = uploaded
                group.save(update_fields=['file'])

            CashFlow.objects.create(
                transaction_date=pay_date,
                document_type_attached='O',
                description=description,
                type='S' if way_to_pay == 'E' else 'R',
                operation_code=code_operation[:45],
                total=deposit_total,
                cash=cash_obj,
                user=user_obj,
                payment_group=group,
            )

            for bill, apply_amount in allocations:
                loan_payment = LoanPayment.objects.create(
                    pay=apply_amount,
                    type='C',
                    bill=bill,
                    operation_date=pay_date,
                    observation=observation[:100],
                    payment_group=group,
                )
                TransactionPayment.objects.create(
                    payment=apply_amount,
                    type=way_to_pay,
                    loan_payment=loan_payment,
                    operation_code=code_operation[:45],
                )
                bill.refresh_from_db()
                if _bill_missing(bill) == 0:
                    bill.status_pay = 'C'
                else:
                    bill.status_pay = 'P'
                bill.save(update_fields=['status_pay'])
    except Cash.DoesNotExist:
        return JsonResponse({'error': 'La cuenta seleccionada no existe.'}, status=HTTPStatus.BAD_REQUEST)
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=HTTPStatus.BAD_REQUEST)

    return JsonResponse({
        'message': 'Depósito registrado. Las facturas quedaron agrupadas en un solo pago.',
        'pay': round(deposit_total, 2),
    }, status=HTTPStatus.OK)


def get_account_list(request):
    if request.method == 'GET':
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")
        user_id = request.user.id
        user_obj = User.objects.get(pk=int(user_id))
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        subsidiary_set = Subsidiary.objects.all().order_by('name')
        cash_set = Cash.objects.all().order_by('name')

        return render(request, 'accounting/account_list.html', {
            'formatdate': formatdate,
            'subsidiary_obj': subsidiary_obj,
            'subsidiary_set': subsidiary_set,
            'cash_set': cash_set,
        })


def new_opening_balance(request):
    if request.method == 'GET':
        store_request = request.GET.get('stores', '')
        data = json.loads(store_request)
        _date = str(data["Date"])
        for detail in data['Details']:
            _account_code = str(detail['AccountCode'])
            _debit = decimal.Decimal(detail['Debit'])
            _credit = decimal.Decimal(detail['Credit'])

            if _debit > 0:
                _operation = 'D'
                _amount = _debit
            elif _credit > 0:
                _operation = 'C'
                _amount = _credit

            account_obj = AccountingAccount.objects.get(code=str(_account_code))

            ledger_entry_obj = LedgerEntry(
                amount=_amount,
                type=_operation,
                account=account_obj,
            )
            ledger_entry_obj.save()

        return JsonResponse({
            'success': True,
        })


def get_cash_control_list(request):
    if request.method == 'GET':
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")

        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        subsidiary_obj = get_subsidiary_by_user(user_obj)

        client_set = Client.objects.all().values('id', 'names')

        cash_set = Cash.objects.filter(subsidiary=subsidiary_obj)
        only_cash_set = cash_set.filter(accounting_account__code__startswith='101')

        return render(request, 'accounting/cash_list.html', {
            'formatdate': formatdate,
            'only_cash_set': only_cash_set,
            'client_set': client_set,
        })
    elif request.method == 'POST':
        id_cash = int(request.POST.get('cash'))
        start_date = str(request.POST.get('start-date'))
        cash_flow_set = CashFlow.objects.filter(transaction_date__date=start_date, cash__id=id_cash).order_by('id')

        has_rows = False
        if cash_flow_set:
            has_rows = True
        else:
            data = {'error': "No hay operaciones registradas"}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        # Calcular totales
        opening_flow = cash_flow_set.filter(type='A').first()
        initial_balance = decimal.Decimal('0.00')
        if opening_flow:
            initial_balance = opening_flow.total
        
        # Calcular totales de entradas y salidas (excluyendo apertura y cierre)
        movements = cash_flow_set.exclude(type__in=['A', 'C'])
        total_inputs = movements.filter(type='E').aggregate(total=Coalesce(Sum('total'), decimal.Decimal('0.00')))['total'] or decimal.Decimal('0.00')
        total_outputs = movements.filter(type='S').aggregate(total=Coalesce(Sum('total'), decimal.Decimal('0.00')))['total'] or decimal.Decimal('0.00')
        
        # Saldo final = saldo inicial + entradas - salidas
        final_balance = initial_balance + total_inputs - total_outputs

        tpl = loader.get_template('accounting/cash_grid_list.html')
        context = ({
            'cash_flow_set': cash_flow_set,
            'has_rows': has_rows,
            'initial_balance': initial_balance,
            'total_inputs': total_inputs,
            'total_outputs': total_outputs,
            'final_balance': final_balance
        })
        return JsonResponse({
            'grid': tpl.render(context, request),
            'message': 'Movimientos cargados correctamente'
        }, status=HTTPStatus.OK)


def get_account_cash():
    account_obj = AccountingAccount.objects.get(code='101')
    ledge_entry_set = LedgerEntry.objects.filter(account=account_obj)
    amount = 0
    if ledge_entry_set.count() > 0:
        ledge_entry_obj = ledge_entry_set.first()
        amount = ledge_entry_obj.amount
    context = {'account': account_obj, 'amount': amount}
    return context


def open_cash(request):
    if request.method == 'POST':
        _date = request.POST.get('cash-date')
        _amount = request.POST.get('cash-amount')
        _cash_id = request.POST.get('select-cash')
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)

        cash_obj = Cash.objects.get(id=int(_cash_id))

        cash_flow_today_set = CashFlow.objects.filter(cash=cash_obj, transaction_date__date=_date, type='A')
        if cash_flow_today_set:
            data = {'error': "Ya existe una Apertura de Caja"}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response
        else:
            last_cash_flow_opening_set = CashFlow.objects.filter(cash=cash_obj, type='A').order_by('transaction_date')

            if last_cash_flow_opening_set:
                cash_flow_opening_obj = last_cash_flow_opening_set.last()
                check_closed = CashFlow.objects.filter(type='C',
                                                       transaction_date__date=cash_flow_opening_obj.transaction_date.date(),
                                                       cash=cash_obj)
                if check_closed:
                    cash_flow_obj = CashFlow(
                        transaction_date=_date,
                        cash=cash_obj,
                        description='APERTURA',
                        total=decimal.Decimal(_amount),
                        user=user_obj,
                        type='A')
                    cash_flow_obj.save()
                else:
                    data = {'error': "Debes cerrar la caja " + str(cash_flow_opening_obj.transaction_date.date())}
                    response = JsonResponse(data)
                    response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
                    return response
            else:
                cash_flow_obj = CashFlow(
                    transaction_date=_date,
                    cash=cash_obj,
                    description='APERTURA',
                    total=decimal.Decimal(_amount),
                    user=user_obj,
                    type='A')
                cash_flow_obj.save()

        return JsonResponse({
            'message': 'Apertura de Caja exitosa.',
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def close_cash(request):
    if request.method == 'GET':
        _pk = request.GET.get('pk')
        _date = request.GET.get('date')
        _status = request.GET.get('status')
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)

        cash_flow_day_obj = CashFlow.objects.get(id=int(_pk))

        if _status == 'A':
            cash_flow_closed_obj = CashFlow.objects.get(
                cash=cash_flow_day_obj.cash,
                transaction_date__date=cash_flow_day_obj.transaction_date.date(),
                type='C')

            last_cash_flow_closed_set = CashFlow.objects.filter(
                cash=cash_flow_day_obj.cash,
                type='C')

            if last_cash_flow_closed_set:
                last_cash_flow_closed_obj = last_cash_flow_closed_set.last()
                if last_cash_flow_closed_obj == cash_flow_closed_obj:
                    cash_flow_closed_obj.delete()
                else:
                    data = {'error': "Ya no puede aperturar esta Caja"}
                    response = JsonResponse(data)
                    response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
                    return response
        else:
            cash_flow_obj = CashFlow(
                transaction_date=_date,
                cash=cash_flow_day_obj.cash,
                description='CIERRE',
                total=decimal.Decimal(cash_flow_day_obj.return_balance()),
                user=user_obj,
                type='C')
            cash_flow_obj.save()

        return JsonResponse({
            'message': 'Cierre de Caja exitosa.',
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def get_accounts_by_type(request):
    if request.method == 'GET':
        account_type = request.GET.get('type', '')
        accounts = []
        
        if account_type == '101':
            # Cuentas de caja (códigos que empiezan con 101)
            account_set = AccountingAccount.objects.filter(code__startswith='101').order_by('code')
        elif account_type == 'corriente':
            # Cuentas corrientes: bancos (104) y otros (10 pero no 101)
            account_set = AccountingAccount.objects.filter(
                Q(code__startswith='104') | 
                (Q(code__startswith='10') & ~Q(code__startswith='101'))
            ).order_by('code')
        else:
            account_set = AccountingAccount.objects.none()
        
        for account in account_set:
            accounts.append({
                'pk': account.pk,
                'code': account.code,
                'description': account.description
            })
        
        return JsonResponse({
            'success': True,
            'accounts': accounts
        }, status=HTTPStatus.OK)
    
    return JsonResponse({'success': False, 'error': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def new_entity(request):
    if request.method == 'POST':
        _entity_name = request.POST.get('entity-name', '')
        _entity_type = request.POST.get('entity-type', '')
        _entity_subsidiary = request.POST.get('entity-subsidiary', '')
        _entity_account_code = request.POST.get('entity-account-code', '')
        _entity_account_number = request.POST.get('entity-account-number', '')
        _entity_initial = request.POST.get('entity-initial', '0.00')

        if not _entity_type:
            data = {'error': 'Debe seleccionar un tipo de cuenta'}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        if _entity_type == 'caja' and not _entity_subsidiary:
            data = {'error': 'Debe seleccionar una sucursal para cuentas de caja'}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        try:
            accounting_account_obj = AccountingAccount.objects.get(code=str(_entity_account_code))
        except AccountingAccount.DoesNotExist:
            data = {'error': 'La cuenta contable seleccionada no existe'}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        subsidiary_obj = None
        if _entity_type == 'caja' and _entity_subsidiary:
            try:
                subsidiary_obj = Subsidiary.objects.get(id=int(_entity_subsidiary))
            except Subsidiary.DoesNotExist:
                data = {'error': 'La sucursal seleccionada no existe'}
                response = JsonResponse(data)
                response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
                return response

        try:
            initial_value = decimal.Decimal(_entity_initial) if _entity_initial else decimal.Decimal('0.00')
        except (ValueError, decimal.InvalidOperation):
            initial_value = decimal.Decimal('0.00')

        try:
            cash_obj = Cash(
                name=str(_entity_name.upper()),
                subsidiary=subsidiary_obj,
                account_number=str(_entity_account_number) if _entity_account_number else '',
                accounting_account=accounting_account_obj,
                initial=initial_value,
            )
            cash_obj.save()
        except DatabaseError as e:
            data = {'error': str(e)}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        cash_set = Cash.objects.all().order_by('name')
        tpl = loader.get_template('accounting/account_grid_list.html')
        context = ({'cash_set': cash_set, })
        return JsonResponse({
            'message': 'Guardado con exito.',
            'grid': tpl.render(context),
        }, status=HTTPStatus.OK)

    return JsonResponse({'error': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def get_entity(request):
    if request.method == 'GET':
        pk = request.GET.get('pk', '')
        try:
            cash_obj = Cash.objects.get(id=pk)
            account_code = cash_obj.accounting_account.code if cash_obj.accounting_account else ''
            
            # Determinar tipo de cuenta
            entity_type = ''
            if account_code.startswith('101'):
                entity_type = 'caja'
            elif account_code.startswith('104') or (account_code.startswith('10') and not account_code.startswith('101')):
                entity_type = 'corriente'
            
            entity_data = {
                'pk': cash_obj.pk,
                'name': cash_obj.name,
                'account_number': cash_obj.account_number or '',
                'account_code': account_code,
                'account_pk': cash_obj.accounting_account.pk if cash_obj.accounting_account else None,
                'subsidiary_id': cash_obj.subsidiary.id if cash_obj.subsidiary else None,
                'subsidiary_name': cash_obj.subsidiary.name if cash_obj.subsidiary else '',
                'initial': str(cash_obj.initial),
                'type': entity_type
            }
            
            return JsonResponse({'obj': json.dumps([entity_data])}, status=HTTPStatus.OK)
        except Cash.DoesNotExist:
            return JsonResponse({'error': 'Entidad no encontrada'}, status=HTTPStatus.NOT_FOUND)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def update_entity(request):
    if request.method == 'POST':
        _entity_id = request.POST.get('entity', '')
        _entity_name = request.POST.get('entity-name', '')
        _entity_type = request.POST.get('entity-type', '')
        _entity_subsidiary = request.POST.get('entity-subsidiary', '')
        _entity_account_code = request.POST.get('entity-account-code', '')
        _entity_account_number = request.POST.get('entity-account-number', '')

        try:
            cash_obj = Cash.objects.get(id=int(_entity_id))
        except Cash.DoesNotExist:
            data = {'error': 'La entidad no existe'}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        try:
            accounting_account_obj = AccountingAccount.objects.get(code=str(_entity_account_code))
        except AccountingAccount.DoesNotExist:
            data = {'error': 'La cuenta contable seleccionada no existe'}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        subsidiary_obj = None
        if _entity_type == 'caja' and _entity_subsidiary:
            try:
                subsidiary_obj = Subsidiary.objects.get(id=int(_entity_subsidiary))
            except Subsidiary.DoesNotExist:
                data = {'error': 'La sucursal seleccionada no existe'}
                response = JsonResponse(data)
                response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
                return response

        cash_obj.name = _entity_name.upper()
        cash_obj.account_number = str(_entity_account_number) if _entity_account_number else ''
        cash_obj.accounting_account = accounting_account_obj
        cash_obj.subsidiary = subsidiary_obj
        cash_obj.save()

        cash_set = Cash.objects.all().order_by('name')
        tpl = loader.get_template('accounting/account_grid_list.html')
        context = ({'cash_set': cash_set, })

        return JsonResponse({
            'message': 'Cambios guardados con exito.',
            'grid': tpl.render(context),
        }, status=HTTPStatus.OK)

    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def get_initial_balance(request):
    if request.method == 'GET':
        id_cash = request.GET.get('cash', '')
        cash_obj = Cash.objects.get(id=int(id_cash))
        initial_balance = cash_obj.current_balance()

        return JsonResponse({
            'initial_balance': initial_balance,
            'message': 'Codigo de sede recuperado.',
        }, status=HTTPStatus.OK)


def get_cash_date(request):
    if request.method == 'GET':
        pk = request.GET.get('cash_id', '')
        cash_obj = Cash.objects.get(id=pk)
        cash_flow_set = CashFlow.objects.filter(cash=cash_obj, type='A')
        _date = ''
        if cash_flow_set.count() > 0:
            last_cash_flow_obj = cash_flow_set.last()
            _date = last_cash_flow_obj.transaction_date.strftime("%Y-%m-%d")

        return JsonResponse({'cash_date': _date}, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def new_bank_transaction(request):
    if request.method == 'POST':
        _bank = request.POST.get('bank-cash')
        _operation = request.POST.get('bank-operation-type')
        _date = request.POST.get('bank-operation-date')
        _total = decimal.Decimal(request.POST.get('bank-total'))
        _code = request.POST.get('bank-operation-code')
        _description = request.POST.get('bank-description')

        bank_obj = Cash.objects.get(id=int(_bank))

        if _total <= 0:
            data = {'error': "Monto incorrecto"}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)

        if _operation == '1':  # deposit
            _type = 'D'
        elif _operation == '2':  # withdrawal
            _type = 'R'
        elif _operation == '3':  # Purchase
            _type = 'R'
        elif _operation == '4':  # Bank withdrawal
            _type = 'R'

        cash_flow_obj = CashFlow(
            transaction_date=_date,
            cash=bank_obj,
            description=_description,
            total=_total,
            operation_type=_operation,
            operation_code=_code,
            user=user_obj,
            type=_type)
        cash_flow_obj.save()

        return JsonResponse({
            'message': 'Operación registrada con exito.',
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def new_cash_disbursement(request):
    if request.method == 'POST':
        _cash = request.POST.get('disbursement-cash')
        _date = request.POST.get('operation-date')
        _total = decimal.Decimal(request.POST.get('disbursement-total').replace(',', ''))
        _description = request.POST.get('disbursement-description')
        _operation_method = request.POST.get('operationMethod')
        client = request.POST.get('client-id', '0')
        _igv = request.POST.get('igv', '0.00')
        _sub_total = request.POST.get('subtotal', '0.00')
        _document_type = request.POST.get('document-type', 'O')
        _serial = request.POST.get('serial', '0000')
        _number = request.POST.get('number', '0')
        _observation = request.POST.get('observation', '')

        cash_obj = Cash.objects.get(id=int(_cash))

        cash_flow_set = CashFlow.objects.filter(transaction_date__date=_date, cash=cash_obj)
        client_obj = None
        if client and client != '0':
            client_obj = Client.objects.get(id=int(client))

        if cash_flow_set:
            closed = cash_flow_set.filter(type='C')
            if closed:
                data = {'error': "La caja se encuentra cerrada"}
                response = JsonResponse(data)
                response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
                return response
            else:
                user_id = request.user.id
                user_obj = User.objects.get(id=user_id)

                # Si hay observaciones, agregarlas a la descripción
                if _observation:
                    _description = f"{_description} - {_observation}"

                cash_flow_obj = CashFlow(
                    transaction_date=_date,
                    cash=cash_obj,
                    description=_description,
                    total=_total,
                    operation_type='0',
                    igv=decimal.Decimal(_igv.replace(',', '')) if _igv else decimal.Decimal('0.00'),
                    subtotal=decimal.Decimal(_sub_total.replace(',', '')) if _sub_total else decimal.Decimal('0.00'),
                    user=user_obj,
                    type=_operation_method,
                    client=client_obj,
                    document_type_attached=_document_type,
                    serial=_serial,
                    n_receipt=int(_number) if _number and _number.isdigit() else 0
                )
                cash_flow_obj.save()

        else:
            data = {'error': "Caja sin aperturar"}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        return JsonResponse({
            'message': 'Operación registrada con exito.',
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def get_cash_flow_for_edit(request):
    """Obtiene los datos de un movimiento de caja para editar"""
    if request.method == 'GET':
        cash_flow_id = request.GET.get('cash_flow_id', '')
        try:
            cash_flow_obj = CashFlow.objects.get(id=int(cash_flow_id))
            
            # No permitir editar aperturas o cierres
            if cash_flow_obj.type in ['A', 'C']:
                return JsonResponse({
                    'error': 'No se puede editar una apertura o cierre de caja'
                }, status=HTTPStatus.BAD_REQUEST)
            
            data = {
                'id': cash_flow_obj.id,
                'description': cash_flow_obj.description,
                'total': str(cash_flow_obj.total),
                'subtotal': str(cash_flow_obj.subtotal),
                'igv': str(cash_flow_obj.igv),
                'transaction_date': cash_flow_obj.transaction_date.strftime('%Y-%m-%d'),
                'type': cash_flow_obj.type,
                'client_id': cash_flow_obj.client.id if cash_flow_obj.client else None,
                'document_type': cash_flow_obj.document_type_attached or 'O',
                'serial': cash_flow_obj.serial or '0000',
                'n_receipt': cash_flow_obj.n_receipt or 0,
            }
            
            return JsonResponse({
                'success': True,
                'data': data
            }, status=HTTPStatus.OK)
        except CashFlow.DoesNotExist:
            return JsonResponse({
                'error': 'Movimiento no encontrado'
            }, status=HTTPStatus.NOT_FOUND)
    return JsonResponse({'error': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def update_cash_flow(request):
    """Actualiza un movimiento de caja"""
    if request.method == 'POST':
        cash_flow_id = request.POST.get('cash_flow_id', '')
        description = request.POST.get('description', '')
        total = request.POST.get('total', '0')
        subtotal = request.POST.get('subtotal', '0')
        igv = request.POST.get('igv', '0')
        transaction_date = request.POST.get('transaction_date', '')
        client_id = request.POST.get('client_id', '0')
        document_type = request.POST.get('document_type', 'O')
        serial = request.POST.get('serial', '0000')
        n_receipt = request.POST.get('n_receipt', '0')
        
        try:
            cash_flow_obj = CashFlow.objects.get(id=int(cash_flow_id))
            
            # No permitir editar aperturas o cierres
            if cash_flow_obj.type in ['A', 'C']:
                return JsonResponse({
                    'error': 'No se puede editar una apertura o cierre de caja'
                }, status=HTTPStatus.BAD_REQUEST)
            
            # Verificar que la caja no esté cerrada
            cash_obj = cash_flow_obj.cash
            cash_flow_set = CashFlow.objects.filter(
                cash=cash_obj,
                transaction_date__date=transaction_date
            )
            closed = cash_flow_set.filter(type='C')
            if closed.exists():
                return JsonResponse({
                    'error': 'No se puede editar un movimiento de una caja cerrada'
                }, status=HTTPStatus.BAD_REQUEST)
            
            # Actualizar datos
            cash_flow_obj.description = description
            cash_flow_obj.total = decimal.Decimal(total.replace(',', ''))
            cash_flow_obj.subtotal = decimal.Decimal(subtotal.replace(',', ''))
            cash_flow_obj.igv = decimal.Decimal(igv.replace(',', ''))
            cash_flow_obj.transaction_date = datetime.strptime(transaction_date, '%Y-%m-%d')
            cash_flow_obj.document_type_attached = document_type
            cash_flow_obj.serial = serial
            cash_flow_obj.n_receipt = int(n_receipt) if n_receipt and n_receipt.isdigit() else 0
            
            if client_id and client_id != '0':
                client_obj = Client.objects.get(id=int(client_id))
                cash_flow_obj.client = client_obj
            else:
                cash_flow_obj.client = None
            
            cash_flow_obj.save()
            
            return JsonResponse({
                'message': 'Movimiento actualizado con éxito.',
                'success': True
            }, status=HTTPStatus.OK)
        except CashFlow.DoesNotExist:
            return JsonResponse({
                'error': 'Movimiento no encontrado'
            }, status=HTTPStatus.NOT_FOUND)
        except Exception as e:
            return JsonResponse({
                'error': str(e)
            }, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    return JsonResponse({'error': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def cancel_cash_flow(request):
    """Anula un movimiento de caja creando un movimiento inverso"""
    if request.method == 'POST':
        cash_flow_id = request.POST.get('cash_flow_id', '')
        reason = request.POST.get('reason', '')
        
        try:
            cash_flow_obj = CashFlow.objects.get(id=int(cash_flow_id))
            
            # No permitir anular aperturas o cierres
            if cash_flow_obj.type in ['A', 'C']:
                return JsonResponse({
                    'error': 'No se puede anular una apertura o cierre de caja'
                }, status=HTTPStatus.BAD_REQUEST)
            
            # Verificar que la caja no esté cerrada
            cash_obj = cash_flow_obj.cash
            transaction_date = cash_flow_obj.transaction_date.date()
            cash_flow_set = CashFlow.objects.filter(
                cash=cash_obj,
                transaction_date__date=transaction_date
            )
            closed = cash_flow_set.filter(type='C')
            if closed.exists():
                return JsonResponse({
                    'error': 'No se puede anular un movimiento de una caja cerrada'
                }, status=HTTPStatus.BAD_REQUEST)
            
            user_id = request.user.id
            user_obj = User.objects.get(id=user_id)
            
            # Crear movimiento inverso
            inverse_type = 'E' if cash_flow_obj.type == 'S' else 'S'
            description = f'ANULACIÓN: {cash_flow_obj.description}'
            if reason:
                description += f' - Motivo: {reason}'
            
            cash_flow_cancel_obj = CashFlow(
                transaction_date=cash_flow_obj.transaction_date,
                cash=cash_obj,
                description=description,
                total=cash_flow_obj.total,
                subtotal=cash_flow_obj.subtotal,
                igv=cash_flow_obj.igv,
                operation_type='0',
                user=user_obj,
                type=inverse_type,
                client=cash_flow_obj.client
            )
            cash_flow_cancel_obj.save()
            
            return JsonResponse({
                'message': 'Movimiento anulado con éxito.',
                'success': True
            }, status=HTTPStatus.OK)
        except CashFlow.DoesNotExist:
            return JsonResponse({
                'error': 'Movimiento no encontrado'
            }, status=HTTPStatus.NOT_FOUND)
        except Exception as e:
            return JsonResponse({
                'error': str(e)
            }, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    return JsonResponse({'error': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def get_bank_control_list(request):
    if request.method == 'GET':
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")

        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        other_subsidiary_set = Subsidiary.objects.exclude(id=subsidiary_obj.id)

        cash_set = Cash.objects.filter(subsidiary=subsidiary_obj)
        only_bank_set = cash_set.filter(accounting_account__code__startswith='1041')
        ours_cash_set = Cash.objects.filter(accounting_account__code__startswith='101')
        only_other_bank_set = Cash.objects.filter(accounting_account__code__startswith='1041').exclude(
            subsidiary=subsidiary_obj)

        return render(request, 'accounting/banking_list.html', {
            'formatdate': formatdate,
            'subsidiary_obj': subsidiary_obj,
            'only_bank_set': only_bank_set,
            'ours_cash_set': ours_cash_set,
            'other_subsidiary_set': other_subsidiary_set,
            'only_other_bank_set': only_other_bank_set,
            'choices_operation_types': CashFlow._meta.get_field('operation_type').choices,
        })
    elif request.method == 'POST':
        id_cash = int(request.POST.get('cash'))
        start_date = str(request.POST.get('start-date'))
        end_date = str(request.POST.get('end-date'))

        if start_date == end_date:
            cash_flow_set = CashFlow.objects.filter(transaction_date__date=start_date, cash__id=id_cash).order_by(
                'transaction_date')
        else:
            cash_flow_set = CashFlow.objects.filter(transaction_date__date__range=[start_date, end_date],
                                                    cash__id=id_cash).order_by('transaction_date')
        inputs_set = cash_flow_set.filter(type='D').values('cash').annotate(totals=Sum('total'))
        outputs_set = cash_flow_set.filter(type='R').values('cash').annotate(totals=Sum('total'))
        transfers_set = cash_flow_set.filter(type='T').values('cash').annotate(totals=Sum('total'))
        inputs = 0
        if inputs_set:
            inputs = inputs_set.aggregate(r=Coalesce(Sum('total'), 0))['r']
        outputs = 0
        if outputs_set:
            outputs = outputs_set.aggregate(r=Coalesce(Sum('total'), 0))['r']
        transfers = 0
        if transfers_set:
            transfers = transfers_set.aggregate(r=Coalesce(Sum('total'), 0))

        current_balance = inputs - outputs

        has_rows = False
        if cash_flow_set:
            has_rows = True
        else:
            data = {'error': "No hay operaciones registradas"}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        tpl = loader.get_template('accounting/banking_grid_list.html')
        context = ({
            'cash_flow_set': cash_flow_set,
            'has_rows': has_rows,
            'inputs': '{:,}'.format(round(float(inputs), 2)),
            'outputs': '{:,}'.format(round(float(outputs), 2)),
            'transfers': transfers,
            # 'current_balance': Cash.objects.get(id=id_cash).current_balance()
            'current_balance': '{:,}'.format(round(float(current_balance), 2)),
        })
        return JsonResponse({
            'grid': tpl.render(context, request),
        }, status=HTTPStatus.OK)


def new_transfer_bank(request):
    if request.method == 'POST':

        _subsidiary_origin = request.POST.get('transfer-subsidiary-origin')
        _bank_origin = request.POST.get('transfer-bank-origin')
        _subsidiary_destiny = request.POST.get('transfer-subsidiary-destiny')
        _bank_destiny = request.POST.get('transfer-bank-destiny')

        _total = decimal.Decimal(request.POST.get('transfer-total'))
        _description = request.POST.get('transfer-description')
        _operation_code = request.POST.get('transfer-operation-code')
        _date = request.POST.get('transfer-date')

        bank_origin_obj = Cash.objects.get(id=int(_bank_origin))
        bank_destiny_obj = Cash.objects.get(id=int(_bank_destiny))

        if _total <= 0:
            data = {'error': "Monto incorrecto"}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)

        cash_transfer_obj = CashTransfer(status='A')
        cash_transfer_obj.save()

        cash_transfer_route_origin_obj = CashTransferRoute(
            cash_transfer=cash_transfer_obj,
            cash=bank_origin_obj,
            type='O'
        )
        cash_transfer_route_origin_obj.save()

        cash_transfer_route_input_obj = CashTransferRoute(
            cash_transfer=cash_transfer_obj,
            cash=bank_destiny_obj,
            type='D'
        )
        cash_transfer_route_input_obj.save()

        cash_transfer_action_obj = CashTransferAction(
            cash_transfer=cash_transfer_obj,
            user=user_obj,
            operation='E',
            register_date=_date,
        )
        cash_transfer_action_obj.save()

        cash_flow_output_obj = CashFlow(
            transaction_date=_date,
            cash=bank_origin_obj,
            description=_description,
            total=_total,
            operation_type='5',
            operation_code=_operation_code,
            user=user_obj,
            cash_transfer=cash_transfer_obj,
            type='R')
        cash_flow_output_obj.save()

        cash_flow_input_obj = CashFlow(
            transaction_date=_date,
            cash=bank_destiny_obj,
            description=_description,
            total=_total,
            operation_type='5',
            operation_code=_operation_code,
            user=user_obj,
            type='D')
        cash_flow_input_obj.save()

        return JsonResponse({
            'message': 'Operación registrada con exito.',
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)




def get_cash_report(request):
    if request.method == 'GET':
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")

        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        subsidiary_obj = get_subsidiary_by_user(user_obj)

        cash_set = Cash.objects.filter(subsidiary=subsidiary_obj)
        only_cash_set = cash_set.filter(accounting_account__code__startswith='101')

        cash_all_set = Cash.objects.filter(accounting_account__code__startswith='101').exclude(
            subsidiary=subsidiary_obj)

        accounts_banks_set = Cash.objects.filter(accounting_account__code__startswith='104')

        return render(request, 'accounting/cash_queries.html', {
            'formatdate': formatdate,
            'only_cash_set': only_cash_set,
            'cash_all_set': cash_all_set,
            'accounts_banks_set': accounts_banks_set,
            'choices_operation_types': CashFlow._meta.get_field('operation_type').choices,
        })


def get_cash_by_dates(request):
    if request.method == 'GET':
        cash_id = request.GET.get('cash_id', '')
        start_date = request.GET.get('start-date')
        end_date = request.GET.get('end-date')
        cash_flow_set = CashFlow.objects.filter(transaction_date__date__range=[start_date, end_date],
                                                cash__id=cash_id, type='A').order_by('transaction_date')

    return JsonResponse({
        'grid': get_dict_cash(cash_flow_set),
    }, status=HTTPStatus.OK)


def get_dict_cash(cash_flow_set):
    sum_total_inputs_dates = 0
    sum_total_outputs_dates = 0
    sum_total_balance_dates = 0
    dictionary = []
    for g in cash_flow_set:
        _return_inputs = g.return_inputs()
        _return_outputs = g.return_outputs()
        _return_balance = g.return_balance()
        sum_total_inputs_dates = sum_total_inputs_dates + _return_inputs
        sum_total_outputs_dates = sum_total_outputs_dates + _return_outputs
        sum_total_balance_dates = sum_total_balance_dates + _return_balance
        header = {
            'cash': g.cash,
            'date': g.transaction_date,
            'rowspan': g.return_roses(),
            'sum_total_in': str(round(_return_inputs, 2)).replace(',', '.'),
            'sum_total_outs': str(round(_return_outputs, 2)).replace(',', '.'),
            'sum_total_balance': str(round(g.return_balance(), 2)).replace(',', '.'),
            'body': []
        }

        transaction_date = g.transaction_date.date()
        flow_set = CashFlow.objects.filter(cash=g.cash, transaction_date__date=transaction_date)
        other_details = flow_set.exclude(type__in=['A', 'C']).order_by('id')
        first_detail = flow_set.filter(type='A')
        last_detail = flow_set.filter(type='C')

        # details = first_detail.union(other_details)
        # details = details.union(last_detail)
        if first_detail:
            body = add_cash_flow_to_dictionary(first_detail.first())
            header.get('body').append(body)
        for cf in other_details:
            body = add_cash_flow_to_dictionary(cf)
            header.get('body').append(body)
        if last_detail:
            body = add_cash_flow_to_dictionary(last_detail.last())
            header.get('body').append(body)
        dictionary.append(header)

    tpl = loader.get_template('accounting/cash_queries_grid.html')
    context = ({
        'dictionary': dictionary,
        'rowspan': len(dictionary),
        'sum_total_inputs_dates': sum_total_inputs_dates,
        'sum_total_outputs_dates': sum_total_outputs_dates,
        'sum_total_balance_dates': sum_total_balance_dates,

    })
    return tpl.render(context)


def add_cash_flow_to_dictionary(cf):
    body = {
        'id': cf.id,
        'date': cf.transaction_date,
        'description': cf.description,
        'serial': cf.serial,
        'nro': cf.n_receipt,
        'document_type': cf.get_document_type_attached_display(),
        'type': cf.get_type_display(),
        'igv': str(round(cf.igv, 2)).replace(',', '.'),
        'subtotal': str(round(cf.subtotal, 2)).replace(',', '.'),
        'total': str(round(cf.total, 2)).replace(',', '.'),
        'order_set': [],
        'user': cf.user,
        'operation_type': cf.get_operation_type_display(),
        'rowspan': cf.return_roses()
    }
    o = cf.order
    if o:
        order_set = {
            'id': o.id,
            'type': o.get_type_display(),
            'client': o.client.names,
            'date': o.create_at,
            'distribution_mobil': [],
            'order_detail_set': [],
            'status': o.get_status_display(),
            'total': o.total
        }
        if o.distribution_mobil:
            license_plate = '-'
            pilot = '-'
            license_plate = o.distribution_mobil.truck.license_plate
            pilot = o.distribution_mobil.pilot.full_name
            distribution_mobil = {
                'license_plate': license_plate,
                'pilot': pilot,
            }
            order_set.get('distribution_mobil').append(distribution_mobil)

        for d in OrderDetail.objects.filter(order=o):
            order_detail = {
                'id': d.id,
                'product': d.product.name,
                'unit': d.unit.name,
                'quantity_sold': d.quantity_sold,
                'price_unit': d.price_unit,
                'multiply': d.multiply,
                'return_loan': d.return_loan(),
                'repay_loan': d.repay_loan(),
                'repay_loan_with_vouchers': d.repay_loan_with_vouchers(),
            }
            order_set.get('order_detail_set').append(order_detail)
        body.get('order_set').append(order_set)
    return body


def update_transaction_date_in_cash_flow(request):
    if request.method == 'POST':
        current_cash_flow = int(request.POST.get('cash-flow'))
        current_date_text = str(request.POST.get('cash-flow-current-date'))
        new_date_text = str(request.POST.get('cash-flow-new-date'))
        reason_text = str(request.POST.get('reason-text')).strip()
        current_cash_flow_obj = CashFlow.objects.get(id=current_cash_flow)
        cash_obj = current_cash_flow_obj.cash
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)

        current_date = datetime.strptime(current_date_text, '%Y-%m-%d')
        new_date = datetime.strptime(new_date_text, '%Y-%m-%d')

        if new_date < current_date:
            try:
                new_cash_flow_open = CashFlow.objects.get(cash=cash_obj, transaction_date__date=new_date.date(),
                                                          type='A')
            except CashFlow.DoesNotExist:
                data = {'error': 'No se encontro una caja en la fecha especificada.'}
                response = JsonResponse(data)
                response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
                return response

            current_cash_flow_obj.transaction_date = new_date
            current_cash_flow_obj.save()
            scan_and_reassign_cash_flow(cash_obj, new_cash_flow_open)

        elif new_date > current_date:
            try:
                current_cash_flow_open = CashFlow.objects.get(cash=cash_obj, transaction_date__date=current_date.date(),
                                                              type='A')
            except CashFlow.DoesNotExist:
                data = {'error': 'No se encontro una caja en la fecha especificada.'}
                response = JsonResponse(data)
                response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
                return response
            current_cash_flow_obj.transaction_date = new_date
            current_cash_flow_obj.save()

            scan_and_reassign_cash_flow(cash_obj, current_cash_flow_open)

        # cash_flow_log_obj = CashFlowLog(cash_flow=current_cash_flow_obj, user=user_obj, reason=reason_text)
        # cash_flow_log_obj.save()

        start_date = str(request.POST.get('query-start-date'))
        end_date = str(request.POST.get('query-end-date'))
        cash_flow_set = CashFlow.objects.filter(transaction_date__date__range=[start_date, end_date],
                                                cash__id=cash_obj.id, type='A').order_by('transaction_date')
        return JsonResponse({
            'success': True,
            'message': 'El cliente se asocio correctamente.',
            'grid': get_dict_cash(cash_flow_set),
            # 'grid': get_dict_orders(order_set, client_obj=client_obj, is_pdf=False),
        })
    return JsonResponse({'error': True, 'message': 'Error de peticion.'})


def scan_and_reassign_cash_flow(cash_obj=None, cash_flow_open=None):
    last_cash_flow_open = cash_flow_open.return_last_cash_open()

    cash_flow_set = CashFlow.objects.filter(
        transaction_date__date__range=[cash_flow_open.transaction_date.date(),
                                       last_cash_flow_open.transaction_date.date()],
        cash=cash_obj, type='A'
    ).order_by('transaction_date')
    cf_total = cash_flow_open.total
    for cf in cash_flow_set:
        cfo = CashFlow.objects.get(cash=cash_obj, transaction_date__date=cf.transaction_date.date(), type='A')
        cfo.total = cf_total
        cfo.save()
        cf_inputs = cf.return_inputs()
        cf_ouputs = cf.return_outputs()
        cf_total = cfo.total + cf_inputs + cf_ouputs
        cfc_set = CashFlow.objects.filter(cash=cash_obj, transaction_date__date=cf.transaction_date.date(), type='C')
        if cfc_set:
            cfc = cfc_set.last()
            cfc.total = cf_total
            cfc.save()


def update_description_cash(request):
    if request.method == 'GET':
        cash_flow_id = int(request.GET.get('cash_flow_id'))
        description = str(request.GET.get('description'))

        cash_flow_obj = CashFlow.objects.get(id=cash_flow_id)
        cash_flow_obj.description = description
        cash_flow_obj.save()

        return JsonResponse({
            'success': True,
        })
    return JsonResponse({'error': True, 'message': 'Error de peticion.'})


def get_modal_edit(request):
    if request.method == 'GET':
        pk = int(request.GET.get('pk'))

        cash_flow_obj = CashFlow.objects.get(id=pk)

        tpl = loader.get_template('accounting/modal_edit_bank.html')
        context = ({
            'c': cash_flow_obj,
        })

        return JsonResponse({
            'grid': tpl.render(context),
            'success': True,
        })
    return JsonResponse({'error': True, 'message': 'Error de peticion.'})


def update_description_and_date_cash_bank(request):
    if request.method == 'GET':
        cash_flow_id = int(request.GET.get('cash_flow_id'))
        description = str(request.GET.get('description'))
        date = str(request.GET.get('date'))

        cash_flow_obj = CashFlow.objects.get(id=cash_flow_id)
        cash_flow_obj.description = description
        cash_flow_obj.transaction_date = date
        cash_flow_obj.save()

        return JsonResponse({
            'success': 'Cambios realizados con éxito',
        })
    return JsonResponse({'error': True, 'message': 'Error de peticion.'})


def get_graphic_cash_set_vs_purchase(request):
    if request.method == 'GET':
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")
        user_id = request.user.id
        user_obj = User.objects.get(pk=int(user_id))
        subsidiary_obj = get_subsidiary_by_user(user_obj)

        return render(request, 'accounting/get_graphic_purchase_cash.html', {
            'formatdate': formatdate,
            'subsidiary_obj': subsidiary_obj,
        })

    elif request.method == 'POST':
        date_initial = str(request.POST.get('date_initial'))
        date_final = str(request.POST.get('date_final'))
        array1 = []
        array2 = []
        sum_total = 0
        for s in Subsidiary.objects.all():
            # p = PurchaseDetail.objects.filter(purchase__subsidiary_id=s.id, purchase__status='A',
            # purchase__purchase_date__range=(date_initial, date_final)).values( 'purchase__purchase_date').annotate(
            # total=Sum("id", field="price_unit * quantity"))

            # COMPRAS

            p = PurchaseDetail.objects.filter(purchase__subsidiary_id=s.id, purchase__status='A',
                                              purchase__purchase_date__range=(date_initial, date_final)).values(
                'purchase__subsidiary__name').annotate(total=Sum(F('price_unit') * F('quantity')))

            if p.exists():
                p_obj = p[0]
                sum_total = p_obj['total']
                purchase_dict = {
                    'label': s.name,
                    'y': float(round(sum_total, 2))
                }
            else:
                purchase_dict = {
                    'label': s.name,
                    'y': float(0.00)
                }

            array2.append(purchase_dict)
            # GASTOS
            cs = CashFlow.objects.filter(cash__subsidiary_id=s.id, type='S',
                                         transaction_date__range=(
                                             date_initial, date_final)).aggregate(
                r=Coalesce(Sum('total'), 0))
            cash_dict = {
                'label': s.name,
                'y': float(cs['r'])
            }
            array1.append(cash_dict)

        tpl = loader.get_template('accounting/get_report_graphic_purchase_cash.html')
        context = ({
            'purchase_total': array1,
            'cash_total': array2,
        })
        return JsonResponse({
            'success': True,
            'form': tpl.render(context, request),
        })


def get_report_employees_salary(request):
    user_id = request.user.id
    user_obj = User.objects.get(id=user_id)
    subsidiary_obj = get_subsidiary_by_user(user_obj)

    if request.method == 'GET':
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")
        array_month = ((1, 'Enero'), (2, 'Febrero'), (3, 'Marzo'), (4, 'Abril'), (5, 'Mayo'), (6, 'Junio'),
                       (7, 'Julio'), (8, 'Agosto'), (9, 'Setiembre'),
                       (10, 'Octubre'), (11, 'Noviembre'), (12, 'Diciembre'))
        year = my_date.year

        return render(request, 'accounting/get_report_employees_salary.html', {
            'formatdate': formatdate,
            'array_month': array_month,
            'year': year,
            'subsidiary_obj': subsidiary_obj,
        })

    elif request.method == 'POST':
        month = int(request.POST.get('month'))
        year = int(request.POST.get('year'))
        worker_set = Worker.objects.filter(situation__in=[1, 2, 3]).order_by('-employee__paternal_last_name')
        cash_set = Cash.objects.filter(subsidiary=subsidiary_obj, accounting_account__code__startswith='101')
        cash_deposit_set = Cash.objects.filter(subsidiary=subsidiary_obj, accounting_account__code__startswith='104')

        context_dict = get_dict_salaries(worker_set=worker_set, month=month, year=year)
        salary_dict = context_dict.get('salary_dict')
        total_salary = context_dict.get('total_salary')
        if total_salary > 0:
            decimal_total_salary = '{:,}'.format(
                total_salary.quantize(decimal.Decimal('0.00'), rounding=decimal.ROUND_HALF_EVEN)),
        else:
            decimal_total_salary = total_salary
        tpl = loader.get_template('accounting/get_report_employees_salary_grid.html')
        context = ({
            'workers': worker_set,
            'choices_account': cash_set,
            'choices_account_bank': cash_deposit_set,
            'salary_dict': salary_dict,
            'total_salary': decimal_total_salary,
            'month': month
        })
        return JsonResponse({
            'grid': tpl.render(context, request),
            # 'grid': get_dict_salaries(worker_set=worker_set, month=month)
        }, status=HTTPStatus.OK)


def get_dict_salaries(worker_set, month, year):
    dict = []
    total_salary = 0
    for w in worker_set:

        names = ''
        paternal_name = ''
        maternal_name = ''
        if w.employee.names is not None:
            names = w.employee.names.upper()
        if w.employee.paternal_last_name is not None:
            paternal_name = w.employee.paternal_last_name.upper()
        if w.employee.maternal_last_name is not None:
            maternal_name = w.employee.maternal_last_name.upper()

        new = {
            'id': w.id,
            'names': names + ' ' + paternal_name + ' ' + maternal_name,
            'salary_initial': '{:,}'.format(
                w.initial_basic_remuneration.quantize(decimal.Decimal('0.00'), rounding=decimal.ROUND_HALF_EVEN)),
            'salary_set': [],
            'salary_reward_set': []
        }
        salary = ''
        salary_reward = ''

        for s in w.salary_set.all():
            if month == s.month and year == s.year:
                if s.type == 'S':
                    salary = {
                        'id': s.id,
                        'year': s.year,
                        'month': s.month,
                        'cash_flow_set': [],
                        'date': s.created_at,
                        'type': s.type
                    }
                    for c in CashFlow.objects.filter(id=s.cash_flow_id):
                        cod = '-'
                        if c.operation_code is not None:
                            cod = c.operation_code
                        cash_flow_salary = {
                            'id': c.id,
                            'salary_pay': '{:,}'.format(
                                c.total.quantize(decimal.Decimal('0.00'), rounding=decimal.ROUND_HALF_EVEN)),
                            'cash': c.cash.name,
                            'date_pay': c.transaction_date,
                            'cod': cod,
                        }
                        total_salary += c.total
                        salary.get('cash_flow_set').append(cash_flow_salary)
                elif s.type == 'G':
                    salary_reward = {
                        'id': s.id,
                        'year': s.year,
                        'month': s.month,
                        'cash_flow_set': [],
                        'date': s.created_at,
                        'type': s.type
                    }
                    for c in CashFlow.objects.filter(id=s.cash_flow_id):
                        cod = '-'
                        if c.operation_code is not None:
                            cod = c.operation_code
                        cash_flow_reward = {
                            'id': c.id,
                            'salary_pay': '{:,}'.format(
                                c.total.quantize(decimal.Decimal('0.00'), rounding=decimal.ROUND_HALF_EVEN)),
                            'cash': c.cash.name,
                            'date_pay': c.transaction_date,
                            'cod': cod,
                        }
                        total_salary += c.total
                        salary_reward.get('cash_flow_set').append(cash_flow_reward)

        new.get('salary_set').append(salary)
        new.get('salary_reward_set').append(salary_reward)
        dict.append(new)

    context = ({
        'salary_dict': dict,
        'total_salary': total_salary,
    })
    return context


def get_salary_pay(request):
    user_id = request.user.id
    user_obj = User.objects.get(id=user_id)
    subsidiary_obj = get_subsidiary_by_user(user_obj)
    worker_id = request.GET.get('worker_id', '')
    type_pay = request.GET.get('type', '')
    month = request.GET.get('month', '')
    year = request.GET.get('year', '')
    worker_obj = Worker.objects.get(id=int(worker_id))
    cash_set = Cash.objects.filter(subsidiary=subsidiary_obj, accounting_account__code__startswith='101')
    cash_deposit_set = Cash.objects.filter(subsidiary=subsidiary_obj, accounting_account__code__startswith='104')
    mydate = datetime.now()
    formatdate = mydate.strftime("%Y-%m-%d")
    tpl = loader.get_template('accounting/new_pay_salary.html')
    context = ({
        'choices_payments': TransactionPayment._meta.get_field('type').choices,
        'worker': worker_obj,
        'choices_account': cash_set,
        'choices_account_bank': cash_deposit_set,
        'date': formatdate,
        'month': month,
        'year': year,
        'type': type_pay
    })

    return JsonResponse({
        'grid': tpl.render(context, request),

    }, status=HTTPStatus.OK)


def new_payment_salary(request):
    if request.method == 'POST':
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        salary_initial = str(request.POST.get('salary_initial'))
        type_pay = str(request.POST.get('type'))
        salary_pay = decimal.Decimal(request.POST.get('salary_pay'))

        month = int(request.POST.get('month'))
        year = int(request.POST.get('year'))

        transaction_payment_type = str(request.POST.get('transaction_payment_type'))

        worker_id = int(request.POST.get('worker'))
        worker_obj = Worker.objects.get(id=worker_id)
        cash_flow_date = str(request.POST.get('id_date'))
        cash_flow_transact_date_deposit = str(request.POST.get('id_date_deposit'))
        date_converter = datetime.strptime(cash_flow_transact_date_deposit, '%Y-%m-%d').date()
        formatdate = date_converter.strftime("%d-%m-%y")

        if transaction_payment_type == 'E':
            cash_id = str(request.POST.get('cash_efectivo'))
            cash_obj = Cash.objects.get(id=cash_id)
            cash_flow_description = str(request.POST.get('description_cash'))

            cashflow_obj = CashFlow(
                transaction_date=cash_flow_date,
                document_type_attached='O',
                description=cash_flow_description,
                type='S',
                total=salary_pay,
                cash=cash_obj,
                user=user_obj
            )
            cashflow_obj.save()

            salary_obj = Salary(
                year=year,
                month=month,
                worker=worker_obj,
                cash_flow=cashflow_obj,
                type=type_pay
            )
            salary_obj.save()

        if transaction_payment_type == 'D':
            cash_flow_description = str(request.POST.get('description_deposit'))

            cash_id = str(request.POST.get('id_cash_deposit'))
            cash_obj = Cash.objects.get(id=cash_id)
            code_operation = str(request.POST.get('code_operation'))

            cashflow_obj = CashFlow(
                transaction_date=cash_flow_transact_date_deposit,
                document_type_attached='O',
                description=cash_flow_description,
                type='R',
                operation_code=code_operation,
                total=salary_pay,
                cash=cash_obj,
                user=user_obj
            )
            cashflow_obj.save()

            salary_obj = Salary(
                year=year,
                month=month,
                worker=worker_obj,
                cash_flow=cashflow_obj,
                type=type_pay
            )
            salary_obj.save()

        return JsonResponse({
            'message': 'Pago guardado con exito.',
            'pay': round(salary_pay, 2),
            'pay_date': formatdate,
            # 'grid': get_dict_purchases(purchases_set),

        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def report_tributary(request):
    if request.method == 'GET':
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        my_date = datetime.now()
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        formatdate = my_date.strftime("%Y-%m-%d")

        return render(request, 'accounting/report_tributary.html', {
            'formatdate': formatdate,
            'subsidiary_obj': subsidiary_obj,
        })

    elif request.method == 'POST':
        subsidiaries = [1, 2, 3, 4, 6]
        year = int(request.POST.get('year'))
        tribute_dict = []
        purchase_igv_total = 0
        purchase_base_total = 0
        difference_igv = 0
        mydate = datetime.now()
        formatdate = mydate.strftime("%Y-%m-%d")
        # month = int(request.POST.get('month'))
        # year = int(request.POST.get('year'))
        # year = mydate.year

        month_names = ['ENERO', 'FEBRERO', 'MARZO', 'ABRIL', 'MAYO', 'JUNIO', 'JULIO', 'AGOSTO', 'SETIEMBRE', 'OCTUBRE',
                       'NOVIEMBRE', 'DICIEMBRE']

        purchase_set = ''
        purchases_sum_total = 0

        for i in range(1, 13):

            if year == 2021:

                if i >= 8:

                    sales_base_total = 0
                    sales_igv_total = 0
                    sales_sum_total = 0

                    tribute_set = Tributes.objects.filter(month=i, year=year)

                    if tribute_set.exists():

                        tribute_obj = tribute_set.first()

                        purchase_base_total = tribute_obj.base_total_purchase
                        purchase_igv_total = tribute_obj.igv_total_purchase
                        purchases_sum_total = tribute_obj.total_purchase

                        sales_base_total = tribute_obj.base_total_sales
                        sales_igv_total = tribute_obj.igv_total_sales
                        sales_sum_total = tribute_obj.total_total_sales

                    else:
                        purchase_set = Purchase.objects.filter(
                            subsidiary__id__in=subsidiaries, purchase_date__month=i, purchase_date__year=year,
                            status__in=['S', 'A'], bill_status='C'
                        ).select_related('subsidiary').prefetch_related(
                            Prefetch(
                                'purchasedetail_set', queryset=PurchaseDetail.objects.select_related('unit', 'product')
                            )
                        ).select_related('supplier', 'truck').annotate(
                            sum_total=Subquery(
                                PurchaseDetail.objects.filter(purchase_id=OuterRef('id')).annotate(
                                    return_sum_total=Sum(F('quantity') * F('price_unit'))).values('return_sum_total')[
                                :1]
                            )
                        ).aggregate(Sum('sum_total'))

                        purchases_sum_total = purchase_set['sum_total__sum']

                        if purchases_sum_total is not None:
                            float_purchases_sum_total = float(purchases_sum_total)
                        else:
                            float_purchases_sum_total = 0

                        purchase_base_total = float(decimal.Decimal(float_purchases_sum_total) / decimal.Decimal(1.18))
                        purchase_igv_total = float(float_purchases_sum_total - purchase_base_total)

                        purchase_base_total = purchase_base_total
                        purchase_igv_total = purchase_igv_total
                        purchases_sum_total = float_purchases_sum_total

                    difference_igv = sales_igv_total - purchase_igv_total

                    item = {
                        'month': i,
                        'month_names': month_names[i - 1],

                        'purchase_base_total': '{:,}'.format(round(decimal.Decimal(purchase_base_total), 2)),
                        'purchase_igv_total': '{:,}'.format(round(decimal.Decimal(purchase_igv_total), 2)),
                        'purchases_sum_total': '{:,}'.format(round(decimal.Decimal(purchases_sum_total), 2)),

                        'sale_base_total': '{:,}'.format(round(decimal.Decimal(sales_base_total), 2)),
                        'sale_igv_total': '{:,}'.format(round(decimal.Decimal(sales_igv_total), 2)),
                        'sales_sum_total': '{:,}'.format(round(decimal.Decimal(sales_sum_total), 2)),

                        'difference_igv': '{:,}'.format(round(decimal.Decimal(difference_igv), 2)),
                    }
                    tribute_dict.append(item)

            else:
                sales_base_total = 0
                sales_igv_total = 0
                sales_sum_total = 0

                tribute_set = Tributes.objects.filter(month=i, year=year)

                if tribute_set.exists():

                    tribute_obj = tribute_set.first()

                    purchase_base_total = tribute_obj.base_total_purchase
                    purchase_igv_total = tribute_obj.igv_total_purchase
                    purchases_sum_total = tribute_obj.total_purchase

                    sales_base_total = tribute_obj.base_total_sales
                    sales_igv_total = tribute_obj.igv_total_sales
                    sales_sum_total = tribute_obj.total_total_sales

                else:
                    purchase_set = Purchase.objects.filter(
                        subsidiary__id__in=subsidiaries, purchase_date__month=i, purchase_date__year=year,
                        status__in=['S', 'A'], bill_status='C'
                    ).select_related('subsidiary').prefetch_related(
                        Prefetch(
                            'purchasedetail_set', queryset=PurchaseDetail.objects.select_related('unit', 'product')
                        )
                    ).select_related('supplier', 'truck').annotate(
                        sum_total=Subquery(
                            PurchaseDetail.objects.filter(purchase_id=OuterRef('id')).annotate(
                                return_sum_total=Sum(F('quantity') * F('price_unit'))).values('return_sum_total')[:1]
                        )
                    ).aggregate(Sum('sum_total'))

                    purchases_sum_total = purchase_set['sum_total__sum']

                    if purchases_sum_total is not None:
                        float_purchases_sum_total = float(purchases_sum_total)
                    else:
                        float_purchases_sum_total = 0

                    purchase_base_total = float(decimal.Decimal(float_purchases_sum_total) / decimal.Decimal(1.18))
                    purchase_igv_total = float(float_purchases_sum_total - purchase_base_total)

                    purchase_base_total = purchase_base_total
                    purchase_igv_total = purchase_igv_total
                    purchases_sum_total = float_purchases_sum_total

                difference_igv = sales_igv_total - purchase_igv_total

                item = {
                    'month': i,
                    'month_names': month_names[i - 1],

                    'purchase_base_total': '{:,}'.format(round(decimal.Decimal(purchase_base_total), 2)),
                    'purchase_igv_total': '{:,}'.format(round(decimal.Decimal(purchase_igv_total), 2)),
                    'purchases_sum_total': '{:,}'.format(round(decimal.Decimal(purchases_sum_total), 2)),

                    'sale_base_total': '{:,}'.format(round(decimal.Decimal(sales_base_total), 2)),
                    'sale_igv_total': '{:,}'.format(round(decimal.Decimal(sales_igv_total), 2)),
                    'sales_sum_total': '{:,}'.format(round(decimal.Decimal(sales_sum_total), 2)),

                    'difference_igv': '{:,}'.format(round(decimal.Decimal(difference_igv), 2)),
                }
                tribute_dict.append(item)

        tpl = loader.get_template('accounting/report_tributary_grid.html')
        context = ({
            'tribute_dict': tribute_dict,
        })

        return JsonResponse({
            'grid': tpl.render(context, request),
        }, status=HTTPStatus.OK)


def save_register_tributary(request):
    if request.method == 'GET':
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        mydate = datetime.now()
        formatdate = mydate.strftime("%Y-%m-%d")
        year = mydate.year

        month = int(request.GET.get('month', ''))

        total_buy = request.GET.get('total_buy', '').replace(',', '')
        total_buy_decimal = decimal.Decimal(total_buy)

        base_buy_total = request.GET.get('base_buy_total', '').replace(',', '')
        base_buy_total_decimal = decimal.Decimal(base_buy_total)

        igv_buy_total = request.GET.get('igv_buy_total', '').replace(',', '')
        igv_buy_total_decimal = decimal.Decimal(igv_buy_total)

        float_base_buy_total = float(base_buy_total_decimal)
        float_igv_buy_total = float(igv_buy_total_decimal)
        float_total_buy = float(total_buy_decimal)

        base_sale_total = float(decimal.Decimal(request.GET.get('base_sale_total', '')))
        igv_sale_total = float(decimal.Decimal(request.GET.get('igv_sale_total', '')))
        total_sale = float(decimal.Decimal(request.GET.get('total_sale', '')))

        tribute_exist_set = Tributes.objects.filter(month=month)
        if tribute_exist_set.exists():
            tribute_exist_obj = tribute_exist_set.first()

            tribute_exist_obj.base_total_purchase = float_base_buy_total
            tribute_exist_obj.igv_total_purchase = float_igv_buy_total
            tribute_exist_obj.total_purchase = float_total_buy

            tribute_exist_obj.base_total_sales = base_sale_total
            tribute_exist_obj.igv_total_sales = igv_sale_total
            tribute_exist_obj.total_total_sales = total_sale

            tribute_exist_obj.save()

        else:
            tribute_obj = Tributes(
                year=year,
                month=month,
                base_total_purchase=float_base_buy_total,
                igv_total_purchase=float_igv_buy_total,
                total_purchase=float_total_buy,
                base_total_sales=base_sale_total,
                igv_total_sales=igv_sale_total,
                total_total_sales=total_sale
            )
            tribute_obj.save()

        return JsonResponse({
            'success': True,
            'message': 'Se registro correctamente.',
        })
    return JsonResponse({'error': True, 'message': 'Error de peticion.'})


def get_purchase_list_finances(request):
    user_id = request.user.id
    user_obj = User.objects.get(id=user_id)
    subsidiary_obj = get_subsidiary_by_user(user_obj)
    
    # Obtener filtros de fecha
    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')

    if not start_date and not end_date:
        today = datetime.now().strftime("%Y-%m-%d")
        start_date = today
        end_date = today

    # Filtros base
    filters = {
        'bill_status__in': ['S', 'I'],
        'status__in': ['S', 'A'],
        'bill_number__isnull': False
    }

    # Aplicar filtros de fecha si existen
    if start_date:
        filters['purchase_date__gte'] = start_date
    if end_date:
        filters['purchase_date__lte'] = end_date

    # Optimización: usar select_related para relaciones ForeignKey y prefetch_related para relaciones reversas
    # También usar annotate para verificar si tiene BillPurchase sin consultas adicionales
    purchases_set = Purchase.objects.filter(**filters).select_related(
        'supplier',           # Optimiza acceso a supplier.name y supplier.id
        'client_reference',   # Optimiza acceso a client_reference.names
        'client_reference_entity',  # Optimiza acceso a client_reference_entity.names
        'user'                # Optimiza acceso a user
    ).prefetch_related(
        # Prefetch optimizado para worker_set con employee
        Prefetch(
            'user__worker_set',
            queryset=Worker.objects.select_related('employee').order_by('-id'),
            to_attr='workers_list'
        ),
        # Prefetch para billpurchase_set (relación reversa)
        'billpurchase_set'
    ).annotate(
        # Anotar si tiene BillPurchase para evitar consultas adicionales
        has_bill_purchase=Exists(
            BillPurchase.objects.filter(purchase=OuterRef('pk'))
        )
    ).order_by('-id')
    
    purchase_dict = []
    for p in purchases_set:
        # Obtener nombres de clientes (ya están en memoria gracias a select_related)
        client_reference = p.client_reference.names if p.client_reference else '-'
        client_reference_entity = p.client_reference_entity.names if p.client_reference_entity else '-'
        
        # Verificar si tiene BillPurchase usando la anotación (más rápido que consulta separada)
        has_incomplete = p.has_bill_purchase
        
        # Obtener nombre del empleado de forma optimizada
        # Usar workers_list (to_attr) que ya está precargado con employee
        user_name = '-'
        if p.user:
            # Acceder al atributo workers_list creado por Prefetch con to_attr
            workers_list = getattr(p.user, 'workers_list', None)
            if workers_list:
                # workers_list ya está ordenado por -id, así que el primero es el último
                worker = workers_list[0]
                if worker and worker.employee:
                    user_name = worker.employee.names

        item_purchase = {
            'id': p.id,
            'supplier_id': p.supplier.id,
            'purchase_date': p.purchase_date,
            'bill_number': p.bill_number,
            'supplier_name': p.supplier.name,
            'client_reference': client_reference,
            'client_reference_entity': client_reference_entity,
            'user': user_name,
            'has_incomplete': has_incomplete
        }
        purchase_dict.append(item_purchase)

    return render(request, 'accounting/purchase_list_finances.html', {
        'purchases': purchase_dict,
        'start_date': start_date,
        'end_date': end_date,
    })


def modal_bill_create(request):
    if request.method == 'GET':
        purchases_ids_raw = json.loads(request.GET.get('purchases', '[]'))
        if not isinstance(purchases_ids_raw, list):
            purchases_ids_raw = []
        try:
            purchases_ids_raw = [int(x) for x in purchases_ids_raw]
        except (TypeError, ValueError):
            purchases_ids_raw = []
        purchases_ids = sorted(purchases_ids_raw)
        is_manual_param = request.GET.get('is_manual')
        
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")
        month_start = my_date.replace(day=1).strftime("%Y-%m-%d")
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        
        unit_description = ''
        oc_numbers = []
        all_purchases_ids = []
        purchase_dict = []
        acc_total = 0
        base_total = 0
        igv_total = 0
        quantity_total = 0
        supplier_id = ''
        supplier_name = ''
        supplier_address = ''
        first_address = ''
        delivery_by_purchase = {}
        
        suppliers_set = Supplier.objects.all().order_by('name')
        # Lista de proveedores con dirección para el select en modo OC
        suppliers_with_address = []
        for s in suppliers_set:
            addr = SupplierAddress.objects.filter(supplier=s, type_address='P').first()
            suppliers_with_address.append({
                'id': s.id,
                'name': s.name,
                'address': addr.address if addr else ''
            })

        if purchases_ids:
            is_manual = False
            for p in purchases_ids:
                purchase_obj = Purchase.objects.get(id=p)
                delivery_by_purchase[purchase_obj.id] = (purchase_obj.delivery_address or '').strip()
                purchase_details = PurchaseDetail.objects.filter(purchase=purchase_obj)
                oc_number = purchase_obj.bill_number
                supplier_id = purchase_obj.supplier.id
                supplier_name = purchase_obj.supplier.name
                # Obtener dirección principal P
                addr_obj = SupplierAddress.objects.filter(supplier__id=supplier_id, type_address='P').first()
                supplier_address = addr_obj.address if addr_obj else ''
                
                oc_numbers.append(oc_number)
                all_purchases_ids.append(p)

                item_purchase = {
                    'purchases': all_purchases_ids,
                    'oc_number': oc_numbers,
                    'supplier_id': purchase_obj.supplier.id,
                    'supplier_name': purchase_obj.supplier.name,
                    'details': []
                }

                for pd in purchase_details:
                    product_id = pd.product.id
                    unit_id = pd.unit.id
                    price_unit = round(pd.price_unit, 6)
                    bill_purchase_set = BillPurchase.objects.filter(purchase_detail=pd)
                    quantity_total_invoice = 0
                    product_detail = ProductDetail.objects.filter(product_id=product_id, unit_id=unit_id).last()
                    has_bill = False
                    if bill_purchase_set.exists():
                        has_bill = True
                        for b in bill_purchase_set:
                            quantity_total_invoice += b.quantity_invoice
                    quantity = pd.quantity - quantity_total_invoice

                    if quantity <= 0:
                        continue

                    amount = quantity * pd.price_unit

                    item_detail = {
                        'detail_id': pd.id,
                        'product_id': product_id,
                        'product_name': pd.product.name,
                        'unit_id': unit_id,
                        'unit_name': pd.unit.name,
                        'unit_description': pd.unit.description,
                        'price_unit': float(price_unit),
                        'quantity': float(quantity),
                        'quantity_minimum': float(product_detail.quantity_minimum) if product_detail else 0,
                        'amount': float(amount),
                        'purchase_id': pd.purchase.id,
                        'purchase_number': pd.purchase.bill_number,
                        'has_bill': has_bill,
                        'units': []
                    }
                    for pdet in ProductDetail.objects.filter(product_id=product_id):
                        unit_data = {
                            'unit_id': pdet.unit.id,
                            'unit_name': pdet.unit.name,
                            'quantity_minimum': float(round(pdet.quantity_minimum, 0)),
                        }
                        item_detail.get('units').append(unit_data)

                    acc_total += amount
                    quantity_total += quantity
                    item_purchase.get('details').append(item_detail)
                
                if item_purchase['details']:
                    purchase_dict.append(item_purchase)

            base_total = acc_total / decimal.Decimal(1.18)
            igv_total = acc_total - base_total
            for pid in purchases_ids_raw:
                addr = delivery_by_purchase.get(pid, '')
                if addr:
                    first_address = addr
                    break
        else:
            is_manual = True if is_manual_param != 'false' else False

        t = loader.get_template('accounting/modal_bill_create.html')
        c = ({
            'formatdate': formatdate,
            'month_start': month_start,
            'supplier_id': supplier_id,
            'supplier_name': supplier_name,
            'suppliers_set': suppliers_set,
            'suppliers_with_address': suppliers_with_address,
            'supplier_address': supplier_address,
            'detail_purchase': purchase_dict,
            'oc_ids': json.dumps(all_purchases_ids),
            'oc_numbers': ', '.join(oc_numbers),
            'unit_name': unit_description,
            'user_obj': user_obj,
            'quantity_total': float(round(quantity_total, 0)),
            'base_total': float(round(base_total, 2)),
            'igv_total': float(round(igv_total, 2)),
            'bill_total': float(round(acc_total, 2)),
            'first_address': first_address,
            'is_manual': is_manual,
        })
        return JsonResponse({
            'form': t.render(c, request),
            'success': True,
            'first_address': first_address or '',
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion'}, status=HTTPStatus.BAD_REQUEST)

def save_bill(request):
    if request.method == 'GET':
        try:
            bill_request = request.GET.get('Bill', '')
            data_bill = json.loads(bill_request)
            purchases = str(data_bill.get("purchase_id", "")).replace(']', '').replace('[', '')
            bill_date = str(data_bill["bill_date"])
            bill_date_expiration = str(data_bill["bill_date_expiration"])
            bill_serial = str(data_bill["bill_serial"])
            bill_correlative = str(data_bill["bill_correlative"])
            bill_address = str(data_bill["bill_delivery_address"])
            bill_order_number = str(data_bill.get("bill_order_number", ""))

            bill_total_base = decimal.Decimal(data_bill["bill_total_base"].replace(',', '.'))
            bill_igv = decimal.Decimal(data_bill["bill_igv"].replace(',', '.'))
            bill_total = decimal.Decimal(data_bill["bill_total"].replace(',', '.'))

            supplier_id = str(data_bill.get("supplier_id", ""))
            supplier_ruc = str(data_bill.get("supplier_ruc", ""))
            supplier_name_new = str(data_bill.get("supplier_name_new", ""))
            supplier_address_new = str(data_bill.get("supplier_address_new", ""))

            observation = str(data_bill.get("observation", ""))

            if not supplier_id or supplier_id == '':
                if supplier_ruc and supplier_name_new:
                    existing_supplier = Supplier.objects.filter(ruc=supplier_ruc).first()
                    if existing_supplier:
                        supplier_obj = existing_supplier
                    else:
                        supplier_obj = Supplier.objects.create(
                            ruc=supplier_ruc,
                            name=supplier_name_new.upper(),
                            business_name=supplier_name_new.upper(),
                            address=supplier_address_new.upper() if supplier_address_new else ''
                        )
                else:
                    return JsonResponse({'error': True, 'message': 'Debe seleccionar un proveedor'}, status=HTTPStatus.BAD_REQUEST)
            else:
                supplier_obj = Supplier.objects.get(id=supplier_id)

            bill_obj = Bill(
                register_date=bill_date,
                expiration_date=bill_date_expiration,
                serial=bill_serial.upper(),
                correlative=bill_correlative,
                delivery_address=bill_address.upper(),
                order_number=bill_order_number,
                bill_base_total=bill_total_base,
                bill_igv_total=bill_igv,
                bill_total_total=bill_total,
                supplier=supplier_obj,
                observation=observation
            )
            bill_obj.save()

            is_manual = data_bill.get('is_manual', True)
            bill_purchases_data = data_bill.get('billPurchases', {})
            
            for product_id_str, details_list in bill_purchases_data.items():
                product_id = int(product_id_str)
                if not isinstance(details_list, list): details_list = [details_list]
                
                quantity_sum_invoice = decimal.Decimal('0.00')
                product_obj = Product.objects.get(id=product_id)
                unit_obj = None
                price_unit = None
                
                for details in details_list:
                    unit_id = int(details.get('unit_id'))
                    unit_obj = Unit.objects.get(id=unit_id)
                    q_invoice = decimal.Decimal(str(details.get('invoiceQuantity', 0)).replace(',', '.'))
                    p_unit = decimal.Decimal(str(details.get('priceUnit', 0)).replace(',', '.'))
                    price_unit = p_unit
                    
                    purchase_detail_id = details.get('purchaseDetailID')
                    if purchase_detail_id:
                        pd_obj = PurchaseDetail.objects.get(id=int(purchase_detail_id))
                        q_purchased = decimal.Decimal(str(details.get('purchaseQuantity', 0)).replace(',', '.'))
                        
                        bill_purchase_obj = BillPurchase(
                            purchase_detail=pd_obj,
                            quantity_invoice=q_invoice,
                            quantity_purchased=q_purchased,
                            bill=bill_obj,
                            purchase=pd_obj.purchase
                        )
                        bill_purchase_obj.save()
                        
                        # Update OC status
                        total_billed = BillPurchase.objects.filter(purchase_detail=pd_obj).aggregate(total=Sum('quantity_invoice'))['total'] or 0
                        if total_billed >= pd_obj.quantity:
                            # Check all details of this purchase
                            all_done = True
                            for other_pd in pd_obj.purchase.purchasedetail_set.all():
                                other_billed = BillPurchase.objects.filter(purchase_detail=other_pd).aggregate(total=Sum('quantity_invoice'))['total'] or 0
                                if other_billed < other_pd.quantity:
                                    all_done = False
                                    break
                            pd_obj.purchase.bill_status = 'C' if all_done else 'I'
                            pd_obj.purchase.save()

                    quantity_sum_invoice += q_invoice

                if quantity_sum_invoice > 0:
                    BillDetail.objects.create(
                        bill=bill_obj,
                        product=product_obj,
                        quantity=quantity_sum_invoice,
                        unit=unit_obj,
                        price_unit=price_unit,
                        status_quantity='C'
                    )

            return JsonResponse({'success': True, 'message': 'Factura Registrada Correctamente'}, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({'error': True, 'message': str(e)})
    return JsonResponse({'error': True, 'message': 'Error de peticion'})


@xframe_options_exempt
@login_required
def credit_note_list(request):
    if request.method == 'GET':
        start_date = request.GET.get('start_date')
        end_date = request.GET.get('end_date')
        
        # Default dates for the form if not provided
        mydate = datetime.now()
        today_str = mydate.strftime("%Y-%m-%d")
        
        if not start_date:
            start_date = today_str
        if not end_date:
            end_date = today_str

        # Base query
        query = Q()
        
        # Date filtering
        if start_date and end_date:
            query &= Q(issue_date__range=[start_date, end_date])
            
        credit_notes = CreditNote.objects.filter(query).distinct().order_by('-issue_date')
        
        # Calculate stats
        total_count = credit_notes.count()
        emitted_count = credit_notes.filter(status='E').count()
        pending_count = credit_notes.filter(status='P').count()
        
        # Calculate total amount (using a list comprehension for simplicity with get_total)
        total_amount = sum(float(cn.get_total()) for cn in credit_notes)
            
        return render(request, 'accounting/credit_note_list.html', {
            'credit_notes': credit_notes,
            'start_date': start_date,
            'end_date': end_date,
            'stats': {
                'total_count': total_count,
                'emitted_count': emitted_count,
                'pending_count': pending_count,
                'total_amount': total_amount,
            }
        })


@xframe_options_exempt
def modal_register_credit_note(request):
    if request.method == 'GET':
        mydate = datetime.now()
        formatdate = mydate.strftime("%Y-%m-%d")
        return render(request, 'accounting/credit_note_modal.html', {
            'date': formatdate,
        })
    return JsonResponse({'error': True, 'message': 'Método no permitido'}, status=HTTPStatus.METHOD_NOT_ALLOWED)


@xframe_options_exempt
def create_credit_note_ajax(request):
    if request.method == 'POST':
        from apps.sales.views import kardex_ouput
        try:
            credit_note_json = request.POST.get('credit_note')
            if not credit_note_json:
                return JsonResponse({'error': True, 'message': 'No se recibieron datos de la nota de crédito'}, status=HTTPStatus.BAD_REQUEST)
                
            data = json.loads(credit_note_json)
            bill_id = data.get('bill_id')
            credit_note_serial = data.get('credit_note_serial')
            credit_note_number = data.get('credit_note_number')
            issue_date = data.get('issue_date')
            motive = data.get('motive')
            details = data.get('details', [])
            
            if not bill_id:
                return JsonResponse({'error': True, 'message': 'Debe seleccionar una factura válida'}, status=HTTPStatus.BAD_REQUEST)
                
            bill_obj = Bill.objects.get(id=bill_id)
            
            credit_note_obj = CreditNote.objects.create(
                credit_note_serial=credit_note_serial,
                credit_note_number=credit_note_number,
                issue_date=issue_date,
                bill=bill_obj,
                motive=motive,
                status='E'
            )
            
            for item in details:
                product_id = item.get('product_id')
                quantity = decimal.Decimal(str(item.get('quantity')))
                price_unit = decimal.Decimal(str(item.get('price_unit')))
                total = decimal.Decimal(str(item.get('total')))
                unit_id = item.get('unit_id')
                
                product_obj = Product.objects.get(id=product_id)
                unit_obj = Unit.objects.get(id=unit_id)

                # Conversion to units (UND) for Kardex
                product_detail = ProductDetail.objects.filter(product=product_obj, unit=unit_obj).first()
                quantity_units = quantity
                if product_detail:
                    quantity_units = (quantity * product_detail.quantity_minimum).quantize(decimal.Decimal('0.00'),
                                                                                           rounding=decimal.ROUND_UP)

                cn_detail = CreditNoteDetail.objects.create(
                    credit_note=credit_note_obj,
                    product=product_obj,
                    quantity=quantity,
                    price_unit=price_unit,
                    total=total,
                    unit=unit_obj,
                    description=product_obj.name
                )
                
                # Kardex Registration - Buscar almacén mediante bill_detail_id en Kardex
                bill_detail_id = item.get('bill_detail_id')
                subsidiary_store = bill_obj.store_destiny  # Default fallback

                kardex_entry = None
                if bill_detail_id:
                    kardex_entry = Kardex.objects.filter(bill_detail_id=bill_detail_id).last()
                    if kardex_entry and kardex_entry.product_store:
                        subsidiary_store = kardex_entry.product_store.subsidiary_store

                product_store = ProductStore.objects.filter(
                    product=product_obj,
                    subsidiary_store=subsidiary_store
                ).first()
                
                if product_store:
                    batch_obj = None
                    if kardex_entry:
                        batch_obj = Batch.objects.filter(kardex=kardex_entry).first()
                    
                    if not batch_obj:
                        batch_obj = Batch.objects.filter(product_store=product_store).last()
                    
                    if batch_obj:
                        kardex_ouput(
                            product_store_id=product_store.id,
                            quantity=quantity_units,
                            credit_note_detail_obj=cn_detail,
                            type_document='07',
                            type_operation='06',
                            batch_obj=batch_obj
                        )
            
            return JsonResponse({'success': True, 'message': 'Nota de crédito registrada correctamente'})
        except Bill.DoesNotExist:
            return JsonResponse({'error': True, 'message': 'La factura seleccionada no existe'}, status=HTTPStatus.NOT_FOUND)
        except Exception as e:
            return JsonResponse({'error': True, 'message': f'Error: {str(e)}'}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    return JsonResponse({'error': True, 'message': 'Método no permitido'}, status=HTTPStatus.METHOD_NOT_ALLOWED)


@xframe_options_exempt
def search_bill_ajax(request):
    term = request.GET.get('term', '')
    # Excluir facturas que ya tienen una nota de crédito
    bills = Bill.objects.filter(
        Q(serial__icontains=term) | Q(correlative__icontains=term)
    ).exclude(
        Exists(CreditNote.objects.filter(bill=OuterRef('pk')))
    ).order_by('-register_date')[:10]
    
    results = []
    for b in bills:
        results.append({
            'id': b.id,
            'text': f"{b.serial}-{b.correlative} | {b.supplier.name} | {b.register_date}"
        })
    
    return JsonResponse({'results': results})


@xframe_options_exempt
def get_bill_details_ajax(request):
    bill_id = request.GET.get('bill_id')
    try:
        bill = Bill.objects.get(id=bill_id)
        # Filtrar solo los que tienen status_quantity 'I'
        details = BillDetail.objects.filter(bill=bill, status_quantity='I')
        
        items = []
        for d in details:
            # Buscar información del almacén en el Kardex
            kardex_entry = Kardex.objects.filter(bill_detail=d).last()
            warehouse_name = "No especificado"
            warehouse_id = None
            if kardex_entry and kardex_entry.product_store:
                warehouse_name = kardex_entry.product_store.subsidiary_store.name
                warehouse_id = kardex_entry.product_store.subsidiary_store.id
            
            # Obtener unidades disponibles para este producto
            units = []
            product_details = ProductDetail.objects.filter(product=d.product).select_related('unit')
            current_factor = 1
            
            for pd in product_details:
                units.append({
                    'id': pd.unit.id,
                    'name': pd.unit.name,
                    'factor': float(pd.quantity_minimum)
                })
                if pd.unit.id == d.unit.id:
                    current_factor = float(pd.quantity_minimum)
            
            items.append({
                'bill_detail_id': d.id,
                'product_id': d.product.id,
                'product_name': d.product.name,
                'quantity': float(d.quantity),
                'unit_id': d.unit.id,
                'unit_name': d.unit.name,
                'price_unit': float(d.price_unit),
                'total': float(d.quantity * d.price_unit),
                'warehouse_name': warehouse_name,
                'warehouse_id': warehouse_id,
                'units': units,
                'current_factor': current_factor
            })
            
        return JsonResponse({
            'success': True,
            'supplier_name': bill.supplier.name,
            'details': items
        })
    except Exception as e:
        return JsonResponse({'error': True, 'message': str(e)})


@login_required(login_url='/')
def get_pending_oc_ajax(request):
    if request.method == 'GET':
        supplier_id = request.GET.get('supplier_id')
        start_date = request.GET.get('start_date')
        end_date = request.GET.get('end_date')
        search = str(request.GET.get('search') or '').strip()

        filters = {'bill_status__in': ['S', 'I'], 'status__in': ['S', 'A'], 'bill_number__isnull': False}
        if supplier_id:
            filters['supplier_id'] = supplier_id
        if start_date:
            filters['purchase_date__gte'] = start_date
        if end_date:
            filters['purchase_date__lte'] = end_date

        # Se permite buscar por texto sin exigir proveedor ni fechas.
        if not supplier_id and not search and not start_date and not end_date:
            return JsonResponse({'success': False, 'message': 'Seleccione un proveedor o ingrese una búsqueda'})

        purchases = Purchase.objects.filter(**filters)

        if search:
            normalized, tokens = _split_search_tokens(search)
            token_query = Q()
            for token in tokens:
                token_query &= (
                    Q(bill_number__icontains=token) |
                    Q(client_reference__names__icontains=token) |
                    Q(client_reference_entity__names__icontains=token) |
                    Q(supplier__name__icontains=token) |
                    Q(delivery_address__icontains=token) |
                    Q(purchasedetail__product__name__icontains=token)
                )
            purchases = purchases.filter(token_query).distinct()

        purchases = purchases.order_by('-purchase_date')
        purchase_list = []
        for p in purchases:
            details_data = []
            for pd in p.purchasedetail_set.all():
                billed_qty = BillPurchase.objects.filter(purchase_detail=pd).aggregate(total=Sum('quantity_invoice'))['total'] or 0
                pending_qty = pd.quantity - billed_qty
                if pending_qty > 0:
                    details_data.append({'id': pd.id, 'product_name': pd.product.name, 'pending_qty': float(pending_qty), 'unit_name': pd.unit.name, 'price_unit': float(pd.price_unit)})
            if details_data:
                purchase_list.append({
                    'id': p.id,
                    'bill_number': p.bill_number,
                    'date': p.purchase_date.strftime('%d/%m/%Y'),
                    'client': p.client_reference.names if p.client_reference else '-',
                    'delivery_address': p.delivery_address or '',
                    'details': details_data,
                })
        return JsonResponse({'success': True, 'purchases': purchase_list})


def _split_search_tokens(term):
    """Normaliza un término de búsqueda quitando espacios alrededor de guiones
    y devuelve el texto normalizado junto con sus palabras significativas.

    Ejemplo: "F528 - 0173684" -> ("F528-0173684", ["F528", "0173684"])
    """
    normalized = re.sub(r'\s*-\s*', '-', str(term or '').strip())
    tokens = [t for t in re.split(r'[\s\-]+', normalized) if t]
    return normalized, tokens


@login_required(login_url='/')
def get_purchases_with_bill(request):
    if request.method == 'GET':
        start_date = request.GET.get('start_date')
        end_date = request.GET.get('end_date')
        search = str(request.GET.get('search') or '').strip()

        filters = {'status__in': ['S', 'E']}

        # Cuando hay una búsqueda, se ignora el rango de fechas para encontrar
        # la factura sin importar su fecha de registro.
        if not search:
            if not start_date and not end_date:
                today = datetime.now().strftime("%Y-%m-%d")
                start_date = today
                end_date = today
            if start_date:
                filters['register_date__gte'] = start_date
            if end_date:
                filters['register_date__lte'] = end_date

        bill_set = Bill.objects.filter(**filters).select_related('supplier').prefetch_related('billpurchase_set')

        if search:
            normalized, tokens = _split_search_tokens(search)
            bill_set = bill_set.annotate(
                full_number=Concat(
                    Coalesce('serial', Value('')),
                    Value('-'),
                    Coalesce('correlative', Value(''))
                )
            )

            # Cada palabra debe coincidir (AND), pero el número completo
            # "serie-correlativo" se acepta como una alternativa directa.
            token_query = Q()
            for token in tokens:
                token_query &= (
                    Q(supplier__name__icontains=token) |
                    Q(supplier__business_name__icontains=token) |
                    Q(supplier__ruc__icontains=token) |
                    Q(order_number__icontains=token) |
                    Q(delivery_address__icontains=token) |
                    Q(serial__icontains=token) |
                    Q(correlative__icontains=token)
                )

            query = Q(full_number__icontains=normalized)
            if tokens:
                query |= token_query

            bill_set = bill_set.filter(query)

        bill_set = bill_set.order_by('-id')
        bill_dict = []

        for b in bill_set:
            status = 'COMPLETO'
            if b.sum_quantity_invoice() != b.sum_quantity_purchased():
                status = 'INCOMPLETO'

            has_oc = b.billpurchase_set.exists()
            rowspan = b.billdetail_set.filter(status_quantity='C').count()

            if rowspan == 0:
                rowspan = 1

            item_bill = {
                'id': b.id,
                'register_date': b.register_date,
                'expiration_date': b.expiration_date,
                'order_number': b.order_number,
                'serial': b.serial,
                'correlative': b.correlative,
                'supplier_name': b.supplier.name,
                'delivery_address': b.delivery_address,
                'bill_base_total': b.bill_base_total,
                'bill_igv_total': b.bill_igv_total,
                'bill_total_total': b.bill_total_total,
                'sum_quantity_invoice': b.sum_quantity_invoice(),
                'sum_quantity_purchased': b.sum_quantity_purchased(),
                'status': status,
                'has_oc': has_oc,
                'bill_detail': [],
                'row_count': rowspan
            }
            for d in b.billdetail_set.filter(status_quantity='C').select_related('product', 'unit'):
                item_detail = {
                    'id': d.id,
                    'product': d.product.name,
                    'quantity': str(round(d.quantity, 2)),
                    'unit': d.unit.description,
                    'price_unit': str(round(d.price_unit, 4))
                }
                item_bill.get('bill_detail').append(item_detail)
            bill_dict.append(item_bill)

        t = loader.get_template('accounting/purchase_grid_list_bill_finances.html')
        c = ({
            'bill_dict': bill_dict,
        })
        return JsonResponse({
            'grid': t.render(c, request),
            'success': True,
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion'}, status=HTTPStatus.BAD_REQUEST)


def cancel_bill(request):
    if request.method == 'GET':
        bill_id = request.GET.get('bill', '')
        bill_obj = Bill.objects.get(id=int(bill_id))
        bill_purchase_set = BillPurchase.objects.filter(bill=bill_obj)
        for b in bill_purchase_set:
            purchase_id = b.purchase_detail.purchase.id
            purchase_obj = Purchase.objects.get(id=purchase_id)
            if purchase_obj.status == 'A':
                return JsonResponse({
                    'message': 'La Factura no se puede eliminar porque ya esta ingresada a Almacen',
                    'success': False,
                }, status=HTTPStatus.OK)
            else:
                purchase_obj.bill_status = 'S'
                purchase_obj.save()

        bill_to_delete = BillPurchase.objects.filter(bill=bill_obj)
        bill_to_delete.delete()
        bill_obj.delete()

        return JsonResponse({
            'message': 'Factura Eliminada Correctamente',
            'success': True,
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de Eliminacion'}, status=HTTPStatus.BAD_REQUEST)


def get_bill(request):
    if request.method == 'GET':
        bill_id = request.GET.get('bill', '')
        bill_obj = Bill.objects.get(pk=int(bill_id))
        bill_purchase_set = BillPurchase.objects.filter(bill=bill_obj)
        bill_details = []

        t = loader.get_template('accounting/get_bill_details.html')
        c = ({
            'bill_details': bill_details,
            'bill_purchase_set': bill_purchase_set,
        })
        return JsonResponse({
            'success': True,
            'grid': t.render(c, request),
        }, status=HTTPStatus.OK)


def get_product_units(request):
    """Obtiene las unidades disponibles para un producto específico"""
    if request.method == 'GET':
        product_id = request.GET.get('product_id', '')
        try:
            product_obj = Product.objects.get(id=int(product_id))
            product_details = ProductDetail.objects.filter(product=product_obj)
            
            units = []
            for pd in product_details:
                unit_data = {
                    'unit_id': pd.unit.id,
                    'unit_name': pd.unit.name,
                    'quantity_minimum': round(pd.quantity_minimum, 0),
                }
                units.append(unit_data)
            
            return JsonResponse({
                'success': True,
                'units': units,
            }, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({
                'success': False,
                'error': str(e)
            }, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({'success': False, 'error': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


@csrf_exempt
def edit_file(request):
    import os
    from django.conf import settings
    if request.method == 'POST':
        new_file = request.FILES.get('file')
        loan_payment_id = request.POST.get('loan_payment')
        file_kind = request.POST.get('file_kind') or 'loan'

        if not new_file or not loan_payment_id:
            return JsonResponse({'message': 'Parámetros inválidos'}, status=HTTPStatus.BAD_REQUEST)

        try:
            file_name = new_file.name
            final_path = os.path.join(settings.MEDIA_ROOT, 'files', file_name)
            os.makedirs(os.path.dirname(final_path), exist_ok=True)
            with open(final_path, 'wb') as f:
                f.write(request.FILES['file'].read())

            if file_kind == 'group':
                group_obj = BillPaymentGroup.objects.get(id=int(loan_payment_id))
                group_obj.file = 'files/' + new_file.name
                group_obj.save(update_fields=['file'])
            else:
                loan_payment_obj = LoanPayment.objects.get(id=int(loan_payment_id))
                loan_payment_obj.file = 'files/' + new_file.name
                loan_payment_obj.save()

            return JsonResponse({
                'message': 'Archivo modificado correctamente',
                'success': True,
            }, status=HTTPStatus.OK)

        except (LoanPayment.DoesNotExist, BillPaymentGroup.DoesNotExist):
            return JsonResponse({'message': 'El pago no existe.'}, status=HTTPStatus.NOT_FOUND)
        except Exception as e:
            return JsonResponse({'message': str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    return JsonResponse({'message': 'Método no permitido'}, status=HTTPStatus.METHOD_NOT_ALLOWED)


@xframe_options_exempt
def get_credit_note_details_ajax(request):
    if request.method == 'GET':
        pk = request.GET.get('pk')
        try:
            credit_note = CreditNote.objects.get(id=pk)
            details = credit_note.creditnotedetail_set.all().select_related('product', 'unit')
            
            t = loader.get_template('accounting/credit_note_details_modal.html')
            c = {
                'credit_note': credit_note,
                'details': details,
            }
            return JsonResponse({
                'success': True,
                'modal': t.render(c, request),
            })
        except CreditNote.DoesNotExist:
            return JsonResponse({'error': True, 'message': 'Nota de crédito no encontrada'}, status=HTTPStatus.NOT_FOUND)
        except Exception as e:
            return JsonResponse({'error': True, 'message': str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    return JsonResponse({'error': True, 'message': 'Método no permitido'}, status=HTTPStatus.METHOD_NOT_ALLOWED)
