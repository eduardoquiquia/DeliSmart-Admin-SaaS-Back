from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

import stripe
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from tenants.models import Licencia, PagoStripe, Plan, Tenant

from .helpers import make_license, make_tenant, superuser_client

PERIOD_END = int(datetime(2027, 1, 15, 12, tzinfo=UTC).timestamp())


def stripe_object(values):
    """Objeto real de la librería: sin `.get()` ni comportamiento de dict, como en producción."""
    return stripe.StripeObject.construct_from(values, 'sk_test_123')


def subscription(**overrides):
    return stripe_object({
        'id': 'sub_1',
        'status': 'active',
        'cancel_at_period_end': False,
        'latest_invoice': None,
        'pending_update': None,
        'items': {'object': 'list', 'data': [{'id': 'si_1', 'current_period_end': PERIOD_END}]},
        **overrides,
    })


def stripe_client():
    client = MagicMock()
    client.v1.subscriptions.retrieve.return_value = subscription()
    client.v1.subscriptions.update.return_value = subscription()
    client.v1.products.create.return_value = stripe_object({'id': 'prod_1'})
    return client


class OwnerSubscriptionTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user('ana@example.com', 'ana@example.com', 'clave-segura-123')
        self.tenant = make_tenant(owner=self.owner, plan_id='pro', stripe_customer_id='cus_1')
        self.license = make_license(self.tenant, stripe_subscription_id='sub_1')
        self.api = APIClient()
        self.api.force_authenticate(self.owner)

    def post(self, client, path, data=None):
        with patch('tenants.services.get_stripe_client', return_value=client):
            return self.api.post(f'/api/v1/admin/my-plan/{path}/', data or {}, format='json')

    def test_downgrade_keeps_credit_for_next_invoice(self):
        client = stripe_client()
        response = self.post(client, 'change', {'plan_id': 'expreso', 'billing_cycle': 'monthly'})

        self.assertEqual(response.status_code, 200)
        params = client.v1.subscriptions.update.call_args_list[0].kwargs['params']
        self.assertEqual(params['proration_behavior'], 'create_prorations')
        self.assertNotIn('payment_behavior', params)
        self.assertEqual(params['items'][0]['id'], 'si_1')
        self.assertEqual(params['items'][0]['price_data']['unit_amount'], 9900)
        self.assertEqual(params['items'][0]['price_data']['product'], 'prod_1')
        self.tenant.refresh_from_db()
        self.license.refresh_from_db()
        self.assertEqual((self.tenant.plan_id, self.license.plan), ('expreso', 'expreso'))
        self.assertEqual(self.license.fecha_vencimiento.isoformat(), '2027-01-15')
        self.assertEqual(Plan.objects.get(codigo='expreso').stripe_product_id, 'prod_1')

    def test_upgrade_charges_now_and_records_the_invoice(self):
        client = stripe_client()
        client.v1.subscriptions.update.return_value = subscription(latest_invoice='in_1')
        client.v1.invoices.retrieve.return_value = stripe_object({
            'id': 'in_1',
            'status': 'paid',
            'billing_reason': 'subscription_update',
            'amount_paid': 20000,
            'currency': 'pen',
            'subscription': 'sub_1',
            'lines': {
                'object': 'list',
                # Stripe entrega los decimales como Decimal: el pago debe poder guardarse igual.
                'data': [{'period': {'end': PERIOD_END}, 'quantity_decimal': Decimal('1')}],
            },
        })

        response = self.post(client, 'change', {'plan_id': 'cadenas', 'billing_cycle': 'monthly'})

        self.assertEqual(response.status_code, 200)
        params = client.v1.subscriptions.update.call_args_list[0].kwargs['params']
        self.assertEqual(params['proration_behavior'], 'always_invoice')
        self.assertEqual(params['payment_behavior'], 'pending_if_incomplete')
        self.assertTrue(PagoStripe.objects.filter(stripe_checkout_id='in_1', monto=200).exists())

    def test_failed_upgrade_payment_changes_nothing(self):
        client = stripe_client()
        client.v1.subscriptions.update.return_value = subscription(pending_update={'expires_at': 1})

        response = self.post(client, 'change', {'plan_id': 'cadenas', 'billing_cycle': 'monthly'})

        self.assertEqual(response.status_code, 409)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.plan_id, 'pro')

    def test_same_plan_is_rejected(self):
        response = self.post(stripe_client(), 'change', {'plan_id': 'pro', 'billing_cycle': 'monthly'})
        self.assertEqual(response.status_code, 409)

    def test_inactive_plan_is_rejected(self):
        Plan.objects.filter(codigo='cadenas').update(activo=False)
        response = self.post(stripe_client(), 'change', {'plan_id': 'cadenas', 'billing_cycle': 'monthly'})
        self.assertEqual(response.status_code, 409)

    def test_subscription_from_another_account(self):
        client = stripe_client()
        client.v1.subscriptions.retrieve.side_effect = stripe.InvalidRequestError('No such subscription', 'id')
        response = self.post(client, 'change', {'plan_id': 'expreso', 'billing_cycle': 'monthly'})
        self.assertEqual(response.status_code, 409)
        self.assertIn('cuenta de Stripe', response.data['detail'])

    def test_owner_cancels_at_period_end_only(self):
        client = stripe_client()
        response = self.post(client, 'cancel', {'inmediato': True})

        self.assertEqual(response.status_code, 200)
        client.v1.subscriptions.cancel.assert_not_called()
        client.v1.subscriptions.update.assert_called_once_with('sub_1', params={'cancel_at_period_end': True})
        self.license.refresh_from_db()
        self.assertTrue(self.license.cancelar_al_vencer)
        self.assertEqual(self.license.estado, Licencia.Status.ACTIVE)

    def test_resume_undoes_the_cancellation(self):
        Licencia.objects.filter(pk=self.license.pk).update(cancelar_al_vencer=True)
        response = self.post(stripe_client(), 'resume')
        self.assertEqual(response.status_code, 200)
        self.license.refresh_from_db()
        self.assertFalse(self.license.cancelar_al_vencer)

    def test_license_without_stripe_subscription(self):
        Licencia.objects.filter(pk=self.license.pk).update(stripe_subscription_id='')
        self.assertEqual(self.post(stripe_client(), 'cancel').status_code, 409)

    def test_portal_returns_to_my_plan(self):
        client = stripe_client()
        client.v1.billing_portal.configurations.list.return_value = stripe_object({'data': []})
        client.v1.billing_portal.configurations.create.return_value = stripe_object({'id': 'bpc_1'})
        client.v1.billing_portal.sessions.create.return_value = stripe_object({'url': 'https://billing.stripe.test/p'})

        response = self.post(client, 'portal')

        self.assertEqual(response.data['url'], 'https://billing.stripe.test/p')
        params = client.v1.billing_portal.sessions.create.call_args.kwargs['params']
        self.assertEqual(params['customer'], 'cus_1')
        self.assertEqual(params['configuration'], 'bpc_1')
        self.assertTrue(params['return_url'].endswith('/mi-plan'))


class AdminSubscriptionTests(TestCase):
    def setUp(self):
        self.api = superuser_client()
        self.tenant = make_tenant(plan_id='pro')
        self.license = make_license(self.tenant, stripe_subscription_id='sub_1')

    def post(self, client, path, data=None):
        with patch('tenants.services.get_stripe_client', return_value=client):
            return self.api.post(f'/api/v1/admin/tenants/{self.tenant.id}/{path}/', data or {}, format='json')

    def test_admin_can_cancel_immediately(self):
        client = stripe_client()
        client.v1.subscriptions.cancel.return_value = subscription(status='canceled')

        response = self.post(client, 'cancelar-suscripcion', {'inmediato': True})

        self.assertEqual(response.status_code, 200)
        self.license.refresh_from_db()
        self.tenant.refresh_from_db()
        self.assertEqual(self.license.estado, Licencia.Status.CANCELLED)
        self.assertEqual(self.tenant.estado, Tenant.Status.SUSPENDED)

    def test_admin_changes_plan(self):
        response = self.post(stripe_client(), 'cambiar-plan', {'plan_id': 'expreso', 'billing_cycle': 'annual'})
        self.assertEqual(response.status_code, 200)
        self.tenant.refresh_from_db()
        self.assertEqual((self.tenant.plan_id, self.tenant.billing_cycle), ('expreso', 'annual'))

    def test_detail_includes_history(self):
        data = self.api.get(f'/api/v1/admin/tenants/{self.tenant.id}/detalle/').data
        self.assertEqual(data['restaurante']['subdominio'], self.tenant.subdominio)
        self.assertEqual([row['id'] for row in data['licencias']], [self.license.id])
        self.assertIsNone(data['dueno'])


class WebhookSyncTests(TestCase):
    def test_subscription_updated_syncs_cancellation(self):
        from tenants.services import sync_subscription

        license_ = make_license(make_tenant(), stripe_subscription_id='sub_1')
        sync_subscription(subscription(cancel_at_period_end=True))
        license_.refresh_from_db()
        self.assertTrue(license_.cancelar_al_vencer)
        self.assertEqual(license_.fecha_vencimiento.isoformat(), '2027-01-15')
