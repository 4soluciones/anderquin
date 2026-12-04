"""Mapa de permisos de negocio y acceso a módulos del ERP."""

ALL_MODULES = (
    'rrhh',
    'productos',
    'logistica',
    'contratos',
    'compras',
    'ventas',
    'cotizaciones',
    'finanzas',
    'reportes',
    'configuracion',
)

ROLE_MODULES = {
    'superuser': set(ALL_MODULES),
    'admin': set(ALL_MODULES),
    'rrhh': {'rrhh'},
    'logistica': {'productos', 'logistica', 'cotizaciones'},
    'compras': {'compras', 'logistica', 'productos', 'cotizaciones', 'finanzas', 'contratos'},
    'ventas': {'ventas', 'logistica', 'productos', 'cotizaciones', 'finanzas'},
    'finanzas': {'finanzas', 'reportes'},
}

NAMESPACE_DEFAULT = {
    'hrm': frozenset({'rrhh'}),
    'comercial': frozenset({'logistica'}),
    'buys': frozenset({'compras'}),
    'sales': frozenset({'ventas'}),
    'accounting': frozenset({'finanzas'}),
}

# Cualquier usuario autenticado (perfil, contraseña, cambio de sucursal).
ALWAYS_ALLOWED = {
    'hrm:profile',
    'hrm:settings_password',
    'hrm:password_change_done',
    'hrm:update_worker_establishment',
    'accounting:driver_travel_home',
    'accounting:driver_travel_detail',
    'accounting:driver_expense_save',
    'accounting:driver_expense_delete',
    'accounting:driver_advance_submit',
    'dashboard',
    'login',
    'logout',
}

URL_MODULES = {}


def _register(namespace, names, modules):
    required = frozenset(modules)
    for name in names:
        URL_MODULES['%s:%s' % (namespace, name)] = required


_register('sales', [
    'product_list', 'json_product_create', 'json_product_list', 'json_product_edit',
    'get_product', 'get_products_ajax', 'get_supplies_view', 'new_quantity_on_hand',
    'get_kardex_by_product', 'get_list_kardex', 'get_products_by_subsidiary',
    'new_subsidiary_store', 'get_recipe', 'get_unit_by_product', 'get_price_by_product',
    'get_recipe_by_product', 'product_print', 'product_print_one', 'stock_product',
    'kardex', 'get_product_autocomplete', 'get_product_by_id', 'modal_batch',
    'price_management', 'price_type_list', 'product_price_list', 'price_type_save',
    'price_type_delete', 'product_price_save', 'product_price_delete',
    'get_price_by_client_and_product', 'get_prices_by_price_type',
    'set_product_detail', 'get_product_detail', 'update_product_detail',
    'toogle_status_product_detail',
], ['productos'])

_register('sales', [
    'quotation_list', 'save_quotation', 'get_product_quotation', 'print_quotation',
    'get_clients_by_criteria', 'get_order_by_correlative',
], ['cotizaciones'])

_register('sales', [
    'bills_pending', 'assign_to_warehouse', 'save_detail_to_warehouse',
    'get_details_by_bill', 'bills_in_warehouse', 'check_batch_number',
    'create_warehouse_sale', 'delete_warehouse_sale',
], ['logistica'])

_register('sales', ['sales'], ['ventas', 'logistica'])

_register('sales', [
    'accounts_receivable_report', 'get_client_payment_modal', 'save_client_payment',
    'get_warranty_verification_modal', 'save_warranty_verification',
    'get_payment_details_modal', 'get_warranty_details_modal', 'get_payment_detail_view',
], ['ventas', 'finanzas'])

_register('sales', [
    'sales_report_professional', 'print_sales_report_professional', 'get_report_sales_subsidiary',
], ['ventas', 'reportes'])

_register('sales', ['stock_product_all'], ['productos', 'reportes'])
_register('sales', ['get_sales_quotation_by_subsidiary'], ['cotizaciones', 'reportes'])

_register('buys', [
    'contract_list', 'modal_contract_create', 'save_contract', 'modal_update_contract',
    'get_buys_by_contract', 'check_oc_update', 'save_update_contract', 'update_contract_status',
    'save_warranty_payment',
], ['contratos'])

_register('buys', [
    'contracts_detail', 'contracts_detail_pdf', 'contracts_detail_excel',
], ['contratos', 'reportes'])

_register('buys', [
    'report_purchases_all', 'report_purchases_by_supplier',
    'get_purchases_by_provider_category', 'report_purchases_by_subsidiary',
], ['reportes'])

_register('buys', ['report_administrative_purchases'], ['compras', 'reportes'])

_register('accounting', [
    'get_purchases_with_bill', 'get_purchase_list_finances', 'modal_bill_create',
    'save_bill', 'cancel_bill', 'get_bill', 'get_product_units', 'get_pending_oc_ajax',
    'print_pdf_bill_finances', 'credit_note_list', 'modal_register_credit_note',
    'create_credit_note_ajax', 'search_bill_ajax', 'get_bill_details_ajax',
    'get_credit_note_details_ajax',
], ['compras'])

_register('accounting', ['get_cash_report', 'get_cash_by_dates'], ['finanzas', 'reportes'])

_register('accounting', [
    'travel_advance_list', 'travel_advance_create', 'travel_advance_detail',
    'travel_expense_review', 'travel_advance_settle', 'travel_advance_return',
    'travel_advance_cancel',
], ['finanzas'])

_register('users', ['user_permissions'], ['configuracion'])


class Access(object):
    def __init__(self, modules, role_codes, role_names, is_developer, can_manage):
        self.modules = modules
        self.role_codes = role_codes
        self.role_names = role_names
        self.is_developer = is_developer
        self.can_manage = can_manage

    def can(self, module):
        return module in self.modules


def get_access(user):
    """Módulos visibles para el usuario. Se cachea en el objeto user de la petición."""
    if not getattr(user, 'is_authenticated', False):
        return Access(set(), set(), [], False, False)

    cached = getattr(user, '_nav_access', None)
    if cached is not None:
        return cached

    rows = list(user.user_roles.select_related('role').order_by('role__order', 'role__name'))
    role_codes = {row.role.code for row in rows}
    role_names = [row.role.name for row in rows if row.role.is_assignable]
    is_developer = bool(user.is_superuser or 'superuser' in role_codes)

    if is_developer or 'admin' in role_codes:
        modules = set(ALL_MODULES)
    else:
        modules = set()
        for code in role_codes:
            modules |= ROLE_MODULES.get(code, set())

    access = Access(
        modules=modules,
        role_codes=role_codes,
        role_names=role_names,
        is_developer=is_developer,
        can_manage=is_developer or 'admin' in role_codes,
    )
    user._nav_access = access
    return access


def url_is_allowed(user, namespace, url_name):
    if not getattr(user, 'is_authenticated', False):
        return True

    access = get_access(user)
    if access.is_developer:
        return True

    key = '%s:%s' % (namespace, url_name) if namespace else (url_name or '')
    if key in ALWAYS_ALLOWED or url_name in ALWAYS_ALLOWED:
        return True

    required = URL_MODULES.get(key)
    if required is None and namespace:
        required = NAMESPACE_DEFAULT.get(namespace)
    if required is None:
        return True
    return bool(access.modules.intersection(required))
