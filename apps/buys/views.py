import pytz
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models.functions import Coalesce, ExtractYear
from django.shortcuts import render
import decimal
import io
import json
from datetime import datetime
from http import HTTPStatus

from django.contrib.auth.models import User
from django.core import serializers
from django.db.models import Q, Sum, F, Prefetch, Subquery, OuterRef, Max, Count
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.template import loader
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import TemplateView

from apps.hrm.models import Subsidiary
from apps.hrm.views import get_subsidiary_by_user
from apps.users.permissions import get_access
from apps.sales.views import kardex_input, kardex_ouput, kardex_initial, calculate_minimum_unit, \
    save_loan_payment_in_cash_flow, Client, ClientAddress, ClientType, ClientAssociate
from .models import *
from .views_PDF import query_apis_net_money
from ..accounting.models import BillPurchase, Bill, BillDetail
from ..comercial.models import GuideMotive
from ..sales.models import Product, Unit, Supplier, SubsidiaryStore, ProductStore, ProductDetail, Kardex, Cash, \
    CashFlow, TransactionPayment, SupplierAddress, Order, SupplierAccounts
from ..sales.views_SUNAT import query_apis_net_dni_ruc


# class Home(TemplateView):
# template_name = 'buys/home.html'

def get_correlative_by_year(request):
    if request.method == 'GET':
        year = request.GET.get('year', '')
        user_id = request.user.id
        user_obj = User.objects.get(pk=int(user_id))
        subsidiary_obj = get_subsidiary_by_user(user_obj)

        correlative = get_correlative_by_subsidiary(subsidiary_obj, year)

        return JsonResponse({
            'correlative': str(correlative).zfill(4),
        }, status=HTTPStatus.OK)


def get_correlative_by_subsidiary(subsidiary_obj=None, year=None):
    # number = Purchase.objects.filter(subsidiary=subsidiary_obj).aggregate(
    #     r=Coalesce(Max('correlative'), 0)).get('r')
    # return number + 1

    search = Purchase.objects.filter(year=year, status__in=['S', 'A'], bill_number__isnull=False)
    if search.exists():
        purchase_obj = search.last()
        correlative = purchase_obj.correlative
        if correlative:
            new_correlative = correlative + 1
            result = new_correlative
        else:
            result = 1
    else:
        result = 1

    return result


def save_purchase(request):
    if request.method == 'GET':
        purchase_request = request.GET.get('purchase', '')
        # print(purchase_request)
        data_purchase = json.loads(purchase_request)
        my_date = datetime.now()
        date_now = my_date.strftime("%Y-%m-%d")

        supplier_id = str(data_purchase["SupplierId"])
        reference = str(data_purchase["Reference"])
        date_delivery = str(data_purchase["Date"])
        if str(data_purchase["Delivery_date"]):
            date_delivery = str(data_purchase["Delivery_date"])
        # print(date_delivery)
        year = (datetime.strptime(date_delivery, '%Y-%m-%d')).year
        type_pay = str(data_purchase["Type_Pay"])
        pay_condition = str(data_purchase["Pay_condition"])
        base_total = decimal.Decimal(data_purchase["Base_Total"])
        igv_total = decimal.Decimal(data_purchase["Igv_Total"])
        total = decimal.Decimal(data_purchase["Import_Total"])
        check_igv = str(data_purchase["Check_Igv"])
        check_dollar = str(data_purchase["Check_Dollar"])
        is_simple_buy = str(data_purchase.get("Is_Simple_Buy", "0"))

        client_reference = int(data_purchase["client_reference_id"])
        # client_entity = data_purchase["client_final"]

        check_subsidiary = str(data_purchase["check-subsidiary"])
        check_provider = str(data_purchase["check-provider"])
        check_client_reference = str(data_purchase["check-client"])
        check_client_entity = str(data_purchase["check-client-final"])

        address_subsidiary = data_purchase["address_subsidiary"]
        address_provider = data_purchase["address_provider"]
        client_address_reference = data_purchase["client_address_reference"]
        # client_address_entity = data_purchase["client_final_address"]

        observations = str(data_purchase["observations"])
        date = str(data_purchase["Date"])

        user_id = request.user.id
        user_obj = User.objects.get(pk=int(user_id))
        subsidiary_obj = get_subsidiary_by_user(user_obj)

        supplier_obj = Supplier.objects.get(id=int(supplier_id))

        currency_type = 'S'
        if check_dollar == '1':
            currency_type = 'D'

        client_reference_obj = None
        delivery_choice = ''
        city = ''

        if client_reference:
            client_reference_obj = Client.objects.get(id=int(client_reference))
        # client_entity_obj = None
        # if client_entity:
        #     client_entity_obj = Client.objects.get(id=int(client_entity))
        delivery_address = ''
        subsidiary_address_obj = None
        address_provider_obj = None
        client_address_obj = None

        if check_subsidiary == '1':
            subsidiary_address_obj = Subsidiary.objects.get(id=int(address_subsidiary))
            delivery_address = subsidiary_address_obj.address
            delivery_choice = 'S'
            city = subsidiary_address_obj.district.description
        elif check_provider == '1':
            address_provider_set = SupplierAddress.objects.filter(id=int(address_provider))
            delivery_choice = 'P'
            if address_provider_set.exists():
                address_provider_obj = address_provider_set.last()
                delivery_address = address_provider_obj.address
                city = address_provider_obj.district.description

        elif check_client_reference == '1' and client_address_reference:
            client_address_referencer_set = ClientAddress.objects.filter(id=int(client_address_reference))
            delivery_choice = 'CR'
            if client_address_referencer_set.exists():
                client_address_obj = client_address_referencer_set.last()
                delivery_address = client_address_obj.address
                city = client_address_obj.district.description

        # elif check_client_entity == '1':
        #     client_address_entity_set = ClientAddress.objects.filter(id=int(client_address_entity))
        #     delivery_choice = 'CP'
        #     if client_address_entity_set.exists():
        #         client_address_obj = client_address_entity_set.last()
        #         delivery_address = client_address_obj.address
        #         city = client_address_obj.district.description

        correlative = int(data_purchase["correlative"])

        _bill_number = f'OC-{datetime.now().year}-{str(correlative).zfill(4)}'

        purchase_obj = Purchase(
            supplier=supplier_obj,
            purchase_date=date,
            user=user_obj,
            subsidiary=subsidiary_obj,
            bill_number=_bill_number,
            payment_method=type_pay,
            payment_condition=pay_condition,
            currency_type=currency_type,
            client_reference=client_reference_obj,
            # client_reference_entity=client_entity_obj,
            delivery_address=delivery_address.upper(),
            delivery_choice=delivery_choice,
            observation=observations.upper(),
            city=city.upper(),
            # contract_detail=contract_detail_obj,
            delivery_date=date_delivery,
            correlative=correlative,
            reference=reference,
            delivery_subsidiary=subsidiary_address_obj,
            delivery_supplier=address_provider_obj,
            delivery_client=client_address_obj,
            year=year,
            is_simple_buy=(is_simple_buy == "1")
        )
        purchase_obj.save()

        for detail in data_purchase['Details']:
            quantity = decimal.Decimal(detail['Quantity'])
            quantity_units = decimal.Decimal(detail['QuantityUnits'])
            price = decimal.Decimal(detail['Price'])
            product_id = int(detail['Product'])
            product_obj = Product.objects.get(id=product_id)
            unit_id = int(detail['Unit'])
            unit_obj = Unit.objects.get(id=unit_id)

            new_purchase_detail = {
                'purchase': purchase_obj,
                'product': product_obj,
                'quantity': quantity_units,
                'unit': unit_obj,
                'price_unit': price,
            }
            
            # Agregar cliente del detalle si existe
            if 'ClientDetail' in detail and detail['ClientDetail']:
                client_detail_id = int(detail['ClientDetail'])
                client_detail_obj = Client.objects.get(id=client_detail_id)
                new_purchase_detail['client_entity'] = client_detail_obj
            
            new_purchase_detail_obj = PurchaseDetail.objects.create(**new_purchase_detail)
            new_purchase_detail_obj.save()
        contract = False
        if data_purchase["contract_detail_id"]:
            contract = True
            contract_detail_array = data_purchase["contract_detail_id"].split(',')
            for c in contract_detail_array:
                contract_detail_obj = ContractDetail.objects.get(id=int(c))
                ContractDetailPurchase.objects.create(contract_detail=contract_detail_obj, purchase=purchase_obj)

        return JsonResponse({
            'pk': purchase_obj.id,
            'message': 'Orden Registrada Correctamante.',
            'contract': contract
        }, status=HTTPStatus.OK)


def save_detail_buy_order_store(request):
    if request.method == 'GET':
        purchase_request = request.GET.get('details', '')
        data_purchase = json.loads(purchase_request)

        assign_date = str(data_purchase["AssignDate"])
        purchase_id = int(data_purchase["Purchase"])
        purchase_obj = Purchase.objects.get(id=int(purchase_id))

        batch_number = data_purchase["Batch"]
        batch_expiration_date = str(data_purchase["BatchExpirationDate"])
        guide_number = data_purchase["GuideNumber"]
        store = data_purchase["Store"]

        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        subsidiary_store_obj = SubsidiaryStore.objects.get(id=int(store))

        purchase_store_obj = Purchase(
            purchase_date=purchase_obj.purchase_date,
            status='A',
            subsidiary=purchase_obj.subsidiary,
            supplier=purchase_obj.supplier,
            user=user_obj,
            client_reference=None,
            client_reference_id=None,
            assign_date=assign_date,
            batch_expiration_date=batch_expiration_date,
            batch_number=batch_number,
            guide_number=guide_number,
            year=purchase_obj.year,
            bill_status=purchase_obj.bill_status,
            store_destiny=subsidiary_store_obj,
            parent_purchase=purchase_obj,
        )
        purchase_store_obj.save()

        for d in data_purchase['Details']:

            # purchase_detail = int(d['PurchaseDetail'])
            # purchase_detail_obj = PurchaseDetail.objects.get(id=purchase_detail)

            product_id = int(d['Product'])
            product_obj = Product.objects.get(id=product_id)
            unit_id = int(d['UnitPurchase'])
            unit_obj = Unit.objects.get(id=unit_id)
            unit_min_product = ProductDetail.objects.get(product=product_obj, unit=unit_obj).quantity_minimum

            price_purchase = decimal.Decimal(d['PricePurchase'])
            quantity_purchase = decimal.Decimal(d['QuantityPurchased'])

            try:
                product_store_obj = ProductStore.objects.get(product=product_obj, subsidiary_store=subsidiary_store_obj)
            except ProductStore.DoesNotExist:
                product_store_obj = None

            unit_und_obj = Unit.objects.get(name='UND')

            # ----------------------------------- QUANTITY ENTERED --------------------------------------------------

            entered_quantity_principal = decimal.Decimal(d['EnteredQuantityPrincipal'])
            entered_quantity_in_units = entered_quantity_principal * unit_min_product
            entered_quantity_units = d['EnteredQuantityUnits']

            if entered_quantity_principal != 0 and entered_quantity_principal != '':
                detail_entered_obj = PurchaseDetail.objects.create(quantity=entered_quantity_principal, unit=unit_obj,
                                                                   price_unit=price_purchase, product=product_obj,
                                                                   status_quantity='I', purchase=purchase_store_obj)
                if product_store_obj is None:
                    new_product_store_obj = ProductStore(
                        product=product_obj,
                        subsidiary_store=subsidiary_store_obj,
                        stock=entered_quantity_in_units
                    )
                    new_product_store_obj.save()
                    kardex_initial(new_product_store_obj, entered_quantity_in_units, price_purchase)
                else:
                    kardex_input(product_store_obj.id, entered_quantity_in_units, price_purchase * entered_quantity_in_units)

            if entered_quantity_units != 0 and entered_quantity_units != '':
                detail_entered_units_obj = PurchaseDetail.objects.create(quantity=entered_quantity_units,
                                                                         price_unit=price_purchase, unit=unit_und_obj,
                                                                         product=product_obj, status_quantity='I',
                                                                         purchase=purchase_store_obj)
                if product_store_obj is None:
                    new_product_store_obj = ProductStore(
                        product=product_obj,
                        subsidiary_store=subsidiary_store_obj,
                        stock=entered_quantity_units
                    )
                    new_product_store_obj.save()
                    kardex_initial(new_product_store_obj, entered_quantity_units, price_purchase)
                else:
                    kardex_input(product_store_obj.id, entered_quantity_units, price_purchase * entered_quantity_units)

            # ----------------------------------- QUANTITY RETURNED --------------------------------------------------

            returned_quantity_principal = d['ReturnedQuantityPrincipal']
            returned_quantity_units = d['ReturnedQuantityUnits']

            if returned_quantity_principal != 0 and returned_quantity_principal != '':
                PurchaseDetail.objects.create(quantity=returned_quantity_principal, price_unit=price_purchase,
                                              unit=unit_obj,
                                              product=product_obj, status_quantity='D', purchase=purchase_store_obj)

            if returned_quantity_units != 0 and returned_quantity_units != '':
                PurchaseDetail.objects.create(quantity=returned_quantity_units, price_unit=price_purchase,
                                              unit=unit_und_obj,
                                              product=product_obj, status_quantity='D', purchase=purchase_store_obj)

            # ----------------------------------- QUANTITY SOLD --------------------------------------------------

            sold_quantity_principal = d['SoldQuantityPrincipal']
            sold_quantity_units = d['SoldQuantityUnit']
            sold_order_id = d['SoldOrderId']
            order_sale_obj = None
            if sold_quantity_principal != 0 and sold_quantity_principal != '':
                order_sale_obj = Order.objects.get(id=int(sold_order_id))
                PurchaseDetail.objects.create(quantity=sold_quantity_principal, price_unit=price_purchase,
                                              unit=unit_obj,
                                              product=product_obj, status_quantity='V', purchase=purchase_store_obj,
                                              order=order_sale_obj)

            if sold_quantity_units != 0 and sold_quantity_units != '':
                PurchaseDetail.objects.create(quantity=sold_quantity_units, price_unit=price_purchase,
                                              unit=unit_und_obj,
                                              product=product_obj, status_quantity='V', purchase=purchase_store_obj,
                                              order=order_sale_obj)

        purchase_obj.status = 'A'
        purchase_obj.save()
        return JsonResponse({
            'message': 'PRODUCTO(S) REGISTRADOS',
        }, status=HTTPStatus.OK)


def get_buy_order_list(request):
    if request.method == 'GET':
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        current_year = datetime.now().year
        return render(request, 'buys/buy_order_list.html', {
            'subsidiary_obj': subsidiary_obj,
            'current_year': current_year
        })

    elif request.method == 'POST':
        option = request.POST.get('value')
        year = request.POST.get('year')

        status_filter = {
            'T': ['S', 'A', 'N'],
            'S': ['S'],
            'A': ['A'],
            'N': ['N']
        }.get(option, [])

        if status_filter:
            # Consulta optimizada - eliminamos prefetch_related innecesarios y agregamos solo los campos necesarios
            purchase_set = Purchase.objects.filter(
                bill_number__isnull=False, 
                status__in=status_filter, 
                year=year
            ).select_related(
                'supplier', 
                'client_reference',
                'client_reference_entity', 
                'user'
            ).prefetch_related(
                Prefetch('purchasedetail_set', queryset=PurchaseDetail.objects.select_related('client_entity')),
                'user__worker_set__employee'
            ).only(
                'id', 'purchase_date', 'bill_number', 'supplier', 'client_reference',
                'client_reference_entity', 'delivery_address', 'user', 'status',
                'bill_status', 'parent_purchase', 'guide_number'
            ).order_by('correlative')

            return JsonResponse({
                'grid': get_dict_order_list(purchase_set),
            }, status=HTTPStatus.OK)

        else:
            data = {'error': "Opción no válida"}
            return JsonResponse(data, status=HTTPStatus.BAD_REQUEST)


def get_dict_order_list(purchase_set):
    purchase_dict = []

    for p in purchase_set:
        # Obtener todos los client_entity de purchase_detail
        client_entity_names = []
        if hasattr(p, 'purchasedetail_set') and p.purchasedetail_set.exists():
            # Buscar todos los purchase_detail que tengan client_entity
            for pd in p.purchasedetail_set.all():
                if pd.client_entity:
                    client_entity_names.append(pd.client_entity.names)
        
        # Si no se encontró ninguno en purchase_detail, usar el de purchase
        if not client_entity_names and p.client_reference_entity:
            client_entity_names = [p.client_reference_entity.names]

        purchase_parent = ''
        parent_purchase_set = Purchase.objects.filter(parent_purchase_id=p.id).select_related('parent_purchase')
        if parent_purchase_set.exists():
            parent_purchase_get = parent_purchase_set.last()
            purchase_parent = parent_purchase_get.id

        worker = p.user.worker_set.last() if p.user and hasattr(p.user, 'worker_set') else None
        user_names = worker.employee.names if worker and worker.employee else '-'

        item_purchase = {
            'id': p.id,
            'purchase_parent': purchase_parent,
            'purchase_date': p.purchase_date,
            'buy_number': p.bill_number,
            'supplier': p.supplier.name if p.supplier else '-',
            'client_reference': p.client_reference.names if p.client_reference else '-',
            'client_entity': client_entity_names,
            'delivery_address': p.delivery_address or '-',
            'user': user_names,
            'status_store_text': p.get_status_display(),
            'status_store': p.status,
            'status_bill': p.bill_status,
            'refund': p.get_quantity_refund()
        }
        purchase_dict.append(item_purchase)

    tpl = loader.get_template('buys/buy_order_grid_list.html')
    context = ({
        'purchases': purchase_dict
    })
    return tpl.render(context)


def get_buy_order_store_list(request):
    if request.method == 'GET':
        pk = request.GET.get('pk', '')
        if pk != '':
            dates_request = request.GET.get('dates', '')
            data_dates = json.loads(dates_request)
            date_initial = (data_dates["date_initial"])
            date_final = (data_dates["date_final"])
            user_id = request.user.id
            user_obj = User.objects.get(id=user_id)
            subsidiary_obj = get_subsidiary_by_user(user_obj)
            purchases_store = Purchase.objects.filter(status='A', assign_date__range=(
                date_initial, date_final)).distinct('id')
            # purchases_store_serializers = serializers.serialize('json', purchases_store)
            tpl = loader.get_template('buys/buy_order_store_grid_list.html')
            context = ({
                'purchases_store': purchases_store,
            })
            return JsonResponse({
                'success': True,
                'form': tpl.render(context, request),
            })
            # return tpl.render(context)
            #     # context
            # return JsonResponse({
            #     context
            # }, status=HTTPStatus.OK)
        else:
            my_date = datetime.now()
            date_now = my_date.strftime("%Y-%m-%d")
            return render(request, 'buys/buy_order_store_list.html', {
                # 'purchases_store': purchases_store,
                'date_now': date_now,
            })


def get_purchase_annular_list(request):
    user_id = request.user.id
    user_obj = User.objects.get(id=user_id)
    subsidiary_obj = get_subsidiary_by_user(user_obj)
    purchases_annular = Purchase.objects.filter(status='N')
    return render(request, 'buys/purchase_annular_list.html', {
        'purchases_annular': purchases_annular
    })


def get_detail_purchase_store(request):
    if request.method == 'GET':
        pk = request.GET.get('pk', '')
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")

        purchase_obj = Purchase.objects.get(id=pk)
        purchase_details = PurchaseDetail.objects.filter(purchase=purchase_obj)
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        subsidiary_stores = SubsidiaryStore.objects.filter(category='V')

        purchase_details_dict = []
        unit_description = ''
        bill_number = ''

        for pd in purchase_details:
            if not bill_number:
                bill_purchase_set = BillPurchase.objects.filter(purchase_detail_id=int(pd.id))
                if bill_purchase_set.exists():
                    bill_purchase_obj = bill_purchase_set.first()
                    serial = bill_purchase_obj.bill.serial
                    correlative = bill_purchase_obj.bill.correlative
                    bill_number = serial + '-' + correlative
            product_detail_get = ProductDetail.objects.filter(unit=pd.unit, product=pd.product).last()
            quantity_minimum = product_detail_get.quantity_minimum
            quantity_in_units = pd.quantity * quantity_minimum
            unit_description = pd.unit.description
            item = {
                'id': pd.id,
                'product_id': pd.product.id,
                'product_name': pd.product.name,
                'quantity': pd.quantity,
                'quantity_in_units': str(round(quantity_in_units, 2)),
                'quantity_minimum': str(quantity_minimum),
                'unit_id': pd.unit.id,
                'unit_name': pd.unit.name,
                'unit_description': pd.unit.description,
                'price_unit': str(round(pd.price_unit, 6)),
                'amount': pd.multiplicate(),
                'units_sold': []
            }
            for u in ProductDetail.objects.filter(product_id=pd.product.id).all():
                item_units = {
                    'id': u.id,
                    'unit_id': u.unit.id,
                    'unit_name': u.unit.name,
                    'unit_description': u.unit.description,
                    'quantity_minimum': round(u.quantity_minimum, 0),
                    'price_purchase': str(round(u.price_purchase, 6))
                }
                item.get('units_sold').append(item_units)
            purchase_details_dict.append(item)

        t = loader.get_template('buys/assignment_detail_buy_order.html')
        c = ({
            'formatdate': formatdate,
            'purchase': purchase_obj,
            # 'detail_purchase': purchase_details,
            'detail_purchase': purchase_details_dict,
            'unit_name': unit_description,
            'subsidiary_stores': subsidiary_stores,
            'bill_number': bill_number,
        })
        return JsonResponse({
            'success': True,
            'form': t.render(c, request),
        })


def get_quantity_minimum(request):
    if request.method == 'GET':
        product_id = request.GET.get('product_id', '')
        unit_id = request.GET.get('unit_id', '')
        product_detail_set = ProductDetail.objects.filter(product__id=product_id, unit__id=unit_id)
        if product_detail_set.exists():
            product_detail_obj = product_detail_set.last()
            quantity_minimum = product_detail_obj.quantity_minimum
            price_sale = product_detail_obj.price_sale
            price_purchase = product_detail_obj.price_purchase
            unit_name = product_detail_obj.unit.name
            unit_description = product_detail_obj.unit.description

            return JsonResponse({
                'quantity_minimum': round(quantity_minimum, 0),
                'price_sale': price_sale,
                'price_purchase': price_purchase,
                'unit_name': unit_name,
                'unit_description': unit_description
            }, status=HTTPStatus.OK)
        else:
            return JsonResponse({
                'message': 'No existe unidades'
            }, status=HTTPStatus.OK)


def get_units_product(request):
    id_product = request.GET.get('ip', '')
    product_obj = Product.objects.get(pk=int(id_product))
    product_obj = Product.objects.get(pk=int(id_product))
    units = Unit.objects.filter(productdetail__product=product_obj)
    units_serialized_obj = serializers.serialize('json', units)

    user_id = request.user.id
    user_obj = User.objects.get(id=user_id)
    subsidiary_obj = get_subsidiary_by_user(user_obj)
    stock = 0
    product_store_set = ProductStore.objects.filter(product_id=id_product,
                                                    subsidiary_store__subsidiary=subsidiary_obj,
                                                    subsidiary_store__category='V')
    if product_store_set.exists():
        product_store_obj = product_store_set.last()
        stock = product_store_obj.stock
    return JsonResponse({
        'units': units_serialized_obj,
        'stock': stock,
    }, status=HTTPStatus.OK)


def update_state_annular_purchase(request):
    if request.method == 'GET':
        id_purchase = request.GET.get('pk', '')
        purchase_obj = Purchase.objects.get(pk=int(id_purchase))
        contract_detail_purchase = ContractDetailPurchase.objects.filter(purchase=purchase_obj)
        contract_detail_purchase.delete()

        if purchase_obj.status == 'A':
            data = {'error': 'LA COMPRA YA ESTA APROBADA NO ES POSIBLE ANULAR'}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response
        purchase_obj.status = 'N'
        purchase_obj.save()
    return JsonResponse({
        'message': 'COMPRA ANULADA CORRECTAMENTE',

    }, status=HTTPStatus.OK)


def report_purchases_all(request):
    user_id = request.user.id
    user_obj = User.objects.get(id=user_id)
    subsidiary_obj = get_subsidiary_by_user(user_obj)
    if request.method == 'GET':
        mydate = datetime.now()
        formatdate = mydate.strftime("%Y-%m-%d")
        start_date = mydate.replace(day=1).strftime("%Y-%m-%d")

        return render(request, 'buys/report_purchases_all.html', {
            'formatdate': formatdate,
            'start_date': start_date,
        })

    elif request.method == 'POST':
        start_date = str(request.POST.get('start-date'))
        end_date = str(request.POST.get('end-date'))
        type_document = str(request.POST.get('type-document'))

        # El campo type_bill fue reemplazado por bill_status. "FACTURAS"
        # equivale a compras con factura (bill_status='C').
        purchase_set = Purchase.objects.filter(
            purchase_date__range=[start_date, end_date],
            status__in=['S', 'A'],
        )
        if subsidiary_obj is not None:
            purchase_set = purchase_set.filter(subsidiary=subsidiary_obj)
        if type_document == 'F':
            purchase_set = purchase_set.filter(bill_status='C')

        purchase_set = purchase_set.select_related('subsidiary', 'supplier').prefetch_related(
            Prefetch(
                'purchasedetail_set', queryset=PurchaseDetail.objects.select_related('unit', 'product')
            )
        ).annotate(
            sum_total=Subquery(
                PurchaseDetail.objects.filter(purchase_id=OuterRef('id')).annotate(
                    return_sum_total=Sum(F('quantity') * F('price_unit'))).values('return_sum_total')[:1]
            )
        ).order_by('purchase_date', 'id')

        context = get_all_purchases(purchase_set=purchase_set)

        purchase_dict = context.get('purchase_set')
        sum_all_total = context.get('sum_all_total')
        base_amount = context.get('base_amount')
        igv = context.get('igv')

        tpl = loader.get_template('buys/report_purchases_all_grid.html')
        context = ({
            'purchase_set': purchase_dict,
            'sum_all_total': sum_all_total,
            'base_amount': base_amount,
            'igv': igv,
        })
        return JsonResponse({
            'grid': tpl.render(context, request),
        }, status=HTTPStatus.OK)


def get_all_purchases(purchase_set):
    sum_all_total = 0
    purchase_dict = []

    for p in purchase_set.all():

        total = float(p.sum_total or 0)
        base_amount = total / float(1.18)
        igv = total - base_amount

        product_details = []
        subtotal = 0
        for pd in p.purchasedetail_set.all():
            price_unit = float(pd.price_unit or 0)
            quantity = float(pd.quantity or 0)
            product_details.append({
                'id': pd.product.name if pd.product else '-',
                'product': pd.product.name if pd.product else '-',
                'quantity': str(quantity),
                'unit': pd.unit.name if pd.unit else '-',
                'price_unit': round(price_unit, 2),
            })
            subtotal += quantity * price_unit

        # Una compra sin detalle debe ocupar una fila válida en la tabla.
        if not product_details:
            product_details.append({
                'id': '-', 'product': '-', 'quantity': '-', 'unit': '-', 'price_unit': '-',
            })

        item_purchase = {
            'id': p.id,
            'supplier': p.supplier.name if p.supplier else '-',
            'purchase_date': p.purchase_date,
            'bill_status': p.get_bill_status_display(),
            'bill_number': p.bill_number or '-',
            'status': p.get_status_display(),
            'purchase_detail_set': product_details,
            'purchase_detail_count': len(product_details),
            'base_amount': round(base_amount, 2),
            'igv': round(igv, 2),
            'sum_total': round(total, 2),
            'subtotal': round(subtotal, 2),
            'subsidiary': p.subsidiary.name if p.subsidiary else '-',
        }
        sum_all_total += total
        purchase_dict.append(item_purchase)

    base_amount = float(sum_all_total) / 1.18
    igv = float(sum_all_total) - base_amount

    context = ({
        'purchase_set': purchase_dict,
        'sum_all_total': '{:,.2f}'.format(sum_all_total),
        'base_amount': '{:,.2f}'.format(base_amount),
        'igv': '{:,.2f}'.format(igv),
    })

    return context


def report_purchases_by_supplier(request):
    user_id = request.user.id
    user_obj = User.objects.get(id=user_id)
    subsidiary_obj = get_subsidiary_by_user(user_obj)

    if request.method == 'GET':
        mydate = datetime.now()
        formatdate = mydate.strftime("%Y-%m-%d")
        start_date = mydate.replace(day=1).strftime("%Y-%m-%d")

        return render(request, 'buys/report_purchases_by_supplier.html', {
            'formatdate': formatdate,
            'start_date': start_date,
        })
    elif request.method == 'POST':
        start_date = str(request.POST.get('start-date'))
        end_date = str(request.POST.get('end-date'))

        def format_period_date(value):
            try:
                return datetime.strptime(value, '%Y-%m-%d').strftime('%d/%m/%Y')
            except (TypeError, ValueError):
                return value or '-'

        purchase_set = PurchaseDetail.objects.filter(
            purchase__status='A',
            purchase__purchase_date__range=[start_date, end_date],
            purchase__supplier__isnull=False,
        )
        if subsidiary_obj is not None:
            purchase_set = purchase_set.filter(purchase__subsidiary=subsidiary_obj)

        sector_labels = dict(Supplier._meta.get_field('sector').choices)
        purchase_detail_set = purchase_set.values(
            'purchase__supplier__id',
            'purchase__supplier__name',
            'purchase__supplier__business_name',
            'purchase__supplier__sector',
        ).annotate(
            total=Sum(F('price_unit') * F('quantity')),
            purchase_count=Count('purchase__id', distinct=True),
            last_purchase=Max('purchase__purchase_date'),
        ).order_by('-total')

        raw_rows = []
        sum_total = decimal.Decimal('0')
        purchase_count = 0
        for p in purchase_detail_set:
            total = round(decimal.Decimal(p['total'] or 0), 2)
            supplier_name = p['purchase__supplier__name'] or p['purchase__supplier__business_name'] or '-'
            business_name = p['purchase__supplier__business_name'] or supplier_name
            sector = p['purchase__supplier__sector']
            last_purchase = p['last_purchase']
            raw_rows.append({
                'supplier_id': p['purchase__supplier__id'],
                'supplier_name': supplier_name,
                'business_name': business_name,
                'category_name': sector_labels.get(sector, sector or 'NO ESPECIFICA'),
                'purchase_count': p['purchase_count'] or 0,
                'last_purchase': last_purchase.strftime('%d/%m/%Y') if last_purchase else '-',
                'total_value': total,
            })
            sum_total += total
            purchase_count += p['purchase_count'] or 0

        for row in raw_rows:
            share = (row['total_value'] / sum_total * 100) if sum_total else decimal.Decimal('0')
            row['total'] = '{:,}'.format(row['total_value'])
            row['share'] = '{:.1f}%'.format(float(share))

        tpl = loader.get_template('buys/report_purchases_by_supplier_grid.html')
        context = ({
            'purchase_dict': raw_rows,
            'sum_total': '{:,}'.format(round(sum_total, 2)),
            'supplier_count': len(raw_rows),
            'purchase_count': purchase_count,
            'start_date': format_period_date(start_date),
            'end_date': format_period_date(end_date),
            'subsidiary_name': subsidiary_obj.name if subsidiary_obj else 'TODAS LAS SUCURSALES',
        })
        return JsonResponse({
            'grid': tpl.render(context, request),
        }, status=HTTPStatus.OK)


def get_purchases_by_provider_category(request):
    user_id = request.user.id
    user_obj = User.objects.get(id=user_id)
    subsidiary_obj = get_subsidiary_by_user(user_obj)

    if request.method == 'GET':
        mydate = datetime.now()
        formatdate = mydate.strftime("%Y-%m-%d")

        return render(request, 'buys/report_purchases_by_provider_category.html', {
            'formatdate': formatdate,
            'category_set': Supplier._meta.get_field('sector').choices,
        })

    elif request.method == 'POST':
        start_date = str(request.POST.get('start-date'))
        end_date = str(request.POST.get('end-date'))
        category_id = str(request.POST.get('category'))
        purchase_dict = []
        sum_total = 0
        purchase_detail_set = PurchaseDetail.objects.filter(purchase__subsidiary__id=subsidiary_obj.id,
                                                            purchase__supplier__sector=category_id,
                                                            purchase__status='A',
                                                            purchase__purchase_date__range=[start_date,
                                                                                            end_date]).values(
            'purchase__supplier__id', 'purchase__supplier__name', 'purchase__supplier__business_name').exclude(
            purchase__supplier__id__in=[1, 363, 364, 369]).annotate(
            total=Sum(F('price_unit') * F('quantity'))).order_by('-total')

        for p in purchase_detail_set:
            supplier_id = p['purchase__supplier__id']
            supplier_name = p['purchase__supplier__name']
            business_name = p['purchase__supplier__business_name']
            total = round(decimal.Decimal(p['total']), 2)
            item_purchase = {
                'supplier_id': supplier_id,
                'supplier_name': supplier_name,
                'business_name': business_name,
                'total': '{:,}'.format(total)
            }
            purchase_dict.append(item_purchase)

            sum_total += total

        tpl = loader.get_template('buys/report_purchases_by_provider_category_grid.html')
        context = ({
            'purchase_dict': purchase_dict,
            'sum_total': '{:,}'.format(round(decimal.Decimal(sum_total), 2)),
        })
        return JsonResponse({
            'grid': tpl.render(context, request),
        }, status=HTTPStatus.OK)


def get_buy_list(request, contract_detail=None):
    user_id = request.user.id
    user_obj = User.objects.get(id=user_id)
    subsidiary_obj = get_subsidiary_by_user(user_obj)

    contract_detail_obj = None
    contract_detail_item_set = None
    contract_dict = []
    client = []
    if contract_detail is not None:
        contract_detail_obj = ContractDetail.objects.get(id=int(contract_detail))
        contract_detail_item_set = ContractDetailItem.objects.filter(contract_detail__id=contract_detail)
        client_reference_set = Client.objects.filter(id=contract_detail_obj.contract.client.id)

        for c in client_reference_set:
            client_address_set = c.clientaddress_set.all()
            if client_address_set.exists():
                address_dict = [{
                    'id': cd.id,
                    'address': cd.address,
                    'district': cd.district.description,
                } for cd in client_address_set]
            else:
                address_dict = []

            client.append({
                'id': c.id,
                'names': c.names,
                'type_client_display': c.get_type_client_display(),
                'type_client': c.type_client,
                'number': c.clienttype_set.last().document_number,
                'address': address_dict
            })

        for counter, d in enumerate(contract_detail_item_set, start=1):
            item_contract = {
                'contract_detail_id': d.contract_detail.id,
                'id': d.id,
                'product_id': d.product.id,
                'product_name': d.product.name,
                'product_brand': d.product.product_brand.name,
                'quantity': d.quantity,
                'counter': counter,
                'units': []
            }
            # for u in Unit.objects.filter(productdetail__product__id=d.product.id).all():
            for pd in ProductDetail.objects.filter(product_id=d.product.id).all():
                item_units = {
                    'id': pd.id,
                    'unit_id': pd.unit.id,
                    'unit_name': pd.unit.name,
                    'quantity_minimum': round(pd.quantity_minimum, 0),
                }
                item_contract.get('units').append(item_units)
            contract_dict.append(item_contract)
    supplier_obj = Supplier.objects.all()
    product_obj = Product.objects.all()
    # unitmeasurement_obj = Unit.objects.all()
    my_date = datetime.now()
    formatdate = my_date.strftime("%Y-%m-%d")
    year = my_date.strftime("%Y")
    correlative = get_correlative_by_subsidiary(subsidiary_obj, year)
    return render(request, 'buys/buy_list.html', {
        'supplier_obj': supplier_obj,
        # 'unitmeasurement_obj': unitmeasurement_obj,
        'product_obj': product_obj,
        # 'choices_payments': TransactionPayment._meta.get_field('type').choices,
        'choices_payments_purchase': Purchase._meta.get_field('payment_method').choices,
        'formatdate': formatdate,
        'supplier_set': Supplier.objects.all(),
        'client_set': Client.objects.all(),
        'subsidiary_set': Subsidiary.objects.all().order_by('id'),
        'contract_detail_obj': contract_detail_obj,
        'client': json.dumps(client),
        'contract_detail_item_set': contract_detail_item_set,
        'contract_dict': contract_dict,
        'correlative': str(correlative).zfill(4)
    })


def get_buys_by_contract(request):
    if request.method == 'GET':
        selected_data = json.loads(request.GET.get('selectedData', '{}') or '{}')
        selected_data_list = []
        if not isinstance(selected_data, dict):
            selected_data = {}

        for product_id, data in selected_data.items():
            contract_details = ContractDetail.objects.filter(
                id__in=data.get('contractDetailIDs', [])
            )
            if not contract_details.exists():
                continue
            product_obj = Product.objects.get(id=product_id)
            units = []

            for pd in ProductDetail.objects.filter(product_id=product_id):
                unit_data = {
                    'id': pd.id,
                    'unit_id': pd.unit.id,
                    'unit_name': pd.unit.name,
                    'quantity_minimum': round(pd.quantity_minimum, 0),
                }
                units.append(unit_data)

            contract_obj = contract_details.first().contract
            contract_data = []
            for c in contract_details:
                item_contract_detail = {
                    'contract_detail_id': c.id,
                    'nro_quota': c.nro_quota,
                    'date': c.date,
                }
                contract_data.append(item_contract_detail)

            client_data = []
            client_reference_set = Client.objects.filter(id=contract_obj.client.id)
            for c in client_reference_set:
                client_address_set = c.clientaddress_set.all()
                if client_address_set.exists():
                    address_dict = [{
                        'id': cd.id,
                        'address': cd.address,
                        'district': cd.district.description if cd.district else '',
                    } for cd in client_address_set]
                else:
                    address_dict = []

                client_data.append({
                    'id': c.id,
                    'names': c.names,
                    'type_client_display': c.get_type_client_display(),
                    'type_client': c.type_client,
                    'number': c.clienttype_set.last().document_number,
                    'address': address_dict
                })

            item = {
                'product_id': product_id,
                'product_name': product_obj.name,
                'quantity': data.get('quantity', 0),
                # 'contract_detail': contract_detail_ids,
                'contract_id': contract_obj.id,
                'contract_number': contract_obj.contract_number,
                'client_data': client_data,
                'contract_data': contract_data,
                'units': units
            }

            selected_data_list.append(item)
        json_data = json.dumps(selected_data_list, cls=DjangoJSONEncoder)

        return JsonResponse({'redirect_url': f'/buys/buy_list?selected_data={json_data}'})


def get_address_by_supplier_id(request):
    if request.method == 'GET':
        supplier_id = request.GET.get('supplier_id', '')
        supplier_obj = Supplier.objects.get(id=int(supplier_id))
        supplier_address_set = SupplierAddress.objects.filter(supplier=supplier_obj)
        return JsonResponse({
            'supplier_address_set': serializers.serialize('json', supplier_address_set),
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def get_address_by_client_id(request):
    if request.method == 'GET':
        client_id = request.GET.get('client_id', '')
        client_obj = Client.objects.get(id=int(client_id))
        client_address_set = ClientAddress.objects.filter(client=client_obj)
        return JsonResponse({
            'client_address_set': serializers.serialize('json', client_address_set),
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def get_product_by_criteria_table(request):
    if request.method == 'GET':
        user_id = request.user.id
        user_obj = User.objects.get(pk=int(user_id))
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        subsidiary_store_obj = SubsidiaryStore.objects.get(subsidiary=subsidiary_obj, category='V')
        value = request.GET.get('value', '')
        array_value = value.split()
        product_query = Product.objects
        full_query = None
        product_list = []

        for i in range(0, len(array_value)):
            q = Q(name__icontains=array_value[i]) | Q(product_brand__name__icontains=array_value[i])
            if full_query is None:
                full_query = q
            else:
                full_query = full_query & q

        product_set = product_query.filter(full_query, is_enabled=True).select_related(
            'product_family', 'product_brand').order_by('id')

        if not product_set:
            data = {'error': 'NO EXISTE EL PRODUCTO, FAVOR DE INGRESAR PRODUCTO EXISTENTE.'}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response

        for e in product_set:
            unit_id = ''
            unit_name = ''
            price_sale = ''
            stock = 0
            product_store_id = ''
            product_store_set = ProductStore.objects.filter(product_id=e.id, subsidiary_store=subsidiary_store_obj)

            if product_store_set.exists():
                product_store_obj = product_store_set.first()
                stock = product_store_obj.stock
                product_store_id = product_store_obj.id

            item_product_list = {
                'id': e.id,
                'name': e.name,
                'brand': e.product_brand.name,
                'unit_dict': [],
                'stock': stock,
                'product_store_id': product_store_id
            }
            if e.productdetail_set.exists():
                for pd in e.productdetail_set.all():
                    item_unit = {
                        'unit_id': pd.unit.id,
                        'unit_name': pd.unit.name,
                        'price_sale': pd.price_sale,
                        'price_purchase': pd.price_purchase,
                        'quantity_minimum': pd.quantity_minimum
                    }
                    item_product_list.get('unit_dict').append(item_unit)
            product_list.append(item_product_list)

        return JsonResponse({
            'productList': product_list,
        }, status=HTTPStatus.OK)


def get_product_autocomplete_buys(request):
    """API para autocomplete de productos en órdenes de compra. Retorna formato compatible con Autocomplete.js"""
    if request.method == 'GET':
        search = request.GET.get('search', '').strip()
        product = []
        if search and len(search) >= 2:
            array_value = search.upper().split()
            full_query = None
            for i in range(0, len(array_value)):
                q = Q(name__icontains=array_value[i]) | Q(product_brand__name__icontains=array_value[i])
                full_query = q if full_query is None else full_query & q
            product_set = Product.objects.filter(full_query, is_enabled=True).select_related(
                'product_brand').prefetch_related(
                Prefetch('productdetail_set', queryset=ProductDetail.objects.filter(is_enabled=True).select_related('unit'))
            ).order_by('name')[:20]
            for e in product_set:
                unit_dict = []
                for pd in e.productdetail_set.all():
                    unit_display = (pd.unit.description or pd.unit.name) if pd.unit else 'UND'
                    unit_dict.append({
                        'unit_id': pd.unit.id,
                        'unit_name': unit_display,
                        'unit_code': pd.unit.name,
                        'price_sale': float(pd.price_sale or 0),
                        'price_purchase': float(pd.price_purchase or 0),
                        'quantity_minimum': float(pd.quantity_minimum or 1)
                    })
                product.append({
                    'id': e.id,
                    'names': e.name,
                    'brand': e.product_brand.name if e.product_brand else '-',
                    'unit_dict': unit_dict
                })
        return JsonResponse({'product': product}, status=HTTPStatus.OK)
    return JsonResponse({'product': []}, status=HTTPStatus.BAD_REQUEST)


def get_type_change(request):
    if request.method == 'GET':
        mydate = datetime.now()
        formatdate = mydate.strftime("%Y-%m-%d")
        money_change_set = MoneyChange.objects.filter(search_date=formatdate)

        if money_change_set.exists():
            money_change_obj = money_change_set.first()
            sell = money_change_obj.sell
            buy = money_change_obj.buy

            return JsonResponse({'sell': sell, 'buy': buy},
                                status=HTTPStatus.OK)
        else:
            r = query_apis_net_money(formatdate)

            if r.get('fecha_busqueda') == formatdate:
                sell = round(r.get('venta'), 3)
                buy = round(r.get('compra'), 3)
                search_date = r.get('fecha_busqueda')
                sunat_date = r.get('fecha_sunat')

                money_change_obj = MoneyChange(
                    search_date=search_date,
                    sunat_date=sunat_date,
                    sell=sell,
                    buy=buy
                )
                money_change_obj.save()

            else:
                data = {'error': 'NO SE OBTUVO TIPO DE CAMBIO, ACTUALICE E INTENTE DE NUEVO'}
                response = JsonResponse(data)
                response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
                return response

        return JsonResponse({'sell': sell, 'buy': buy},
                            status=HTTPStatus.OK)

    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def new_provider(request):
    t = loader.get_template('buys/buy_modal_provider.html')
    c = ({})
    return JsonResponse({
        'form': t.render(c, request),
    })


def get_sunat(request):
    if request.method == 'GET':
        nro_document = request.GET.get('nro_document', '')
        type_document = str(request.GET.get('type', ''))
        person_obj_search = Supplier.objects.filter(ruc=nro_document)
        if person_obj_search.exists():
            names = person_obj_search.last().business_name
            data = {
                'error': 'EL PROVEEDOR ' + str(names) + ' YA SE ENCUENTRA REGISTRADO'}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response
        else:
            if type_document == '01':
                type_name = 'DNI'
                r = query_apis_net_dni_ruc(nro_document, type_name)

                if r.get('numeroDocumento') == nro_document:
                    paternal_name = r.get('apellidoPaterno')
                    maternal_name = r.get('apellidoMaterno')
                    nombres = r.get('nombres')
                    result = nombres + ' ' + paternal_name + ' ' + maternal_name
                    return JsonResponse({'result': result}, status=HTTPStatus.OK)
                else:
                    data = {'error': 'NO EXISTE RUC. REGISTRE MANUAL O CORREGIRLO'}
                    response = JsonResponse(data)
                    response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
                    return response

            elif type_document == '06':
                type_name = 'RUC'
                r = query_apis_net_dni_ruc(nro_document, type_name)

                if r.get('numeroDocumento') == nro_document:
                    business_name = r.get('nombre')
                    address_business = r.get('direccion')
                    district = r.get('distrito')
                    province = r.get('provincia')
                    dep_city = r.get('departamento')
                    result = business_name
                    address = address_business + ' - ' + district + ' - ' + province + ' - ' + dep_city
                    return JsonResponse({'result': result, 'address': address}, status=HTTPStatus.OK)
                else:
                    data = {'error': 'NO EXISTE RUC. REGISTRE MANUAL O CORREGIRLO'}
                    response = JsonResponse(data)
                    response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
                    return response
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


@csrf_exempt
def save_provider(request):
    if request.method == 'POST':
        _ruc = request.POST.get('ruc_provider', '')
        _names_business = request.POST.get('name_provider', '')
        _names = request.POST.get('description_provider', '')
        _telephone = request.POST.get('phone_provider', '')
        _email = request.POST.get('email_provider', '')
        _address = request.POST.get('address_provider', '')
        if _names == '' or _names == None:
            _names = _names_business
        supplier_obj = Supplier(
            ruc=_ruc,
            business_name=_names_business,
            name=_names,
            phone=_telephone,
            email=_email,
            address=_address,
        )
        supplier_obj.save()
        return JsonResponse({
            'message': True,
            'resp': 'Se registro exitosamente',
        }, status=HTTPStatus.OK)


def report_purchases_by_subsidiary(request):
    if request.method == 'GET':
        user_id = request.user.id
        user_obj = User.objects.get(id=user_id)
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")
        start_date = my_date.replace(day=1).strftime("%Y-%m-%d")

        return render(request, 'buys/report_purchases_by_subsidiary.html', {
            'formatdate': formatdate,
            'start_date': start_date,
        })

    elif request.method == 'POST':
        date_initial = str(request.POST.get('id_date_initial'))
        date_final = str(request.POST.get('id_date_final'))
        subsidiary_set = Subsidiary.objects.all()
        purchase_dict = []
        for s in subsidiary_set:
            quantity_total = 0
            subsidiary_item = {
                'id': s.id,
                'name': s.name,
                'purchases': [],
                'quantity_total': 0,
            }
            purchase_set = Purchase.objects.filter(
                subsidiary=s.id,
                purchase_date__range=(date_initial, date_final)).prefetch_related(
                Prefetch(
                    'purchasedetail_set', queryset=PurchaseDetail.objects.select_related('unit', 'product')
                )
            ).select_related('supplier')

            for p in purchase_set:
                client_reference = ''
                address = ''
                if p.client_reference is not None:
                    client_reference = p.client_reference.names
                if p.delivery_address is not None:
                    address = p.delivery_address

                item_purchase = {
                    'id': p.id,
                    'oc_number': p.bill_number,
                    'client_reference': client_reference.upper(),
                    'address': address.upper(),
                    'date': p.purchase_date,
                    'observations': p.observation,
                    'purchase_detail': [],
                    'rowspan': p.purchasedetail_set.count(),
                }
                for pd in p.purchasedetail_set.all():
                    item_purchase_detail = {
                        'id': pd.id,
                        'quantity': round(pd.quantity, 0),
                        'product': pd.product.name,
                    }
                    quantity_total += round(pd.quantity, 0)
                    item_purchase.get('purchase_detail').append(item_purchase_detail)
                subsidiary_item.get('purchases').append(item_purchase)
            subsidiary_item['quantity_total'] = quantity_total
            purchase_dict.append(subsidiary_item)
        # print(purchase_dict)
        tpl = loader.get_template('buys/report_purchases_by_subsidiary_grid.html')
        context = ({
            'purchase_dict': purchase_dict,
            'has_purchases': any(item['purchases'] for item in purchase_dict),
        })
        return JsonResponse({
            'grid': tpl.render(context, request),
        }, status=HTTPStatus.OK)


def supplier_list(request):
    if request.method == 'GET':
        supplier_set = Supplier.objects.all().order_by('id')
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")

        return render(request, 'buys/supplier_list.html', {
            'formatdate': formatdate,
            'supplier_set': supplier_set,
            'districts': District.objects.all().order_by('description'),
        })


def modal_supplier_create(request):
    if request.method == 'GET':
        my_date = datetime.now()
        date_now = my_date.strftime("%Y-%m-%d")

        t = loader.get_template('buys/supplier_create.html')
        c = ({
            'date_now': date_now,
            'districts': District.objects.all(),
        })
        return JsonResponse({
            'form': t.render(c, request),
        })


def save_supplier(request):
    if request.method == 'GET':
        supplier_request = request.GET.get('supplier', '')
        data_supplier = json.loads(supplier_request)

        document_number = str(data_supplier["document_number"])
        names = str(data_supplier["names"])
        phone = str(data_supplier["phone"])
        email = str(data_supplier["email"])
        contact_name = str(data_supplier["contact_name"])

        supplier_obj = Supplier(
            name=names.upper(),
            business_name=names.upper(),
            ruc=document_number,
            phone=phone,
            email=email,
            contact_names=contact_name.upper(),
        )
        supplier_obj.save()

        for d in data_supplier['Addresses']:
            new_address = str(d['new_address'])
            district = str(d['district'])
            type_address = str(d['type_address'])

            district_obj = District.objects.get(id=district)

            supplier_address_obj = SupplierAddress(
                supplier=supplier_obj,
                address=new_address.upper(),
                district=district_obj,
                type_address=type_address
            )
            supplier_address_obj.save()

        if data_supplier['accountNumbers'] != '':
            for a in data_supplier['accountNumbers']:
                account_number = str(a['account'])
                bank = str(a['bank'])
                supplier_account_obj = SupplierAccounts(
                    account=account_number,
                    bank=bank,
                    supplier=supplier_obj,
                )
                supplier_account_obj.save()

        return JsonResponse({
            'success': True,
            'message': 'Proveedor Registrado',
        }, status=HTTPStatus.OK)
    return JsonResponse({'error': True, 'message': 'Error de peticion.'})


def modal_supplier_update(request):
    if request.method == 'GET':
        pk = request.GET.get('pk', '')
        supplier_obj = None
        if pk:
            supplier_obj = Supplier.objects.get(id=int(pk))
        t = loader.get_template('buys/supplier_update.html')
        c = ({
            'supplier_obj': supplier_obj,
            'districts': District.objects.all(),
        })
        return JsonResponse({
            'form': t.render(c, request),
        })


def update_supplier(request):
    if request.method == 'GET':
        supplier_request = request.GET.get('supplier', '')
        data_supplier = json.loads(supplier_request)
        supplier_id = str(data_supplier["supplier_id"])
        document_number = str(data_supplier["document_number"])
        names = str(data_supplier["names"])
        phone = str(data_supplier["phone"])
        email = str(data_supplier["email"])
        contact_name = str(data_supplier["contact_name"])

        if supplier_id:
            supplier_obj = Supplier.objects.get(id=int(supplier_id))
            supplier_obj.ruc = document_number
            supplier_obj.names = names.upper()
            supplier_obj.business_name = names.upper()
            supplier_obj.phone = phone
            supplier_obj.email = email
            supplier_obj.contact_names = contact_name
            supplier_obj.save()

            supplier_to_delete = SupplierAddress.objects.filter(supplier=supplier_obj)
            supplier_to_delete.delete()

            for d in data_supplier['Addresses']:
                new_address = str(d['new_address'])
                district = str(d['district'])
                type_address = str(d['type_address'])

                district_obj = District.objects.get(id=district)

                supplier_address_obj = SupplierAddress(
                    supplier=supplier_obj,
                    address=new_address.upper(),
                    district=district_obj,
                    type_address=type_address
                )
                supplier_address_obj.save()

            if data_supplier['accountNumbers'] != '':
                supplier_account_to_delete = SupplierAccounts.objects.filter(supplier=supplier_obj)
                supplier_account_to_delete.delete()

                for a in data_supplier['accountNumbers']:
                    account_number = str(a['account'])
                    bank = str(a['bank'])
                    supplier_account_obj = SupplierAccounts(
                        account=account_number,
                        bank=bank.upper(),
                        supplier=supplier_obj,
                    )
                    supplier_account_obj.save()

            return JsonResponse({
                'success': True,
                'message': 'Proveedor Actualizado correctamente',
            }, status=HTTPStatus.OK)
    return JsonResponse({'error': True, 'message': 'Error de peticion.'})


def _contract_status_filter(status):
    status = (status or 'ALL').upper()
    if status not in ('P', 'C', 'ALL'):
        status = 'ALL'
    return status


def _contracts_queryset(year, status):
    contract_set = Contract.objects.filter(register_date__year=year).order_by('id')
    if status == 'P':
        contract_set = contract_set.filter(status='P')
    elif status == 'C':
        contract_set = contract_set.filter(status='C')
    return contract_set


def _contract_status_counts(year):
    if not year:
        return {'P': 0, 'C': 0, 'ALL': 0}
    base = Contract.objects.filter(register_date__year=year)
    return {
        'P': base.filter(status='P').count(),
        'C': base.filter(status='C').count(),
        'ALL': base.count(),
    }


def _can_change_contract_status(user):
    return bool(getattr(user, 'is_authenticated', False) and get_access(user).can_manage)


@csrf_exempt
def contract_list(request):
    can_change = _can_change_contract_status(request.user)
    if request.method == 'GET':
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")
        years = list(
            Contract.objects
            .exclude(register_date__isnull=True)
            .annotate(year=ExtractYear('register_date'))
            .values_list('year', flat=True)
            .distinct()
            .order_by('year')
        )
        years = [year for year in years if year is not None]

        last_year = max(years) if years else None
        status_filter = _contract_status_filter(request.GET.get('status'))
        contract_set = _contracts_queryset(last_year, status_filter) if last_year else Contract.objects.none()
        contract_dict = get_contract_data(contract_set)

        return render(request, 'buys/contract_list.html', {
            'years': years,
            'date_now': formatdate,
            'contract_dict': contract_dict,
            'contract_set': contract_set,
            'last_year': last_year,
            'product_set': Product.objects.filter(is_enabled=True),
            'status_filter': status_filter,
            'status_choices': Contract.STATUS_CHOICES,
            'status_counts': _contract_status_counts(last_year),
            'can_change_contract_status': can_change,
        })

    if request.method == 'POST':
        data = json.loads(request.body)
        year = data.get('year')
        status_filter = _contract_status_filter(data.get('status'))
        contract_set = _contracts_queryset(year, status_filter) if year else Contract.objects.none()

        contract_dict = get_contract_data(contract_set)

        tpl = loader.get_template('buys/contract_grid_list.html')
        context = {
            'contract_dict': contract_dict,
            'contract_set': contract_set,
            'product_set': Product.objects.filter(is_enabled=True),
            'status_choices': Contract.STATUS_CHOICES,
            'can_change_contract_status': can_change,
        }

        return JsonResponse({
            'grid': tpl.render(context, request),
            'counts': _contract_status_counts(year),
        }, status=HTTPStatus.OK)


@csrf_exempt
def update_contract_status(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'message': 'Error de petición.'}, status=HTTPStatus.BAD_REQUEST)
    if not _can_change_contract_status(request.user):
        return JsonResponse({
            'success': False,
            'message': 'Solo un administrador puede cambiar el estado del contrato.',
        }, status=HTTPStatus.FORBIDDEN)

    pk = request.POST.get('pk', '')
    status = (request.POST.get('status') or '').upper()
    valid_status = dict(Contract.STATUS_CHOICES)
    if status not in valid_status:
        return JsonResponse({'success': False, 'message': 'Estado no válido.'}, status=HTTPStatus.BAD_REQUEST)

    try:
        contract_obj = Contract.objects.get(id=int(pk))
    except (Contract.DoesNotExist, TypeError, ValueError):
        return JsonResponse({'success': False, 'message': 'Contrato no encontrado.'}, status=HTTPStatus.BAD_REQUEST)

    contract_obj.status = status
    contract_obj.save(update_fields=['status'])
    return JsonResponse({
        'success': True,
        'message': 'Estado actualizado a %s.' % valid_status[status],
        'status': status,
        'status_display': valid_status[status],
    }, status=HTTPStatus.OK)


def get_contract_data(contract_set):
    contract_dict = []

    for c in contract_set:
        item_contract = {
            'id': c.id,
            'contract_number': c.contract_number,
            'client': c.client.names if c.client else 'Cliente no definido',
            'register_date': c.register_date,
            'status': c.get_status_display(),
            'status_code': c.status,
            'observation': c.observation,
            'contract_detail': []
        }

        for d in c.contractdetail_set.all().order_by('id'):
            item_detail = {
                'id': d.id,
                'nro_quota': d.nro_quota,
                'date': d.date,
                'purchase': None,
                'bill_number': None,
                'guide': None,
                'guide_serial': None,
                'guide_correlative': None,
                'order': None,
                'order_serial': None,
                'order_correlative': None,
                'contract_detail_item': []
            }

            if d.contractdetailpurchase_set.last():
                purchase_data = d.contractdetailpurchase_set.last().purchase
                if purchase_data:
                    item_detail['purchase'] = purchase_data.id
                    item_detail['bill_number'] = purchase_data.bill_number

            if d.guide_set.exists():
                last_guide = d.guide_set.last()
                item_detail.update({
                    'guide': last_guide.id,
                    'guide_serial': last_guide.serial,
                    'guide_correlative': last_guide.correlative
                })

            if d.order:
                item_detail.update({
                    'order': d.order.id,
                    'order_serial': d.order.serial,
                    'order_correlative': d.order.correlative
                })

            for e in d.contractdetailitem_set.all():
                item = {
                    'id': e.id,
                    'product_id': e.product.id,
                    'quantity': e.quantity,
                    'product_name': e.product.name,
                    'unit_id': e.unit_id,
                    'unit_name': e.unit.name if e.unit else 'UND',
                }
                item_detail['contract_detail_item'].append(item)

            item_contract['contract_detail'].append(item_detail)

        contract_dict.append(item_contract)

    return contract_dict


def modal_contract_create(request):
    if request.method == 'GET':
        my_date = datetime.now()
        date_now = my_date.strftime("%Y-%m-%d")

        t = loader.get_template('buys/contract_create.html')
        c = ({
            'date_now': date_now,
            'client_set': Client.objects.all(),
            'product_set': Product.objects.filter(is_enabled=True).order_by('id'),
            'user_set': User.objects.filter(is_active=True, is_superuser=False)
        })
        return JsonResponse({
            'form': t.render(c, request),
        })


def save_contract(request):
    if request.method == 'GET':
        contract_request = request.GET.get('contract', '')
        data_contract = json.loads(contract_request)

        client = data_contract["client"]
        number_contract = str(data_contract["number_contract"])
        client_obj = Client.objects.get(id=int(client))

        contract_set = Contract.objects.filter(client=client_obj, contract_number=number_contract)
        if contract_set.exists():
            return JsonResponse({
                'success': False,
                'message': 'EL CONTRATO, YA SE ENCUENTRA REGISTRADO'
            }, status=HTTPStatus.OK)

        user_id = request.user.id
        user_obj = User.objects.get(pk=int(user_id))
        subsidiary_obj = get_subsidiary_by_user(user_obj)

        observation = str(data_contract["observation"])
        register_date = str(data_contract["register_date"])
        user_log = data_contract["user"]

        user_log_obj = User.objects.get(id=int(user_log))

        contract_obj = Contract(
            contract_number=number_contract.upper(),
            register_date=register_date,
            client=client_obj,
            observation=observation,
            user=user_log_obj,
            subsidiary=subsidiary_obj,
        )
        contract_obj.save()

        for c in data_contract['dates']:
            date_quota = str(c['date_quota'])
            nro_quota = c['nro_quota']
            contract_detail_obj = ContractDetail(
                contract=contract_obj,
                nro_quota=nro_quota,
                date=date_quota,
            )
            contract_detail_obj.save()
            for i in c['items']:
                product = i['product']
                unit = i.get('unit', None)
                quantity = i['quantity']
                price_unit = decimal.Decimal(i['price_unit'])
                product_obj = Product.objects.get(id=int(product))
                unit_obj = None
                if unit and unit != '0':
                    unit_obj = Unit.objects.get(id=int(unit))
                contract_detail_item_obj = ContractDetailItem(
                    quantity=quantity,
                    product=product_obj,
                    unit=unit_obj,
                    contract_detail=contract_detail_obj,
                    price_unit=price_unit
                )
                contract_detail_item_obj.save()
        return JsonResponse({
            'success': True,
            'message': 'Contrato Registrado',
        }, status=HTTPStatus.OK)
    return JsonResponse({'error': True, 'message': 'Error de peticion.'})


def modal_update_contract(request):
    if request.method == 'GET':
        my_date = datetime.now()
        date_now = my_date.strftime("%Y-%m-%d")
        pk = int(request.GET.get('pk', ''))
        contract_obj = Contract.objects.get(id=pk)
        sum_quantity = contract_obj.sum_quantity_contract_detail()
        sum_amount = contract_obj.sum_amount_contract_detail()
        # contract_detail_dict = []
        # for cd in contract_obj.contractdetail_set:
        #     item_contract_detail = {
        #         'id': cd.id,
        #         'nro_quota': cd.nro_quota,
        #         'date': cd.date
        #     }
        #     for ci in cd.contractdetailitem_set:
        #         item_c_item = {
        #             'id': ci.id,
        #             'quantity': ci.quantity
        #         }
        check_oc = False
        contract_detail_set = ContractDetail.objects.filter(contract=contract_obj)
        for c in contract_detail_set:
            contract_detail_purchase_set = ContractDetailPurchase.objects.filter(contract_detail=c)
            if contract_detail_purchase_set.exists():
                check_oc = True
                break

        t = loader.get_template('buys/contract_update.html')
        c = ({
            'date_now': date_now,
            'client_set': Client.objects.all(),
            'product_set': Product.objects.filter(is_enabled=True),
            'user_set': User.objects.filter(is_active=True, is_superuser=False),
            'contract_obj': contract_obj,
            'sum_quantity': sum_quantity,
            'sum_amount': sum_amount,
            'check_oc': check_oc,
            'status_choices': Contract.STATUS_CHOICES,
            'can_change_contract_status': _can_change_contract_status(request.user),
        })
        return JsonResponse({
            'form': t.render(c, request),
        })


def check_oc_update(request):
    if request.method == 'GET':
        contract = int(request.GET.get('contract', ''))
        flag = False
        contract_detail_set = ContractDetail.objects.filter(contract__id=contract)
        for c in contract_detail_set:
            contract_detail_purchase_set = ContractDetailPurchase.objects.filter(contract_detail=c)
            if contract_detail_purchase_set.exists():
                flag = True
                break
        return JsonResponse({
            'status': 'OK',
            'flag': flag,
        }, status=HTTPStatus.OK)


@csrf_exempt
def save_update_contract(request):
    if request.method == 'POST':
        detail_raw = request.POST.get('detail_update', '')
        try:
            detail_update = json.loads(detail_raw) if detail_raw else []
        except json.JSONDecodeError:
            return JsonResponse({
                'success': False,
                'message': 'Datos de detalle inválidos. Recargue la página e intente nuevamente.'
            }, status=HTTPStatus.BAD_REQUEST)

        if not detail_update:
            return JsonResponse({
                'success': False,
                'message': 'No se recibieron fechas de entrega para actualizar.'
            }, status=HTTPStatus.BAD_REQUEST)

        _contract = request.POST.get('contract', '')
        _number_contract = request.POST.get('number_contract_update', '')
        _register_date = request.POST.get('register_date_update', '')
        _client = request.POST.get('client', '')
        _observation = request.POST.get('observations_update', '')
        _user = request.POST.get('user_update', '')

        user_obj = User.objects.get(id=int(_user))
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        contract_update_obj = Contract.objects.get(id=int(_contract))
        client_obj = Client.objects.get(id=int(_client))

        contract_update_obj.contract_number = _number_contract
        contract_update_obj.client = client_obj
        contract_update_obj.register_date = _register_date
        contract_update_obj.subsidiary = subsidiary_obj
        contract_update_obj.observation = _observation
        contract_update_obj.user = user_obj
        contract_update_obj.save()

        with transaction.atomic():
            def parse_decimal_value(value):
                return decimal.Decimal(str(value).replace(',', ''))

            for d in detail_update:
                type_detail = str(d.get('type', 'E'))
                nro_quota = str(d.get('nro_quota', ''))
                date_quota = str(d.get('date_quota', ''))

                if type_detail == 'E':
                    contract_detail = int(d['contract_detail'])
                    contract_detail_obj = ContractDetail.objects.get(id=contract_detail)
                    contract_detail_obj.nro_quota = nro_quota
                    contract_detail_obj.date = date_quota
                    contract_detail_obj.save()
                    for i in d['items']:
                        product = i['product']
                        unit = i.get('unit', None)
                        quantity = parse_decimal_value(i['quantity'])
                        price_unit = parse_decimal_value(i['price_unit'])
                        contract_detail_item = i['contract_detail_item']
                        contract_detail_item_obj = ContractDetailItem.objects.get(id=int(contract_detail_item))
                        product_obj = Product.objects.get(id=int(product))
                        unit_obj = None
                        if unit and unit != '0':
                            unit_obj = Unit.objects.get(id=int(unit))
                        contract_detail_item_obj.quantity = quantity
                        contract_detail_item_obj.product = product_obj
                        contract_detail_item_obj.unit = unit_obj
                        contract_detail_item_obj.price_unit = price_unit
                        contract_detail_item_obj.contract_detail = contract_detail_obj
                        contract_detail_item_obj.save()
                elif type_detail == 'B':
                    contract_detail = int(d['contract_detail'])
                    for i in d['items']:
                        quantity = parse_decimal_value(i['quantity'])
                        price_unit = parse_decimal_value(i['price_unit'])
                        contract_detail_item = i['contract_detail_item']
                        contract_detail_item_obj = ContractDetailItem.objects.get(
                            id=int(contract_detail_item),
                            contract_detail_id=contract_detail
                        )
                        contract_detail_item_obj.quantity = quantity
                        contract_detail_item_obj.price_unit = price_unit
                        contract_detail_item_obj.save(update_fields=['quantity', 'price_unit'])
                elif type_detail == 'N':
                    new_contract_detail_obj = ContractDetail(
                        contract=contract_update_obj,
                        nro_quota=nro_quota,
                        date=date_quota,
                    )
                    new_contract_detail_obj.save()
                    for i in d['items']:
                        product = i['product']
                        unit = i.get('unit', None)
                        quantity = parse_decimal_value(i['quantity'])
                        price_unit = parse_decimal_value(i['price_unit'])
                        product_obj = Product.objects.get(id=int(product))
                        unit_obj = None
                        if unit and unit != '0':
                            unit_obj = Unit.objects.get(id=int(unit))
                        new_contract_detail_item_obj = ContractDetailItem(
                            quantity=quantity,
                            product=product_obj,
                            unit=unit_obj,
                            contract_detail=new_contract_detail_obj,
                            price_unit=price_unit
                        )
                        new_contract_detail_item_obj.save()
        return JsonResponse({
            'success': True,
            'message': 'CONTRATO ACTUALIZADO'
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error contactar con sistemas'}, status=HTTPStatus.BAD_REQUEST)


def assign_store_modal(request):
    if request.method == 'GET':
        array_purchases = request.GET.get('array_purchases', '')
        print(array_purchases)

        t = loader.get_template('buys/assign_store_modal.html')
        c = ({
            'client_set': Client.objects.all(),
            'product_set': Product.objects.filter(is_enabled=True)
        })
        return JsonResponse({
            'form': t.render(c, request),
        })


def bill_list(request):
    if request.method == 'GET':
        purchase_set = Purchase.objects.all().order_by('id')
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")
        users = User.objects.all()

        return render(request, 'buys/bill_list.html', {
            'formatdate': formatdate,
            'purchase_set': purchase_set,
            'users': users,
        })


def get_purchase_detail(request):
    if request.method == 'GET':
        purchase_id = request.GET.get('id', '')
        detail_purchase_dict = []
        detail_purchase_set = PurchaseDetail.objects.filter(purchase_id=purchase_id)
        for d in detail_purchase_set:
            detail_total = d.price_unit * d.quantity
            item = {
                'id': d.id,
                'purchase_id': d.purchase.id,
                'quantity': round(d.quantity, 2),
                'price_unit': round(d.price_unit, 2),
                'detail_total': round(d.multiplicate(), 2),
                'unit_id': d.unit.id,
                'unit_name': d.unit.name,
                'product_id': d.product.id,
                'product_name': d.product.name,
                'product_code': d.product.code
            }
            detail_purchase_dict.append(item)

        return JsonResponse({
            'message': 'Agregado.',
            'detail_purchase_dict': detail_purchase_dict
        }, status=HTTPStatus.OK)


def update_purchase(request, pk=None):
    contract_obj = None
    purchase_detail_dict = []
    purchase_obj = Purchase.objects.get(id=int(pk))
    client_reference_address_set = ''
    client_reference_entity_address_set = ''

    supplier_address_set = SupplierAddress.objects.filter(supplier=purchase_obj.supplier)
    if purchase_obj.client_reference:
        client_reference_address_set = ClientAddress.objects.filter(client__id=purchase_obj.client_reference.id)
    if purchase_obj.client_reference_entity:
        client_reference_entity_address_set = ClientAddress.objects.filter(
            client__id=purchase_obj.client_reference_entity.id)

    contract_detail_purchase_set = ContractDetailPurchase.objects.filter(purchase=purchase_obj)

    contract_detail_ids_str = ''
    if contract_detail_purchase_set.exists():
        contract_detail_purchase_set_obj = contract_detail_purchase_set.last()
        contract_obj = contract_detail_purchase_set_obj.contract_detail.contract
        contract_detail_ids = [str(obj.contract_detail.id) for obj in contract_detail_purchase_set]
        contract_detail_ids_str = ','.join(contract_detail_ids)

    # Verificar si el cliente de referencia es de tipo 'PR' para mostrar columna de cliente en detalles
    show_client_detail_column = False
    if purchase_obj.client_reference and purchase_obj.client_reference.type_client == 'PR':
        show_client_detail_column = True

    for pd in purchase_obj.purchasedetail_set.all():
        product_detail = ProductDetail.objects.get(product=pd.product, unit__id=pd.unit.id)
        quantity_x_und = (pd.quantity * product_detail.quantity_minimum).quantize(decimal.Decimal('0.00'),
                                                                                  rounding=decimal.ROUND_UP)
        total_detail = (pd.price_unit * pd.quantity).quantize(decimal.Decimal('0.0000'),
                                                              rounding=decimal.ROUND_HALF_EVEN)
        item = {
            'id': pd.id,
            'product_id': pd.product.id,
            'product_name': pd.product.name,
            'product_brand': pd.product.product_brand.name,
            'quantity': round(pd.quantity, 2),
            'unit_id': pd.unit.id,
            'unit_name': pd.unit.name,
            'quantity_minimum': round(product_detail.quantity_minimum, 0),
            'quantity_x_und': quantity_x_und,
            'units': [],
            'price_unit': pd.price_unit.quantize(decimal.Decimal('0.000000'), rounding=decimal.ROUND_HALF_EVEN),
            'total_detail': total_detail,
            'client_entity_id': pd.client_entity.id if pd.client_entity else None,
            'client_entity_name': pd.client_entity.names if pd.client_entity else ''
        }
        for u in ProductDetail.objects.filter(product_id=pd.product.id):
            item_units = {
                'id': u.unit.id,
                'name': u.unit.name,
                'quantity_minimum': round(u.quantity_minimum, 0),
            }
            item.get('units').append(item_units)
        purchase_detail_dict.append(item)
    # print(purchase_detail_dict)
    return render(request, 'buys/buy_list_edit.html', {
        'purchase': purchase_obj,
        'contract_obj': contract_obj,
        'contract_detail_purchase_set': contract_detail_purchase_set,
        'contract_detail_ids_str': contract_detail_ids_str,
        'supplier_set': Supplier.objects.all(),
        'choices_payments_purchase': Purchase._meta.get_field('payment_method').choices,
        'client_set': Client.objects.all(),
        'subsidiary_set': Subsidiary.objects.all().order_by('id'),
        'supplier_address_set': supplier_address_set,
        'client_reference_address_set': client_reference_address_set,
        'client_reference_entity_address_set': client_reference_entity_address_set,
        'show_client_detail_column': show_client_detail_column,  # Nueva variable para controlar la columna
        # 'contract_dict': contract_dict,
        'purchase_detail_dict': purchase_detail_dict,
    })


def get_purchases_by_client(request):
    if request.method == 'GET':
        client_id = request.GET.get('client_id')
        purchase_set = Purchase.objects.filter(client_reference__id=client_id).order_by('id')
        return JsonResponse({
            'purchase_set': serializers.serialize('json', purchase_set),
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def save_update_purchase(request):
    if request.method == 'GET':
        my_date = datetime.now()
        date_now = my_date.strftime("%Y-%m-%d")
        user_id = request.user.id
        user_obj = User.objects.get(pk=int(user_id))
        subsidiary_obj = get_subsidiary_by_user(user_obj)
        purchase_obj = None
        purchase_request = request.GET.get('purchase', '')
        data_purchase = json.loads(purchase_request)
        supplier_id = str(data_purchase["SupplierId"])
        date = str(data_purchase["Date"])
        reference = str(data_purchase["Reference"])
        date_delivery = str(data_purchase["Date"])
        if str(data_purchase["Delivery_date"]):
            date_delivery = str(data_purchase["Delivery_date"])
        type_pay = str(data_purchase["Type_Pay"])
        pay_condition = str(data_purchase["Pay_condition"])
        base_total = decimal.Decimal(data_purchase["Base_Total"])
        igv_total = decimal.Decimal(data_purchase["Igv_Total"])
        total = decimal.Decimal(data_purchase["Import_Total"])
        check_igv = str(data_purchase["Check_Igv"])
        check_dollar = str(data_purchase["Check_Dollar"])
        client_reference = int(data_purchase["client_reference_id"])
        # client_entity = data_purchase["client_final"]

        check_subsidiary = str(data_purchase["check-subsidiary"])
        check_provider = str(data_purchase["check-provider"])
        # check_client_entity = str(data_purchase["check-client-final"])
        check_client_reference = str(data_purchase["check-client"])

        address_subsidiary = data_purchase["address_subsidiary"]
        address_provider = data_purchase["address_provider"]
        client_address_reference = data_purchase["client_address_reference"]
        # client_address_entity = data_purchase["client_final_address"]

        observations = str(data_purchase["observations"])
        contract_detail_obj = None
        contract_detail_id = ''
        date = date_now
        if contract_detail_id:
            date = str(data_purchase["Date"])
            contract_detail_obj = ContractDetail.objects.get(id=int(contract_detail_id))
            contract_detail_id = contract_detail_obj.id
        supplier_obj = Supplier.objects.get(id=int(supplier_id))

        currency_type = 'S'
        if check_dollar == '1':
            currency_type = 'D'
        client_reference_obj = None
        delivery_choice = ''
        city = ''

        if client_reference:
            client_reference_obj = Client.objects.get(id=int(client_reference))
        client_entity_obj = None
        # if client_entity:
        #     client_entity_obj = Client.objects.get(id=int(client_entity))
        delivery_address = ''
        subsidiary_address_obj = None
        address_provider_obj = None
        client_address_obj = None

        if check_subsidiary == '1':
            subsidiary_address_obj = Subsidiary.objects.get(id=int(address_subsidiary))
            delivery_address = subsidiary_address_obj.address
            delivery_choice = 'S'
            city = subsidiary_address_obj.district.description
        elif check_provider == '1':
            address_provider_set = SupplierAddress.objects.filter(id=int(address_provider))
            delivery_choice = 'P'
            if address_provider_set.exists():
                address_provider_obj = address_provider_set.last()
                delivery_address = address_provider_obj.address
                city = address_provider_obj.district.description

        elif check_client_reference == '1' and client_address_reference:
            client_address_referencer_set = ClientAddress.objects.filter(id=int(client_address_reference))
            delivery_choice = 'CR'
            if client_address_referencer_set.exists():
                client_address_obj = client_address_referencer_set.last()
                delivery_address = client_address_obj.address
                city = client_address_obj.district.description

        # elif check_client_entity == '1':
        #     client_address_entity_set = ClientAddress.objects.filter(id=int(client_address_entity))
        #     delivery_choice = 'CP'
        #     if client_address_entity_set.exists():
        #         client_address_obj = client_address_entity_set.last()
        #         delivery_address = client_address_obj.address
        #         city = client_address_obj.district.description

        correlative = int(data_purchase["correlative"])
        _bill_number = f'OC-{datetime.now().year}-{str(correlative).zfill(4)}'
        try:
            purchase_id = request.GET.get('purchase_id', '')
            purchase_obj = Purchase.objects.get(id=purchase_id)
        except Purchase.DoesNotExist:
            purchase_id = 0

        if purchase_id == 0:
            data = {'error': 'NO EXISTE COMPRA'}
            response = JsonResponse(data)
            response.status_code = HTTPStatus.INTERNAL_SERVER_ERROR
            return response
        else:
            purchase_obj.supplier = supplier_obj
            purchase_obj.purchase_date = date
            purchase_obj.user = user_obj
            purchase_obj.subsidiary = subsidiary_obj
            purchase_obj.bill_number = _bill_number
            purchase_obj.payment_method = type_pay
            purchase_obj.payment_condition = pay_condition
            purchase_obj.currency_type = currency_type
            purchase_obj.client_reference = client_reference_obj
            # purchase_obj.client_reference_entity = client_entity_obj
            purchase_obj.delivery_address = delivery_address.upper()
            purchase_obj.delivery_choice = delivery_choice
            purchase_obj.observation = observations.upper()
            purchase_obj.city = city.upper()
            purchase_obj.contract_detail = contract_detail_obj
            purchase_obj.delivery_date = date_delivery
            purchase_obj.correlative = correlative
            purchase_obj.reference = reference
            purchase_obj.delivery_subsidiary = subsidiary_address_obj
            purchase_obj.delivery_supplier = address_provider_obj
            purchase_obj.delivery_client = client_address_obj
            purchase_obj.save()

            for detail in data_purchase['Details']:
                product_id = int(detail['Product'])
                product_obj = Product.objects.get(id=product_id)
                unit_id = int(detail['Unit'])
                unit_obj = Unit.objects.get(id=unit_id)
                quantity = str(detail['Quantity'])
                quantity_units = decimal.Decimal(detail['QuantityUnits'])
                price = decimal.Decimal(detail['Price'])

                if detail['ProductDetail'] != 'NaN':
                    product_detail_id = int(detail['ProductDetail'])
                    purchase_detail_obj = PurchaseDetail.objects.get(id=product_detail_id)

                    purchase_detail_obj.purchase = purchase_obj
                    purchase_detail_obj.product = product_obj
                    purchase_detail_obj.quantity = quantity_units
                    purchase_detail_obj.unit = unit_obj
                    purchase_detail_obj.price_unit = price
                    
                    # Agregar cliente del detalle si existe
                    if 'ClientDetail' in detail and detail['ClientDetail']:
                        client_detail_id = int(detail['ClientDetail'])
                        client_detail_obj = Client.objects.get(id=client_detail_id)
                        purchase_detail_obj.client_entity = client_detail_obj
                    else:
                        purchase_detail_obj.client_entity = None
                    
                    purchase_detail_obj.save()

                else:
                    new_purchase_detail = {
                        'purchase': purchase_obj,
                        'product': product_obj,
                        'quantity': quantity_units,
                        'unit': unit_obj,
                        'price_unit': price,
                    }
                    
                    # Agregar cliente del detalle si existe
                    if 'ClientDetail' in detail and detail['ClientDetail']:
                        client_detail_id = int(detail['ClientDetail'])
                        client_detail_obj = Client.objects.get(id=client_detail_id)
                        new_purchase_detail['client_entity'] = client_detail_obj
                    
                    new_purchase_detail_obj = PurchaseDetail.objects.create(**new_purchase_detail)
                    new_purchase_detail_obj.save()

        return JsonResponse({
            'pk': purchase_obj.id,
            'message': 'COMPRA ACTUALIZADA CORRECTAMENTE.',
            'contract': contract_detail_id
        }, status=HTTPStatus.OK)


def get_client(request):
    if request.method == 'GET':
        search = request.GET.get('search', '').strip()
        client = []
        
        if search and len(search) >= 2:  # Mínimo 2 caracteres para buscar
            # Búsqueda más eficiente con select_related y prefetch_related
            client_set = Client.objects.filter(
                Q(names__icontains=search) | 
                Q(clienttype__document_number__icontains=search)
            ).select_related().prefetch_related(
                'clientaddress_set__district',
                'clienttype_set'
            )[:20]  # Limitar a 20 resultados para mejor rendimiento
            
            for c in client_set:
                # Obtener el último tipo de documento
                last_document = c.clienttype_set.last()
                document_number = last_document.document_number if last_document else '-'
                
                # Obtener todas las direcciones del cliente
                client_addresses = []
                principal_address = None  # Dirección principal (tipo 'P')
                for address in c.clientaddress_set.all():
                    address_data = {
                        'id': address.id,
                        'address': address.address,
                        'type_address': address.type_address
                    }
                    client_addresses.append(address_data)
                    # Guardar la dirección principal
                    if address.type_address == 'P':
                        principal_address = address.address
                
                # Si no hay dirección principal, usar la primera disponible
                if not principal_address and client_addresses:
                    principal_address = client_addresses[0]['address']
                
                # Crear texto de búsqueda mejorado
                search_text = f"{c.names} - {document_number}"
                
                document_type = last_document.document_type.id if last_document and last_document.document_type else ''
                client.append({
                    'id': c.id,
                    'text': search_text,  # Para Select2
                    'names': c.names,
                    'type_client_display': c.get_type_client_display(),
                    'type_client': c.type_client,
                    'number_document': document_number,
                    'document_type': document_type,
                    'address': client_addresses,
                    'last_address': principal_address or '',  # Dirección principal
                    'cod_siaf': c.cod_siaf
                })

        return JsonResponse({
            'status': True,
            'results': client  # Cambiar a 'results' para Select2
        })


def modal_new_guide(request):
    if request.method == 'GET':
        contract_id = request.GET.get('contract_id')
        if contract_id:
            user_id = request.user.id
            user_obj = User.objects.get(id=int(user_id))
            subsidiary_obj = get_subsidiary_by_user(user_obj)
            contract_obj = Contract.objects.get(id=int(contract_id))
            my_date = datetime.now()
            formatdate = my_date.strftime("%Y-%m-%d")
            truck_set = Truck.objects.all()
            # pilot_set = Driver.objects.all()
            motive_set = GuideMotive.objects.filter(type='S')
            district_set = District.objects.all()
            subsidiary_set = Subsidiary.objects.all()
            t = loader.get_template('buys/model_new_guide.html')
            c = ({
                'truck_set': truck_set,
                # 'pilot_set': pilot_set,
                'date': formatdate,
                'motive_set': motive_set,
                'district_set': district_set,
                'subsidiary_obj': subsidiary_obj,
                'subsidiary_set': subsidiary_set,
                'contract_obj': contract_obj
            })
            return JsonResponse({
                'success': True,
                'form': t.render(c, request),
            })
        else:
            return JsonResponse({
                'success': False,
                'message': 'No se puedo obtener el Contrato, Actualice'
            }, status=HTTPStatus.OK)


def delete_item_buys(request):
    if request.method == 'GET':
        detail_id = request.GET.get('detail_id')
        if detail_id:
            detail_obj = PurchaseDetail.objects.get(id=int(detail_id))
            detail_obj.delete()
            return JsonResponse({
                'success': True,
                'message': 'Detalle eliminado correctamente'
            }, status=HTTPStatus.OK)
        else:
            return JsonResponse({
                'success': False,
                'message': 'No se puedo obtener el Detalle, Actualice la pag'
            }, status=HTTPStatus.OK)


def modal_admin_supplier(request):
    """Modal para listar, crear y seleccionar proveedores administrativos."""
    if request.method == 'GET':
        admin_suppliers = AdminSupplier.objects.filter(is_enabled=True).order_by('name')
        t = loader.get_template('buys/modal_admin_supplier.html')
        c = {'admin_suppliers': admin_suppliers}
        return JsonResponse({'form': t.render(c, request)})


def save_admin_supplier(request):
    """Guardar nuevo proveedor administrativo."""
    if request.method == 'POST':
        try:
            name = (request.POST.get('name') or '').strip()
            if not name:
                return JsonResponse({'success': False, 'message': 'El nombre es requerido'}, status=HTTPStatus.BAD_REQUEST)
            ruc = (request.POST.get('ruc') or '').strip() or None
            address = (request.POST.get('address') or '').strip() or None
            phone = (request.POST.get('phone') or '').strip() or None
            email = (request.POST.get('email') or '').strip() or None
            supplier = AdminSupplier.objects.create(
                name=name.upper(),
                ruc=ruc,
                address=address,
                phone=phone,
                email=email or None,
            )
            return JsonResponse({
                'success': True,
                'message': 'Proveedor registrado',
                'supplier_id': supplier.id,
                'supplier_name': supplier.name,
            }, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({'success': False, 'message': str(e)}, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({'success': False, 'message': 'Método no permitido'}, status=HTTPStatus.METHOD_NOT_ALLOWED)


def get_purchase_form(request):
    """Formulario de compras administrativas (oficina, limpieza, etc.). Sin productos ni kardex."""
    if request.method == 'GET':
        admin_suppliers = AdminSupplier.objects.filter(is_enabled=True).order_by('name')
        units = Unit.objects.filter(is_enabled=True).order_by('name')
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")

        return render(request, 'buys/purchase_form.html', {
            'formatdate': formatdate,
            'admin_suppliers': admin_suppliers,
            'units': units,
            'payment_options': AdministrativePurchase.PAYMENT_CHOICES,
            'currency_options': AdministrativePurchase.CURRENCY_CHOICES,
        })


def create_administrative_purchase(request):
    """Guardar compra administrativa (materiales de oficina, limpieza, etc.)."""
    if request.method == 'POST':
        try:
            supplier_id = request.POST.get('supplier-id', '')
            purchase_date = request.POST.get('purchase-date', '')
            document_number = request.POST.get('document-number', '').strip()
            currency = request.POST.get('currency', 'S')
            payment_method = request.POST.get('payment-method', 'CO')
            observation = request.POST.get('observation', '').strip()
            detail_json = request.POST.get('detail', '[]')

            if not purchase_date:
                return JsonResponse({'success': False, 'message': 'Fecha de compra es requerida'}, status=HTTPStatus.BAD_REQUEST)
            if not supplier_id or supplier_id == '0':
                return JsonResponse({'success': False, 'message': 'Seleccione un proveedor'}, status=HTTPStatus.BAD_REQUEST)

            supplier_obj = AdminSupplier.objects.get(id=int(supplier_id))

            user_obj = User.objects.get(id=request.user.id) if request.user.id else None
            subsidiary_obj = get_subsidiary_by_user(user_obj) if user_obj else None

            purchase = AdministrativePurchase(
                purchase_date=purchase_date,
                document_number=document_number or None,
                supplier=supplier_obj,
                supplier_name_free=None,
                currency=currency,
                payment_method=payment_method,
                observation=observation or None,
                user=user_obj,
                subsidiary=subsidiary_obj,
            )
            purchase.save()

            details = json.loads(detail_json)
            if not details:
                return JsonResponse({'success': False, 'message': 'Agregue al menos un detalle'}, status=HTTPStatus.BAD_REQUEST)

            for d in details:
                desc = (d.get('description') or '').strip()
                if not desc:
                    continue
                qty = decimal.Decimal(str(d.get('quantity', 0)))
                price = decimal.Decimal(str(d.get('price', 0)))
                unit_id = d.get('unit')
                unit_name_free = (d.get('unit_free') or '').strip()

                unit_obj = None
                if unit_id and str(unit_id) != '0':
                    unit_obj = Unit.objects.get(id=int(unit_id))

                AdministrativePurchaseDetail.objects.create(
                    purchase=purchase,
                    description=desc,
                    quantity=qty,
                    unit=unit_obj,
                    unit_name_free=unit_name_free or None,
                    price_unit=price,
                )

            return JsonResponse({
                'success': True,
                'message': 'Compra administrativa registrada correctamente',
                'purchase_id': purchase.id,
            }, status=HTTPStatus.OK)
        except Exception as e:
            return JsonResponse({'success': False, 'message': str(e)}, status=HTTPStatus.BAD_REQUEST)
    return JsonResponse({'success': False, 'message': 'Método no permitido'}, status=HTTPStatus.METHOD_NOT_ALLOWED)


def report_administrative_purchases(request):
    """Reporte de compras administrativas por rango de fechas."""
    if request.method == 'GET':
        start_date = request.GET.get('start_date', '')
        end_date = request.GET.get('end_date', '')
        my_date = datetime.now()
        formatdate = my_date.strftime("%Y-%m-%d")

        if not start_date:
            start_date = (my_date.replace(day=1)).strftime("%Y-%m-%d")
        if not end_date:
            end_date = formatdate

        purchases = AdministrativePurchase.objects.filter(
            purchase_date__gte=start_date,
            purchase_date__lte=end_date,
        ).prefetch_related('administrativepurchasedetail_set').order_by('-purchase_date', '-id')

        total_general = sum(p.total() for p in purchases)

        return render(request, 'buys/report_administrative_purchases.html', {
            'purchases': purchases,
            'start_date': start_date,
            'end_date': end_date,
            'total_general': total_general,
            'formatdate': formatdate,
        })


def get_product(request):
    if request.method == 'GET':
        search = request.GET.get('search')
        product_list = []
        if search:
            product_set = Product.objects.filter(name__icontains=search, is_enabled=True).select_related(
                'product_family', 'product_brand').order_by('id')
            for c in product_set:
                item_product_list = {
                    'id': c.id,
                    'name': c.name,
                    'brand': c.product_brand.name,
                    'unit_dict': [],
                }
                if c.productdetail_set.exists():
                    for pd in c.productdetail_set.all():
                        item_unit = {
                            'unit_id': pd.unit.id,
                            'unit_name': pd.unit.name,
                            'price_sale': pd.price_sale,
                            'price_purchase': pd.price_purchase,
                            'quantity_minimum': pd.quantity_minimum
                        }
                        item_product_list.get('unit_dict').append(item_unit)
                product_list.append(item_product_list)

        return JsonResponse({
            'status': True,
            'product': product_list
        })


@csrf_exempt
def create_purchase(request):
    if request.method == 'POST':
        _document = request.POST.get('document-type', '')
        _document_number = request.POST.get('document-number', '')
        _supplier = request.POST.get('supplier', '')
        _store_id = request.POST.get('store-id', '')
        _way_to_pay = request.POST.get('way-to-pay', '')
        _money_type = request.POST.get('money-type', '')
        _purchase_date = request.POST.get('purchase-date', '')
        _issue_date = request.POST.get('issue-date', '')
        _observation = request.POST.get('observation', '')
        _base_total = request.POST.get('base-total', '')
        _igv_total = request.POST.get('igv-total', '')
        _total = request.POST.get('total', '')

        user_id = request.user.id
        user_obj = User.objects.get(id=int(user_id))
        subsidiary_obj = get_subsidiary_by_user(user_obj)

        detail = json.loads(request.POST.get('detail', ''))

        supplier_obj = Supplier.objects.get(id=int(_supplier))
        store_obj = None
        if _store_id and _store_id != '0':
            store_obj = SubsidiaryStore.objects.get(id=int(_store_id))

        order_buy_obj = OrderBuy(
            order_number=_document_number.upper(),
            supplier=supplier_obj,
            payment_method=_way_to_pay,
            currency_type=_money_type,
            order_date=_purchase_date,
            issue_date=_issue_date,
            observation=_observation,
            store_destiny=store_obj,
            subsidiary=subsidiary_obj,
            user=user_obj
        )
        order_buy_obj.save()

        for d in detail:
            product_id = int(d['product'])
            product_obj = Product.objects.get(id=product_id)
            unit_id = int(d['unit'])
            unit_obj = Unit.objects.get(id=unit_id)
            quantity = str(d['quantity'])
            price = decimal.Decimal(d['price'])

            order_detail_buy_obj = OrderBuyDetail(
                quantity=quantity,
                product=product_obj,
                unit=unit_obj,
                price_unit=price,
                order_buy=order_buy_obj
            )
            order_detail_buy_obj.save()

        return JsonResponse({
            'success': True,
            'message': 'Compra registrada con exito'
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error contactar con sistemas'}, status=HTTPStatus.BAD_REQUEST)


def build_contract_delivery_report(month=None):
        my_date = datetime.now()
        detail_queryset = ContractDetail.objects.select_related('order').prefetch_related(
            Prefetch('contractdetailitem_set', queryset=ContractDetailItem.objects.select_related('product', 'unit')),
            Prefetch('contractdetailpurchase_set', queryset=ContractDetailPurchase.objects.select_related('purchase')),
        ).order_by('date', 'id')
        contract_set = Contract.objects.all()
        if month:
            year, mon = [int(part) for part in month.split('-')]
            detail_queryset = detail_queryset.filter(date__year=year, date__month=mon)
            contract_set = contract_set.filter(
                contractdetail__date__year=year,
                contractdetail__date__month=mon,
            ).distinct()
        contract_set = contract_set.prefetch_related(
            Prefetch('contractdetail_set', queryset=detail_queryset)
        ).order_by('id')
        contract_dict = []
        for c in contract_set:
            # Obtener cod_siaf del cliente
            cod_siaf = c.client.cod_siaf if c.client and c.client.cod_siaf else '-'
            
            item_contract = {
                'id': c.id,
                'contract_number': c.contract_number,
                'client': c.client.names if c.client else 'Cliente no definido',
                'cod_siaf': cod_siaf,
                'register_date': c.register_date,
                'status': c.get_status_display(),
                'contract_detail': []
            }
            for d in c.contractdetail_set.all().order_by('id'):
                purchase = None
                bill_number = '-'
                guide = None
                guide_number = '-'
                guide_created = None
                order = None
                order_serial = None
                order_correlative = None
                order_number = '-'
                days_difference = None
                days_difference_two = '-'
                order_created = None
                phase_c = None
                phase_d = None
                phase_g = None
                total_payed = None
                total_order = None

                bill_amount = '-'
                if d.contractdetailpurchase_set.last():
                    purchase_obj = d.contractdetailpurchase_set.last().purchase
                    if purchase_obj:
                        purchase = purchase_obj.id
                        bill_number = purchase_obj.bill_number
                        # Obtener el monto total de la compra
                        bill_amount = f"S/ {purchase_obj.total():,.2f}"
                guide_obj = d.guide_set.all().last()
                if guide_obj:
                    guide = guide_obj.id
                    guide_serial = guide_obj.serial
                    guide_correlative = guide_obj.correlative
                    guide_number = '-'.join(str(x) for x in (guide_serial, guide_correlative) if x) or None
                    guide_issue = guide_obj.date_issue
                    guide_created = guide_issue
                    if isinstance(guide_issue, datetime):
                        guide_issue_datetime = guide_issue.replace(tzinfo=None) if guide_issue.tzinfo else guide_issue
                    elif guide_issue:
                        guide_issue_datetime = datetime.combine(guide_issue, datetime.min.time())
                    else:
                        guide_issue_datetime = None
                    if guide_issue_datetime is not None:
                        days_difference_two = (guide_issue_datetime - my_date).days
                else:
                    c_datetime = datetime.combine(d.date, datetime.min.time()) if d.date else my_date
                    days_difference = (c_datetime - my_date).days
                    # register_datetime = local_tz.localize(datetime.combine(d.date, datetime.min.time()))
                    # days_difference = (register_datetime - guide_obj.created_at).days
                total_warranty = None
                pay_day_warranty = None
                if d.order:
                    order = d.order.id
                    order_serial = d.order.serial
                    order_correlative = d.order.correlative
                    order_number = d.order.serial + '-' + order_correlative
                    order_created = d.order.create_at
                    phase_c = d.order.phase_c
                    phase_d = d.order.phase_d
                    phase_g = d.order.phase_g
                    total_payed = '{:,}'.format(round(decimal.Decimal(d.order.total_payed), 2))
                    total_order = '{:,}'.format(round(decimal.Decimal(d.order.total), 2))
                    total_warranty = d.order.total_warranty
                    pay_day_warranty = d.order.pay_day_warranty
                    # print(total_payed)
                item_detail = {
                    'id': d.id,
                    'nro_quota': d.nro_quota,
                    'date': d.date,
                    'purchase': purchase,
                    'bill_number': bill_number,
                    'bill_amount': bill_amount,
                    'guide': guide,
                    'guide_number': guide_number,
                    'guide_created': guide_created,
                    'order': order,
                    'order_serial': order_serial,
                    'order_correlative': order_correlative,
                    'order_number': order_number,
                    'order_created': order_created,
                    'phase_c': phase_c,
                    'phase_d': phase_d,
                    'phase_g': phase_g,
                    'total_payed': total_payed,
                    'total_order': total_order,
                    'total_warranty': total_warranty,
                    'pay_day_warranty': pay_day_warranty,
                    'days_difference': days_difference,
                    'days_difference_two': days_difference_two,
                    'contract_detail_item': []
                }
                for e in d.contractdetailitem_set.all():
                    item = {
                        'id': e.id,
                        'product_id': e.product.id if e.product else None,
                        'quantity': e.quantity,
                        'unit_name': e.unit.name if e.unit else 'UND',
                        'product_name': e.product.name if e.product else 'Producto no definido'
                    }
                    item_detail.get('contract_detail_item').append(item)
                item_contract.get('contract_detail').append(item_detail)
            contract_dict.append(item_contract)

        contract_dict = [item for item in contract_dict if item['contract_detail']]
        for item in contract_dict:
            item['contract_detail'].sort(key=lambda detail: (detail['date'] or datetime.max.date(), detail['id']))
        contract_dict.sort(key=lambda item: (
            min((detail['date'] for detail in item['contract_detail'] if detail.get('date')), default=datetime.max.date()),
            item.get('client') or '',
        ))
        return contract_dict, my_date


PACK_UNIT_LABELS = {
    'CJ': 'CAJAS',
    'CAJA': 'CAJAS',
    'CAJAS': 'CAJAS',
    'BDJ': 'BANDEJAS',
    'BANDEJA': 'BANDEJAS',
    'PQT': 'PAQUETES',
    'SC': 'SACOS',
    'BL': 'BOTELLAS',
    'KL': 'KILOS',
    'LTR': 'LITROS',
    'EMQ': 'ENVASES',
    'UND': 'UNIDADES',
}


def _as_decimal(value):
    if value in (None, ''):
        return decimal.Decimal('0')
    return decimal.Decimal(str(value))


def _plain_number(value):
    number = _as_decimal(value)
    if number == number.to_integral():
        return int(number)
    return format(number.normalize(), 'f')


def _pack_unit_label(unit_name):
    code = (unit_name or '').strip().upper()
    return PACK_UNIT_LABELS.get(code, code or 'CAJAS')


def _product_presentations(product_ids):
    grouped = {}
    if not product_ids:
        return grouped
    details = ProductDetail.objects.filter(
        product_id__in=product_ids,
    ).select_related('unit')
    for detail in details:
        grouped.setdefault(detail.product_id, []).append(detail)
    return grouped


def _base_factor(presentations):
    factors = [
        _as_decimal(detail.quantity_minimum)
        for detail in presentations
        if _as_decimal(detail.quantity_minimum) > 0
    ]
    return min(factors) if factors else decimal.Decimal('1')


def _units_per_presentation(detail, base_factor):
    factor = _as_decimal(detail.quantity_minimum)
    if factor <= 0:
        return decimal.Decimal('0')
    if base_factor <= 0:
        return factor
    return factor / base_factor


def _is_box_unit(unit_name):
    code = (unit_name or '').strip().upper()
    return 'CAJ' in code or code in ('CJ', 'CJA')


def _pick_pack(presentations):
    base_factor = _base_factor(presentations)
    options = []
    for detail in presentations:
        units = _units_per_presentation(detail, base_factor)
        if units > 1:
            options.append((detail, units))
    if not options:
        return None, None
    boxes = [option for option in options if _is_box_unit(option[0].unit.name)]
    detail, units = max(boxes or options, key=lambda option: option[1])
    return detail, units


def _largest_pack(presentations):
    enabled = [detail for detail in presentations if detail.is_enabled]
    detail, units = _pick_pack(enabled)
    if detail:
        return detail, units
    return _pick_pack(presentations)


def contract_delivery_rows(contract_dict):
    product_ids = set()
    for contract in contract_dict:
        for detail in contract.get('contract_detail') or []:
            for item in detail.get('contract_detail_item') or []:
                if item.get('product_id'):
                    product_ids.add(item.get('product_id'))
    presentations = _product_presentations(product_ids)

    lines = []
    for contract in contract_dict:
        client_name = contract.get('client') or 'Cliente no definido'
        contract_id = contract.get('id')
        for detail in contract.get('contract_detail') or []:
            due_date = detail.get('date')
            due_text = due_date.strftime('%d-%m-%Y') if due_date else '-'
            for item in detail.get('contract_detail_item') or []:
                product_id = item.get('product_id')
                if not product_id:
                    continue
                product_presentations = presentations.get(product_id, [])
                pack, pack_units = _largest_pack(product_presentations)
                base_factor = _base_factor(product_presentations)
                line_units = decimal.Decimal('1')
                unit_name = (item.get('unit_name') or 'UND').strip().upper()
                for presentation in product_presentations:
                    if (presentation.unit.name or '').strip().upper() == unit_name:
                        line_units = _units_per_presentation(presentation, base_factor)
                        break
                total = _as_decimal(item.get('quantity')) * line_units
                if pack_units and pack_units > 1:
                    packs = int(total // pack_units)
                    loose = total - (decimal.Decimal(packs) * pack_units)
                    equivalence = 'x%s' % _plain_number(pack_units)
                    pack_qty = _plain_number(packs) if packs else '-'
                    loose_qty = _plain_number(loose) if loose else '-'
                else:
                    equivalence = '-'
                    pack_qty = '-'
                    loose_qty = _plain_number(total) if total else '-'
                lines.append({
                    'date': due_date,
                    'due_text': due_text,
                    'contract_id': contract_id,
                    'client': client_name,
                    'product': item.get('product_name') or 'Producto no definido',
                    'pack_name': pack.unit.name if pack else '',
                    'equivalence': equivalence,
                    'pack_qty': pack_qty,
                    'loose_qty': loose_qty,
                })

    lines.sort(key=lambda line: (
        line['date'] or datetime.max.date(),
        line['client'],
        line['contract_id'] or 0,
        line['product'],
    ))
    pack_labels = []
    rows = []
    for number, line in enumerate(lines, start=1):
        label = _pack_unit_label(line['pack_name']) if line['pack_name'] else ''
        if label and label not in pack_labels:
            pack_labels.append(label)
        rows.append([
            number,
            line['due_text'],
            line['client'],
            line['product'],
            line['equivalence'],
            line['pack_qty'],
            line['loose_qty'],
        ])

    pack_header = '/'.join(pack_labels) if pack_labels else 'CAJAS'
    headers = ['N°', 'VENCIMIENTO', 'CLIENTE', 'DESCRIPCION', '', pack_header, 'UNIDADES SUELTAS']
    return headers, rows


DELIVERY_MONTHS = (
    'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio',
    'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre',
)


def delivery_month_param(request):
    month = (request.GET.get('month') or '').strip()
    if len(month) == 7 and month[4] == '-':
        try:
            year = int(month[:4])
            mon = int(month[5:])
        except ValueError:
            return ''
        if 1 <= mon <= 12:
            return '%04d-%02d' % (year, mon)
    return ''


def delivery_month_choices():
    choices = []
    dates = ContractDetail.objects.exclude(date__isnull=True).dates('date', 'month', order='ASC')
    for day in dates:
        choices.append((
            '%04d-%02d' % (day.year, day.month),
            '%s %s' % (DELIVERY_MONTHS[day.month - 1], day.year),
        ))
    return choices


def delivery_month_label(month):
    if not month:
        return ''
    year, mon = month.split('-')
    return '%s %s' % (DELIVERY_MONTHS[int(mon) - 1], year)


def report_contracts(request):
    if request.method == 'GET':
        month = delivery_month_param(request)
        contract_dict, my_date = build_contract_delivery_report(month)
        context = {
            'formatdate': my_date.strftime('%d-%m-%Y'),
            'contract_dict': contract_dict,
            'month_choices': delivery_month_choices(),
            'selected_month': month,
            'month_label': delivery_month_label(month),
        }
        if request.GET.get('partial') == '1':
            return render(request, 'buys/report_contracts_detail_grid.html', context)
        return render(request, 'buys/report_contracts_detail.html', context)
    return JsonResponse({'message': 'Error de petición.'}, status=HTTPStatus.BAD_REQUEST)


def export_contracts_detail_pdf(request):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    contract_dict, my_date = build_contract_delivery_report(delivery_month_param(request))
    headers, rows = contract_delivery_rows(contract_dict)
    styles = getSampleStyleSheet()
    cell_style = ParagraphStyle(
        'ContractDeliveryCell',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=6.5,
        leading=8,
        alignment=TA_CENTER,
        textColor=colors.black,
    )
    name_style = ParagraphStyle(
        'ContractDeliveryName',
        parent=cell_style,
        fontSize=5.5,
        leading=6.5,
        alignment=TA_LEFT,
    )
    header_style = ParagraphStyle(
        'ContractDeliveryHeader',
        parent=cell_style,
        fontName='Helvetica-Bold',
        fontSize=6.5,
        leading=8,
        alignment=TA_CENTER,
        textColor=colors.white,
    )
    title_style = ParagraphStyle(
        'ContractDeliveryTitle',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=11,
        alignment=TA_CENTER,
        textColor=colors.HexColor('#0d47a1'),
    )

    def cell(value, style=cell_style):
        text = '-' if value is None or value == '' else str(value)
        text = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('\n', '<br/>')
        return Paragraph(text, style)

    data = [[cell(header, header_style) for header in headers]]
    for row in rows:
        data.append([
            cell(row[0]),
            cell(row[1]),
            cell(row[2], name_style),
            cell(row[3], name_style),
            cell(row[4]),
            cell(row[5]),
            cell(row[6]),
        ])

    col_widths = [22, 58, 116, 178, 46, 64, 66]
    table = Table(data, colWidths=col_widths, repeatRows=1)
    style_commands = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1976D2')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
        ('ALIGN', (0, 1), (1, -1), 'CENTER'),
        ('ALIGN', (4, 1), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LINEBELOW', (0, 0), (-1, -1), 0.4, colors.HexColor('#90CAF9')),
        ('LEFTPADDING', (0, 0), (-1, -1), 3),
        ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
    ]
    table.setStyle(TableStyle(style_commands))

    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18,
        rightMargin=18,
        topMargin=18,
        bottomMargin=18,
        title='Entregas pendientes',
    )
    month_label = delivery_month_label(delivery_month_param(request))
    story = [
        Paragraph('LISTADO DE ENTREGAS PENDIENTES', title_style),
        Spacer(1, 8),
    ]
    if month_label:
        story.extend([
            Paragraph('Vencimientos: %s' % month_label, cell_style),
            Spacer(1, 8),
        ])
    story.append(table)
    document.build(story)
    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = 'attachment; filename="entregas_pendientes_%s.pdf"' % my_date.strftime('%Y%m%d')
    buffer.close()
    return response


def export_contracts_detail_excel(request):
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    contract_dict, my_date = build_contract_delivery_report(delivery_month_param(request))
    headers, rows = contract_delivery_rows(contract_dict)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = 'Entregas'

    title_font = Font(name='Calibri', size=14, bold=True, color='0D47A1')
    header_font = Font(name='Calibri', size=9, bold=True, color='FFFFFF')
    data_font = Font(name='Calibri', size=9, color='000000')
    name_font = Font(name='Calibri', size=8, color='000000')
    header_fill = PatternFill(start_color='1976D2', end_color='1976D2', fill_type='solid')
    center = Alignment(horizontal='center', vertical='center', wrap_text=True)
    left = Alignment(horizontal='left', vertical='center', wrap_text=True)
    horizontal = Border(bottom=Side(style='thin', color='90CAF9'))
    last_col = len(headers)

    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_col)
    sheet['A1'] = 'LISTADO DE ENTREGAS PENDIENTES'
    sheet['A1'].font = title_font
    sheet['A1'].alignment = center

    month_label = delivery_month_label(delivery_month_param(request))
    if month_label:
        sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=last_col)
        sheet['A2'] = 'Vencimientos: %s' % month_label
        sheet['A2'].font = data_font
        sheet['A2'].alignment = center

    for index, header in enumerate(headers, start=1):
        cell = sheet.cell(row=4, column=index, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center
        cell.border = horizontal

    for row_index, row in enumerate(rows, start=5):
        for col_index, value in enumerate(row, start=1):
            cell = sheet.cell(row=row_index, column=col_index, value='-' if value in (None, '') else value)
            cell.font = name_font if col_index in (3, 4) else data_font
            cell.alignment = left if col_index in (3, 4) else center
            cell.border = horizontal

    widths = [6, 14, 30, 42, 12, 16, 16]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.row_dimensions[1].height = 22
    sheet.row_dimensions[4].height = 30
    sheet.auto_filter.ref = 'A4:%s4' % get_column_letter(last_col)
    sheet.freeze_panes = 'A5'
    sheet.page_setup.orientation = 'portrait'
    sheet.page_setup.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.sheet_properties.pageSetUpPr.fitToPage = True

    buffer = io.BytesIO()
    workbook.save(buffer)
    response = HttpResponse(
        buffer.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="entregas_pendientes_%s.xlsx"' % my_date.strftime('%Y%m%d')
    buffer.close()
    return response


def save_warranty_payment(request):
    if request.method == 'GET':
        order_id = request.GET.get('order', '')
        payment_date = request.GET.get('payment_date', '')
        
        if not order_id or not payment_date:
            return JsonResponse({
                'success': False,
                'message': 'Faltan datos requeridos'
            }, status=HTTPStatus.BAD_REQUEST)
        
        try:
            order_obj = Order.objects.get(id=int(order_id))
            order_obj.pay_day_warranty = payment_date
            order_obj.save()
            
            return JsonResponse({
                'success': True,
                'order_id': order_obj.id,
                'payment_date': payment_date,
            }, status=HTTPStatus.OK)
        except (Order.DoesNotExist, ValueError, TypeError) as e:
            return JsonResponse({
                'success': False,
                'message': 'Orden no encontrada'
            }, status=HTTPStatus.BAD_REQUEST)
    
    return JsonResponse({
        'success': False,
        'message': 'Error de petición'
    }, status=HTTPStatus.BAD_REQUEST)


def get_details_by_buy(request):
    if request.method == 'GET':
        parent_id = request.GET.get('parent_id', '')
        purchase_id = request.GET.get('purchase_id', '')
        purchase_parent_obj = Purchase.objects.get(pk=int(parent_id))
        purchase_set = Purchase.objects.filter(pk=int(purchase_id))
        purchase_obj = ''
        if purchase_set.exists():
            purchase_obj = purchase_set.last()
        details_parent_purchase = PurchaseDetail.objects.filter(purchase=purchase_parent_obj)
        t = loader.get_template('buys/details_buys_store.html')
        c = ({
            'details_parent': details_parent_purchase,
            'purchase_obj': purchase_obj,
        })
        return JsonResponse({
            'grid': t.render(c, request),
        }, status=HTTPStatus.OK)


def buys_credit_note(request):
    if request.method == 'GET':
        purchase_detail_id = request.GET.get('purchase_detail_id', '')
        purchase_id = request.GET.get('purchase_id', '')
        purchase_obj = Purchase.objects.get(id=int(purchase_id))
        purchase_detail_obj = PurchaseDetail.objects.get(id=int(purchase_detail_id))
        bill_serial = '-'
        bill_correlative = '-'
        bill_obj = None
        bill_purchase_set = BillPurchase.objects.filter(purchase=purchase_obj)
        if bill_purchase_set.exists():
            bill_purchase_obj = bill_purchase_set.last()
            bill_obj = bill_purchase_obj.bill
            bill_serial = bill_obj.serial
            bill_correlative = bill_obj.correlative

        # Obtener información del producto y unidades
        product_obj = purchase_detail_obj.product
        unit_obj = purchase_detail_obj.unit
        
        # Obtener cantidad en unidades (equivalencia)
        quantity_in_units = purchase_detail_obj.quantity
        try:
            product_detail = ProductDetail.objects.get(product=product_obj, unit=unit_obj)
            quantity_in_units = (purchase_detail_obj.quantity * product_detail.quantity_minimum).quantize(
                decimal.Decimal('0.00'), rounding=decimal.ROUND_UP
            )
        except ProductDetail.DoesNotExist:
            pass
        
        # Obtener unidad base (UND)
        unit_und = Unit.objects.filter(description='UND').first()
        if not unit_und:
            unit_und = Unit.objects.filter(name__icontains='UND').first()
        
        # Obtener código del producto
        product_code = product_obj.code if product_obj.code else ''
        if not product_code and product_obj.barcode:
            product_code = product_obj.barcode
        
        # Obtener lista de facturas relacionadas para documento de referencia
        bill_set = []
        # Obtener todas las facturas relacionadas con esta compra
        bill_purchases = BillPurchase.objects.filter(purchase=purchase_obj).select_related('bill', 'bill__supplier')
        for bp in bill_purchases:
            bill_set.append(bp.bill)
        
        # Formato de unidad para mostrar (código SUNAT - nombre)
        # El código SUNAT generalmente está en el name (ej: NIU, MTR, etc.)
        # unit_display = f"{unit_obj.name}-{unit_obj.description}" if unit_obj.description else unit_obj.name
        unit_display = f"{unit_obj.name}"
        print(unit_display)
        my_date = datetime.now()
        date_now = my_date.strftime("%Y-%m-%d")
        t = loader.get_template('buys/modal_credit_note.html')
        c = ({
            'purchase_detail_obj': purchase_detail_obj,
            'purchase_obj': purchase_obj,
            'bill_obj': bill_obj,
            'bill_serial': bill_serial,
            'bill_correlative': bill_correlative,
            'bill_set': bill_set,
            'product_code': product_code,
            'product_name': product_obj.name,
            'product_quantity': purchase_detail_obj.quantity,
            'quantity_in_units': quantity_in_units,
            'unit_name': unit_obj.name,
            'unit_display': unit_display,
            'unit_und_name': unit_und.name if unit_und else 'UND',
            'date': date_now,
        })
        return JsonResponse({
            'form': t.render(c, request),
        })


def save_credit_note(request):
    if request.method == 'POST':
        credit_serial = request.POST.get('credit-serial', '')
        credit_number = request.POST.get('credit-number', '')
        date_issue = request.POST.get('credit-date-issue', '')
        bill_serial = request.POST.get('bill-serial', '')
        bill_correlative = request.POST.get('bill-correlative', '')
        detail = json.loads(request.POST.get('detail', ''))
        purchase_obj = None
        purchase_detail_id = ''
        for d in detail:
            purchase_detail_id = int(d['purchaseDetail'])
            purchase_detail_obj = PurchaseDetail.objects.get(id=int(purchase_detail_id))
            purchase_obj = purchase_detail_obj.purchase
            # parent_purchase_id = purchase_obj.parent_purchase.id
        bill_obj = Bill.objects.get(serial=bill_serial, correlative=bill_correlative)
        CreditNote.objects.create(credit_note_serial=credit_serial, credit_note_number=credit_number,
                                  issue_date=date_issue, bill=bill_obj,
                                  purchase=purchase_obj)

        return JsonResponse({
            'message': 'Nota de Credito registrada',
            'parent': purchase_obj.id,
            'purchase_detail_id': purchase_detail_id,
            'nro_document': f"{credit_serial}-{credit_number}",
            'bill': str(bill_obj)
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)


def bill_credit_note(request):
    if request.method == 'GET':
        bill_detail_id = request.GET.get('bill_detail_id', '')
        bill_id = request.GET.get('bill_id', '')
        bill_obj = Bill.objects.get(id=int(bill_id))
        bill_detail_obj = BillDetail.objects.get(id=int(bill_detail_id))
        bill_serial = bill_obj.serial
        bill_correlative = bill_obj.correlative
        my_date = datetime.now()
        date_now = my_date.strftime("%Y-%m-%d")

        bill_set = Bill.objects.filter(status__in=['S', 'E']).order_by('register_date')

        bill_new_dict = []
        for b in bill_set:
            repay_loan_total = decimal.Decimal(b.repay_loan())
            bill_total = decimal.Decimal(b.bill_total_total)
            if bill_total != repay_loan_total:
                supplier_name = (b.supplier.business_name or b.supplier.name) if b.supplier else '-'
                item = {
                    'id': b.id,
                    'bill_number': b,
                    'supplier': supplier_name,
                    'total': str(round(b.bill_total_total, 2))
                }
                bill_new_dict.append(item)

        # Datos del producto a devolver para pre-cargar en la nota de crédito
        product = bill_detail_obj.product
        product_code = product.code or product.internal_code or ''
        product_name = product.name or ''
        product_quantity = bill_detail_obj.quantity
        product_unit = bill_detail_obj.unit
        unit_name = product_unit.name if product_unit else 'UND'
        # unit_display = f"{unit_name}-{product_unit.description}" if product_unit and product_unit.description else unit_name
        unit_display = f"{unit_name}" if product_unit and product_unit.description else unit_name

        # Obtener cantidad en unidades (equivalencia) y precio de compra desde ProductDetail
        quantity_in_units = bill_detail_obj.quantity
        price_purchase = bill_detail_obj.price_unit  # Fallback
        try:
            product_detail_obj = ProductDetail.objects.get(product=product, unit=product_unit)
            quantity_in_units = (bill_detail_obj.quantity * product_detail_obj.quantity_minimum).quantize(
                decimal.Decimal('0.00'), rounding=decimal.ROUND_UP
            )
            price_purchase = product_detail_obj.price_purchase
        except ProductDetail.DoesNotExist:
            pass

        # Total: cantidad * precio de compra (ProductDetail)
        amount_total = (bill_detail_obj.quantity * price_purchase).quantize(
            decimal.Decimal('0.00'), rounding=decimal.ROUND_HALF_UP
        )

        # Obtener unidad base (UND)
        unit_und = Unit.objects.filter(description='UND').first()
        if not unit_und:
            unit_und = Unit.objects.filter(name__icontains='UND').first()
        unit_und_name = unit_und.name if unit_und else 'UND'

        t = loader.get_template('buys/modal_credit_note.html')
        c = ({
            'bill_detail_obj': bill_detail_obj,
            'bill_serial': bill_serial,
            'bill_correlative': bill_correlative,
            'bill_obj': bill_obj,
            'date': date_now,
            'bill_set': bill_new_dict,
            'product_code': product_code,
            'product_name': product_name,
            'product_quantity': product_quantity,
            'quantity_in_units': quantity_in_units,
            'unit_display': unit_display,
            'unit_name': unit_name,
            'unit_und_name': unit_und_name,
            'price_purchase': price_purchase,
            'amount_total': amount_total,
            'purchase_detail_obj': None,
            'purchase_obj': None,
        })
        return JsonResponse({
            'form': t.render(c, request),
        })


def bill_create_credit_note(request):
    if request.method == 'POST':
        credit_serial = request.POST.get('credit-serial', '')
        credit_number = request.POST.get('credit-number', '')
        credit_date_issue = request.POST.get('credit-date-issue', '')
        credit_bill = request.POST.get('credit-bill-applied', '')
        credit_note_motive = request.POST.get('credit-note-motive', '')

        subsidiary_store = request.POST.get('subsidiary_store', '')

        credit_code = str(request.POST.get('credit-code'))
        credit_quantity = str(request.POST.get('credit-quantity'))
        credit_unit = str(request.POST.get('credit-unit'))
        credit_description = str(request.POST.get('credit-description'))
        credit_price_unit = decimal.Decimal(request.POST.get('credit-price-unit').replace(',', ''))
        credit_total = decimal.Decimal(request.POST.get('credit-total').replace(',', ''))

        bill_detail_id = request.POST.get('bill_detail', '')
        bill_detail_obj = BillDetail.objects.get(id=int(bill_detail_id))

        bill_obj = None
        bill_note_obj = bill_detail_obj.bill

        # Devolución (D): la salida ya se registró en kardex y batch al momento de la devolución.
        # Solo actualizar o crear los datos de la nota de crédito, sin registrar kardex.
        is_already_registered = bill_detail_obj.status_quantity == 'D'

        # Buscar CreditNote existente (PENDIENTE_NC) para este bill y producto
        existing_credit_note = CreditNote.objects.filter(
            credit_note_serial='PENDIENTE_NC',
            creditnotedetail__product=bill_detail_obj.product
        ).filter(
            Q(bill_note=bill_note_obj) | Q(bill=bill_note_obj)
        ).first()

        if existing_credit_note:
            # Actualizar CreditNote existente con serie, correlativo y datos
            existing_credit_note.credit_note_serial = credit_serial
            existing_credit_note.credit_note_number = credit_number
            existing_credit_note.issue_date = credit_date_issue if credit_date_issue else existing_credit_note.issue_date
            existing_credit_note.motive = credit_note_motive
            existing_credit_note.save()
            credit_note_obj = existing_credit_note

            # Actualizar CreditNoteDetail que corresponde a este producto
            credit_note_detail_obj = CreditNoteDetail.objects.filter(
                credit_note=existing_credit_note,
                product=bill_detail_obj.product
            ).first()
            if credit_note_detail_obj:
                credit_note_detail_obj.code = credit_code
                credit_note_detail_obj.quantity = credit_quantity
                credit_note_detail_obj.description = credit_description
                credit_note_detail_obj.price_unit = credit_price_unit
                credit_note_detail_obj.total = credit_total
                credit_note_detail_obj.save()
            else:
                credit_note_detail_obj = CreditNoteDetail.objects.create(
                    code=credit_code, quantity=credit_quantity,
                    description=credit_description,
                    price_unit=credit_price_unit, total=credit_total,
                    credit_note=credit_note_obj, product=bill_detail_obj.product,
                    unit=bill_detail_obj.unit
                )
        else:
            # Crear nueva CreditNote y CreditNoteDetail
            credit_note_obj = CreditNote.objects.create(
                credit_note_serial=credit_serial, credit_note_number=credit_number,
                issue_date=credit_date_issue,
                bill_note=bill_note_obj, motive=credit_note_motive
            )
            credit_note_detail_obj = CreditNoteDetail.objects.create(
                code=credit_code, quantity=credit_quantity,
                description=credit_description,
                price_unit=credit_price_unit, total=credit_total,
                credit_note=credit_note_obj, product=bill_detail_obj.product,
                unit=bill_detail_obj.unit
            )

        if credit_bill != '0':
            bill_obj = Bill.objects.get(id=int(credit_bill))
            credit_note_obj.status = 'E'
            credit_note_obj.save()

            loan_payment_obj = LoanPayment.objects.create(
                pay=credit_total, type='C', bill=bill_obj,
                operation_date=credit_date_issue,
                observation='Nota de crédito ' + f"{credit_serial}-{credit_number}"
            )
            TransactionPayment.objects.create(
                payment=credit_total, type='C',
                operation_code=f"{credit_serial}-{credit_number}",
                loan_payment=loan_payment_obj
            )

        # Solo registrar kardex si la salida NO fue registrada previamente (status != 'D')
        #if not is_already_registered and subsidiary_store:
        #    subsidiary_store_obj = SubsidiaryStore.objects.get(id=int(subsidiary_store))
         #   product_store_id = ProductStore.objects.get(
        #        product=bill_detail_obj.product,
        #        subsidiary_store=subsidiary_store_obj
        #    ).id
        #    quantity_minimum = ProductDetail.objects.filter(
        #        product=bill_detail_obj.product,
        #        unit=bill_detail_obj.unit
        #    ).last().quantity_minimum
        #    total_cost = credit_total
        #    kardex_credit_note_input(
        #        product_store_id,
        #        quantity_minimum * bill_detail_obj.quantity,
        #        total_cost,
        #        type_document='07',
        #        type_operation='06',
        #        credit_note_detail_obj=credit_note_detail_obj
        #    )

        return JsonResponse({
            'message': 'Nota de Credito registrada',
            'nro_document': f"{credit_serial}-{credit_number}",
            'bill': str(bill_obj)
        }, status=HTTPStatus.OK)
    return JsonResponse({'message': 'Error de peticion.'}, status=HTTPStatus.BAD_REQUEST)
