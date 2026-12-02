from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from tenants.models import Plan

from .helpers import make_license, make_tenant, superuser_client

URL = '/api/v1/admin/plans/'


def plan_payload(**overrides):
    return {
        'codigo': 'familiar',
        'nombre': 'Familiar',
        'descripcion': 'Para pollerías de barrio.',
        'precio_mensual': '79.90',
        'descuento_anual': 10,
        'caracteristicas': ['Asistente IA', ' ', 'Carta digital'],
        **overrides,
    }


class AdminPlanTests(TestCase):
    def setUp(self):
        self.api = superuser_client()

    def test_lists_seeded_catalog_with_annual_price(self):
        data = self.api.get(URL).data
        self.assertEqual([row['codigo'] for row in data], ['expreso', 'pro', 'cadenas'])
        self.assertEqual(data[1]['precio_anual'], '1910.40')

    def test_creates_plan_and_cleans_features(self):
        response = self.api.post(URL, plan_payload(), format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['caracteristicas'], ['Asistente IA', 'Carta digital'])
        self.assertEqual(response.data['precio_anual'], '862.92')

    def test_code_cannot_change(self):
        response = self.api.patch(f'{URL}pro/', {'codigo': 'premium'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_rejects_free_plan(self):
        response = self.api.post(URL, plan_payload(precio_mensual='0'), format='json')
        self.assertEqual(response.status_code, 400)

    def test_deactivate_hides_plan_from_owners_and_checkout(self):
        self.api.patch(f'{URL}cadenas/', {'activo': False}, format='json')

        owner = get_user_model().objects.create_user('ana@example.com', 'ana@example.com', 'x')
        make_tenant(owner=owner)
        client = APIClient()
        client.force_authenticate(owner)

        self.assertNotIn('cadenas', [row['codigo'] for row in client.get(URL).data])
        self.assertNotIn('cadenas', [row['id'] for row in APIClient().get('/api/plans/').data])

    def test_plan_in_use_cannot_be_deleted(self):
        make_license(make_tenant(plan_id='pro'))
        self.assertEqual(self.api.delete(f'{URL}pro/').status_code, 409)
        self.assertTrue(Plan.objects.filter(codigo='pro').exists())

    def test_unused_plan_can_be_deleted(self):
        self.api.post(URL, plan_payload(), format='json')
        self.assertEqual(self.api.delete(f'{URL}familiar/').status_code, 204)

    def test_owner_cannot_edit(self):
        owner = get_user_model().objects.create_user('ana@example.com', 'ana@example.com', 'x')
        make_tenant(owner=owner)
        client = APIClient()
        client.force_authenticate(owner)
        self.assertEqual(client.patch(f'{URL}pro/', {'nombre': 'X'}, format='json').status_code, 403)
