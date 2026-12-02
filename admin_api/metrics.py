from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from tenants.models import Licencia, PagoStripe, Plan, Tenant
from tenants.plans import monthly_equivalent

from .licenses import LicenseSerializer
from .payments import PaymentSerializer
from .permissions import IsSuperuser
from .tenants import TenantSerializer, tenants_with_license

EXPIRING_WINDOW_DAYS = 7
RECENT_LIMIT = 5
CHART_MONTHS = 6


def _soles(cents):
    return Decimal(cents) / 100


def _cancellation_rate(month_start):
    """Licencias canceladas este mes sobre las que estaban vigentes al empezarlo."""
    active_at_start = Licencia.objects.filter(
        Q(fecha_cancelacion__isnull=True) | Q(fecha_cancelacion__gte=month_start),
        fecha_inicio__lt=month_start,
        fecha_vencimiento__gte=month_start,
    ).count()
    cancelled = Licencia.objects.filter(fecha_cancelacion__gte=month_start).count()
    return round(cancelled * 100 / active_at_start, 1) if active_at_start else 0


def _months_back(today, count):
    """Primer día de cada uno de los últimos `count` meses, del más antiguo al actual."""
    months = []
    year, month = today.year, today.month
    for _ in range(count):
        months.append(today.replace(year=year, month=month, day=1))
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return months[::-1]


def _monthly_series(queryset, date_field, value, months):
    rows = (
        queryset.filter(**{f'{date_field}__gte': months[0]})
        .annotate(mes=TruncMonth(date_field))
        .values('mes')
        .annotate(valor=value)
    )
    by_month = {}
    for row in rows:
        mes = row['mes']
        key = (mes.date() if hasattr(mes, 'date') else mes).replace(day=1)
        by_month[key] = row['valor'] or 0
    return [{'mes': month.isoformat()[:7], 'valor': by_month.get(month, 0)} for month in months]


class MetricsView(APIView):
    permission_classes = [IsSuperuser]

    def get(self, request):
        today = timezone.localdate()
        month_start = today.replace(day=1)
        current = Licencia.objects.vigentes().select_related('restaurante')
        expiring = current.filter(
            fecha_vencimiento__lte=today + timedelta(days=EXPIRING_WINDOW_DAYS),
        ).order_by('fecha_vencimiento')
        recent = (
            tenants_with_license().exclude(stripe_customer_id='').order_by('-fecha_creacion')[:RECENT_LIMIT]
        )
        payments = PagoStripe.objects.select_related('restaurante').order_by('-fecha_pago', '-id')[:RECENT_LIMIT]
        plans = {plan.codigo: plan for plan in Plan.objects.all()}
        mrr = sum(
            monthly_equivalent(plans[item.plan], item.restaurante.billing_cycle)
            for item in current
            if item.plan in plans
        )
        months = _months_back(today, CHART_MONTHS)
        by_plan = dict(
            Tenant.objects.filter(estado=Tenant.Status.ACTIVE)
            .values_list('plan_id')
            .annotate(total=Count('id'))
        )
        return Response({
            'restaurantes_activos': Tenant.objects.filter(estado=Tenant.Status.ACTIVE).count(),
            'mrr': _soles(mrr),
            'nuevas_suscripciones_mes': Licencia.objects.filter(fecha_inicio__gte=month_start).count(),
            'ratio_cancelacion': _cancellation_rate(month_start),
            'ingresos_totales': PagoStripe.objects.aggregate(total=Sum('monto'))['total'] or Decimal('0.00'),
            # Los pedidos viven en el backend de restaurantes, que aún no expone este dato.
            'pedidos_globales': None,
            'licencias_por_vencer': LicenseSerializer(expiring, many=True).data,
            'ultimos_restaurantes': TenantSerializer(recent, many=True).data,
            'ultimos_pagos': PaymentSerializer(payments, many=True).data,
            'ingresos_mensuales': _monthly_series(PagoStripe.objects.all(), 'fecha_pago', Sum('monto'), months),
            'altas_mensuales': _monthly_series(
                Licencia.objects.all(), 'fecha_inicio', Count('id'), months,
            ),
            'restaurantes_por_plan': [
                {'plan': plan.codigo, 'nombre': plan.nombre, 'total': by_plan.get(plan.codigo, 0)}
                for plan in plans.values()
            ],
        })
