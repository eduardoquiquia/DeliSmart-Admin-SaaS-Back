"""Acciones sobre la suscripción de Stripe, compartidas por Mi Plan (dueño) y el detalle del restaurante (superusuario)."""

import logging

import stripe
from rest_framework import serializers, status
from rest_framework.response import Response

from tenants.models import Tenant
from tenants.services import SubscriptionError, change_plan, resume_subscription, schedule_cancellation

from .licenses import LicenseSerializer

logger = logging.getLogger(__name__)


class ChangePlanSerializer(serializers.Serializer):
    plan_id = serializers.CharField(max_length=20)
    billing_cycle = serializers.ChoiceField(choices=Tenant.BillingCycle)


class CancelSerializer(serializers.Serializer):
    inmediato = serializers.BooleanField(default=False)


def run_subscription_action(action):
    """Ejecuta `action()` y traduce los fallos de Stripe en mensajes para el panel."""
    try:
        license_ = action()
    except SubscriptionError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_409_CONFLICT)
    except stripe.StripeError:
        logger.exception('Stripe rechazó la operación sobre la suscripción')
        return Response(
            {'detail': 'Stripe no pudo procesar el cambio. Inténtalo de nuevo en unos minutos.'},
            status=status.HTTP_502_BAD_GATEWAY,
        )
    return Response(LicenseSerializer(license_).data)


def change_plan_response(tenant, data):
    serializer = ChangePlanSerializer(data=data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    return run_subscription_action(lambda: change_plan(tenant, values['plan_id'], values['billing_cycle']))


def cancel_response(tenant, data, *, allow_immediate):
    serializer = CancelSerializer(data=data)
    serializer.is_valid(raise_exception=True)
    immediately = allow_immediate and serializer.validated_data['inmediato']
    return run_subscription_action(lambda: schedule_cancellation(tenant, immediately=immediately))


def resume_response(tenant):
    return run_subscription_action(lambda: resume_subscription(tenant))
