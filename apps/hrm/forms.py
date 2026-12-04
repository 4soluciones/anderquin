from django import forms
from .models import *
from datetime import datetime


class FormEmployee(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(FormEmployee, self).__init__(*args, **kwargs)
        self.fields['license_type'].required = False
        if not self.data.get('license_type'):
            self.initial['license_type'] = self.instance.license_type or '12'

    def clean_license_type(self):
        return self.cleaned_data.get('license_type') or '12'

    class Meta:
        model = Employee
        fields = ('document_type', 'document_number',
                  'document_issuing_country', 'birthdate', 'paternal_last_name',
                  'maternal_last_name', 'names', 'gender', 'nationality',
                  'telephone_national_long_distance_code', 'telephone_number', 'email',
                  'address_1_road_type', 'address_1_road_name', 'address_1_road_number', 'address_1_department',
                  'address_1_interior', 'address_1_apple', 'address_1_lot', 'address_1_kilometer', 'address_1_block',
                  'address_1_stage', 'address_1_zone_type', 'address_1_zone_name', 'address_1_reference', 'address_1_district',
                  'n_license', 'license_type', 'license_expiration_date'
                  )
        labels = {
            'document_type': 'Tipo de documento (TD)',
            'document_number': 'Número de documento',
            'document_issuing_country': 'País emisor del documento',
            'birthdate': 'Fecha de nacimiento',
            'paternal_last_name': 'Apellido paterno',
            'maternal_last_name': 'Apellido materno',
            'names': 'Nombres',
            'gender': 'Sexo',
            'nationality': 'Nacionalidad',
            'telephone_national_long_distance_code': 'Teléfono - (CLDN)',
            'telephone_number': 'Teléfono – Número',
            'email': 'Correo electrónico',

            'address_1_road_type': 'Tipo de Vía',
            'address_1_road_name': 'Nombre de Vía',
            'address_1_road_number': 'Número de Vía',
            'address_1_department': 'Departamento',
            'address_1_interior': 'Interior',
            'address_1_apple': 'Manzana',
            'address_1_lot': 'Lote',
            'address_1_kilometer': 'Kilometro',
            'address_1_block': 'Block',
            'address_1_stage': 'Etapa',
            'address_1_zone_type': 'Tipo de Zona',
            'address_1_zone_name': 'Nombre de Zona',
            'address_1_reference': 'Referencia',
            'address_1_district': 'UBIGEO',

            'n_license': 'Numero de licencia',
            'license_type': 'Tipo de licencia',
            'license_expiration_date': 'Fecha de expiracion de licencia',

        }
        widgets = {
            'document_type': forms.Select(
                attrs={
                    'class': 'form-control form-control',
                    'placeholder': 'Seleccione tipo'
                    # Set some placeholder
                    # 'data-placeholder': 'Autocomplete ...',
                    # Only trigger autocompletion after 3 characters have been typed
                    # 'data-minimum-input-length': 3,
                    # 'aria-describedby': 'nameHelpInline',
                }
            ),
            'document_number': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                    'placeholder': 'Ingrese nro dni',
                    'required': 'true',
                    'autocomplete': 'off',
                }
            ),
            'document_issuing_country': forms.Select(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'birthdate': forms.DateInput(
                format=('%Y-%m-%d'),
                attrs={
                    'class': 'form-control form-control',
                    'type': 'date',
                    'pattern': '[0-9]{4}-[0-9]{2}-[0-9]{2}',
                    'required': 'true',
                }
            ),
            'paternal_last_name': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                    'autocomplete': 'off',
                }
            ),
            'maternal_last_name': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                    'autocomplete': 'off',
                }
            ),
            'names': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                    'required': 'true',
                    'autocomplete': 'off',
                }
            ),
            'gender': forms.Select(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'nationality': forms.Select(
                attrs={
                    'class': 'form-control form-control',
                    'required': 'true',
                }
            ),
            'telephone_national_long_distance_code': forms.Select(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'telephone_number': forms.NumberInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'email': forms.EmailInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_road_type': forms.Select(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_road_name': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_road_number': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_department': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_interior': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_apple': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_lot': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_kilometer': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_block': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_stage': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_zone_type': forms.Select(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_zone_name': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_reference': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'address_1_district': forms.Select(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'n_license': forms.TextInput(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'license_type': forms.Select(
                attrs={
                    'class': 'form-control form-control',
                }
            ),
            'license_expiration_date': forms.DateInput(
                format=('%Y-%m-%d'),
                attrs={
                    'class': 'form-control',
                    'type': 'date',
                }
            ),
        }


class FormWorker(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(FormWorker, self).__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False

    class Meta:
        model = Worker
        fields = (
            'contract_type', 'periodicity',
            'initial_basic_remuneration', 'situation', 'payment_type',
            'employee_category', 'user',
        )
        labels = {
            'contract_type': 'Tipo de contrato',
            'periodicity': 'Periodicidad de la remuneración',
            'initial_basic_remuneration': 'Remuneración básica',
            'situation': 'Situación',
            'payment_type': 'Tipo de pago',
            'employee_category': 'Tipo de empleado',
            'user': 'Usuario',
        }
        widgets = {
            'contract_type': forms.Select(attrs={'class': 'form-control'}),
            'periodicity': forms.Select(attrs={'class': 'form-control'}),
            'initial_basic_remuneration': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'situation': forms.Select(attrs={'class': 'form-control'}),
            'payment_type': forms.Select(attrs={'class': 'form-control'}),
            'employee_category': forms.Select(attrs={'class': 'form-control'}),
            'user': forms.Select(attrs={'class': 'form-control'}),
        }


class FormPeriod(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(FormPeriod, self).__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False

    class Meta:
        model = Period
        fields = (
            'worker_type',
        )
        labels = {
            'worker_type': 'Tipo de trabajador',
        }
        widgets = {
            'worker': forms.Select(
                attrs={
                    'class': 'form-control form-control-sm',
                }
            ),
            'start_or_restart_date': forms.DateInput(
                format=('%Y-%m-%d'),
                # default=datetime.now(),
                attrs={
                    'class': 'form-control form-control',
                    'type': 'date',
                    'pattern': '[0-9]{4}-[0-9]{2}-[0-9]{2}',
                    'required': 'true',
                    # 'value': (datetime.now()).strftime("%Y-%m-%d"),
                }
            ),
            'reason_for_withdrawal': forms.Select(
                attrs={
                    'class': 'form-control form-control-sm',
                }
            ),
            'worker_type': forms.Select(
                attrs={
                    'class': 'form-control',
                }
            ),
        }


class FormEstablishment(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(FormEstablishment, self).__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False

    class Meta:
        model = Establishment
        fields = (
            'worker',
            'subsidiary',
            'ruc_own',
        )
        labels = {
            'worker': 'Trabajador',
            'subsidiary': 'Sede',
            'ruc_own': 'Ruc',
        }
        widgets = {
            'subsidiary': forms.Select(
                attrs={
                    'class': 'form-control form-control-sm',
                }
            ),
        }


class FormPaymentAccountData(forms.ModelForm):
    class Meta:
        model = PaymentAccountData
        fields = (
            'worker',
            'financial_system_entity',
            'account_number_where_the_remuneration_is_paid',
        )
        labels = {
            'worker': 'Trabajador',
            'financial_system_entity': 'Código de entidad financiera',
            'account_number_where_the_remuneration_is_paid': 'Cuenta de remuneración',
        }
        widgets = {
            'financial_system_entity': forms.Select(
                attrs={
                    'class': 'form-control form-control-sm',
                }
            ),
            'account_number_where_the_remuneration_is_paid': forms.TextInput(
                attrs={
                    'class': 'form-control form-control-sm',
                }
            )
        }
