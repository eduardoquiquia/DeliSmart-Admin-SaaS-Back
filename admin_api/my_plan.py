import logging

import stripe
from django.conf import settings
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from tenants.models import PagoStripe, Tenant
from tenants.restaurant_link import SSONotConfigured, restaurant_sso_url
from tenants.services import SubscriptionError, billing_portal_url

from .licenses import LicenseSerializer
from .payments import PaymentSerializer
from .permissions import IsTenantOwner
from .subscriptions import cancel_response, change_plan_response, resume_response

logger = logging.getLogger(__name__)

PAYMENT_LIMIT = 10


class MyRestaurantSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tenant
        fields = ('nombre', 'subdominio', 'ruc', 'telefono', 'email_admin', 'estado', 'plan_id', 'billing_cycle')


class OwnerView(APIView):
    permission_classes = [IsTenantOwner]

    def tenant(self):
        return Tenant.objects.get(owner=self.request.user)


class MyPlanView(OwnerView):
    def get(self, request):
        tenant = self.tenant()
        license_ = tenant.licencias.select_related('restaurante').order_by('-fecha_inicio', '-id').first()
        payments = PagoStripe.objects.select_related('restaurante').filter(restaurante=tenant)
        return Response({
            'restaurante': MyRestaurantSerializer(tenant).data,
            'licencia': LicenseSerializer(license_).data if license_ else None,
            'pagos': PaymentSerializer(payments.order_by('-fecha_pago', '-id')[:PAYMENT_LIMIT], many=True).data,
            'tiene_cliente_stripe': bool(tenant.stripe_customer_id),
        })


class MyPlanChangeView(OwnerView):
    """Upgrade o downgrade de la suscripción en Stripe."""

    def post(self, request):
        return change_plan_response(self.tenant(), request.data)


class MyPlanCancelView(OwnerView):
    """El dueño solo programa la cancelación: conserva el servicio hasta el fin del periodo pagado."""

    def post(self, request):
        return cancel_response(self.tenant(), request.data, allow_immediate=False)


class MyPlanResumeView(OwnerView):
    def post(self, request):
        return resume_response(self.tenant())


class BillingPortalView(OwnerView):
    """Customer Portal de Stripe para la tarjeta, los datos de facturación y las facturas."""

    def post(self, request):
        try:
            url = billing_portal_url(self.tenant(), f'{settings.ADMIN_PANEL_URL}/mi-plan')
        except SubscriptionError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_409_CONFLICT)
        except stripe.StripeError:
            logger.exception('No se pudo abrir el portal de Stripe')
            return Response(
                {'detail': 'No pudimos abrir el portal de Stripe. Inténtalo de nuevo.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response({'url': url})


class RestaurantAccessView(OwnerView):
    """Enlace de un solo uso para entrar al panel de la pollería con la sesión ya iniciada."""

    def post(self, request):
        tenant = self.tenant()
        try:
            url = restaurant_sso_url(tenant, request.user)
        except SSONotConfigured:
            return Response(
                {'detail': 'El acceso al panel de la pollería aún no está configurado.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response({'url': url})
