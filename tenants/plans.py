"""Precios de los planes. El catálogo vive en la tabla Plan; los montos para Stripe se calculan aquí, en céntimos."""

from decimal import Decimal

from .models import Plan


def get_plan(plan_id, *, active_only=False):
    plans = Plan.objects.filter(activo=True) if active_only else Plan.objects.all()
    return plans.get(codigo=plan_id)


def monthly_amount(plan):
    return int(plan.precio_mensual * 100)


def annual_amount(plan):
    return monthly_amount(plan) * 12 * (100 - plan.descuento_anual) // 100


def cycle_amount(plan, billing_cycle):
    return annual_amount(plan) if billing_cycle == 'annual' else monthly_amount(plan)


def monthly_equivalent(plan, billing_cycle):
    """Lo que una suscripción aporta al MRR, en céntimos."""
    if billing_cycle == 'annual':
        return annual_amount(plan) // 12
    return monthly_amount(plan)


def soles(cents):
    return (Decimal(cents) / 100).quantize(Decimal('0.01'))


def _recurring(billing_cycle):
    return {'interval': 'year' if billing_cycle == 'annual' else 'month'}


def stripe_price_data(plan_id, billing_cycle):
    """Precio en línea para un checkout nuevo."""
    plan = get_plan(plan_id)
    return {
        'currency': 'pen',
        'unit_amount': cycle_amount(plan, billing_cycle),
        'recurring': _recurring(billing_cycle),
        'product_data': {'name': f'DeliSmart {plan.nombre}'},
    }


def stripe_item_price_data(plan, billing_cycle, product_id):
    """Precio en línea para cambiar el ítem de una suscripción existente: Stripe exige un producto ya creado."""
    return {
        'currency': 'pen',
        'unit_amount': cycle_amount(plan, billing_cycle),
        'recurring': _recurring(billing_cycle),
        'product': product_id,
    }
