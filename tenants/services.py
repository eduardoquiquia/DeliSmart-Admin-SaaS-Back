import calendar
import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import stripe
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Licencia, PagoStripe, Plan, Tenant
from .plans import get_plan, monthly_equivalent, stripe_item_price_data, stripe_price_data

logger = logging.getLogger(__name__)

# Stripe expira una sesión de checkout sin pagar a las 24 horas.
CHECKOUT_LIFETIME = timedelta(hours=25)


class SubdomainTaken(Exception):
    pass


class EmailTaken(Exception):
    pass


class CheckoutNotPaid(Exception):
    pass


class CheckoutLoginUsed(Exception):
    pass


class SubscriptionError(Exception):
    """La suscripción no se puede gestionar. El mensaje se muestra tal cual en el panel."""


def get_stripe_client():
    return stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def start_checkout(data):
    """Registra al dueño y su restaurante, y devuelve la sesión de Stripe que los pagará."""
    client = get_stripe_client()
    tenant = _reserve_subdomain(client, data)
    owner = tenant.owner
    metadata = {
        'subdomain': tenant.subdominio,
        'restaurant_name': tenant.nombre,
        'plan_id': tenant.plan_id,
    }
    try:
        if not tenant.stripe_customer_id:
            customer = client.v1.customers.create(params={
                'email': owner.email,
                'name': owner.get_full_name(),
                'phone': tenant.telefono,
                'metadata': {'subdomain': tenant.subdominio},
            })
            tenant.stripe_customer_id = customer.id
        session = client.v1.checkout.sessions.create(params={
            'mode': 'subscription',
            'locale': 'es',
            'customer': tenant.stripe_customer_id,
            'line_items': [{
                'quantity': 1,
                'price_data': stripe_price_data(tenant.plan_id, tenant.billing_cycle),
            }],
            'metadata': metadata,
            'subscription_data': {'metadata': metadata},
            'success_url': f'{settings.LANDING_URL}/checkout/exito?session_id={{CHECKOUT_SESSION_ID}}',
            'cancel_url': f'{settings.LANDING_URL}/#planes',
        })
    except stripe.StripeError:
        tenant.delete()
        owner.delete()
        raise
    tenant.stripe_session_id = session.id
    tenant.save(update_fields=['stripe_session_id', 'stripe_customer_id', 'updated_at'])
    return session


def _release_session(client, session_id):
    """Invalida un checkout sin pagar. Devuelve False si ya se pagó y no se puede liberar."""
    previous = client.v1.checkout.sessions.retrieve(session_id)
    if previous.status == 'complete':
        return False
    if previous.status == 'open':
        client.v1.checkout.sessions.expire(session_id)
    return True


def _reserve_owner(client, data):
    """La cuenta queda inactiva hasta el pago, y solo una compra sin pagar puede reescribirla."""
    User = get_user_model()
    fields = {
        'first_name': data.pop('first_name'),
        'last_name': data.pop('last_name'),
    }
    email = data['email_admin']
    password = data.pop('password')

    user = User.objects.select_for_update().filter(email__iexact=email).first()
    if user is None:
        return User.objects.create_user(username=email, email=email, password=password, is_active=False, **fields)
    if user.is_active:
        raise EmailTaken

    stale = Tenant.objects.filter(owner=user).exclude(subdominio=data['subdominio']).first()
    if stale is not None:
        if stale.stripe_session_id and not _release_session(client, stale.stripe_session_id):
            raise EmailTaken
        stale.delete()

    user.first_name = fields['first_name']
    user.last_name = fields['last_name']
    user.set_password(password)
    user.save()
    return user


@transaction.atomic
def _reserve_subdomain(client, data):
    """
    Un subdominio sin pagar no bloquea a nadie: el último checkout invalida al
    anterior en Stripe, así dos personas nunca pagan por el mismo subdominio.
    """
    owner = _reserve_owner(client, data)
    tenant = Tenant.objects.select_for_update().filter(subdominio=data['subdominio']).first()
    if tenant is None:
        try:
            with transaction.atomic():
                return Tenant.objects.create(owner=owner, **data)
        except IntegrityError as exc:
            raise SubdomainTaken from exc

    if tenant.estado != Tenant.Status.PENDING or not tenant.stripe_session_id:
        raise SubdomainTaken
    if not _release_session(client, tenant.stripe_session_id):
        raise SubdomainTaken

    previous_owner = tenant.owner
    for field, value in data.items():
        setattr(tenant, field, value)
    tenant.owner = owner
    tenant.stripe_session_id = ''
    if previous_owner != owner:
        tenant.stripe_customer_id = ''
    tenant.save()
    if previous_owner is not None and previous_owner != owner:
        previous_owner.delete()
    return tenant


def _add_months(start, months):
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    return start.replace(year=year, month=month, day=min(start.day, calendar.monthrange(year, month)[1]))


def _json_payload(stripe_object):
    """Stripe convierte campos como `quantity_decimal` en Decimal, que JSONField no sabe guardar."""
    return json.loads(json.dumps(stripe_object.to_dict(), cls=DjangoJSONEncoder))


def _soles(cents):
    return Decimal(cents) / 100


@transaction.atomic
def provision_tenant(session):
    """Activa el tenant de una sesión pagada. Stripe puede repetir el evento."""
    # Los métodos de pago diferidos completan el checkout antes de cobrar.
    if session.payment_status == 'unpaid':
        return

    tenant = (
        Tenant.objects.select_for_update()
        .filter(subdominio=session.metadata.subdomain, stripe_session_id=session.id)
        .first()
    )
    if tenant is None:
        logger.error('Pago sin tenant reservado: sesión %s', session.id)
        return
    if tenant.estado != Tenant.Status.PENDING:
        return

    email = tenant.email_admin or session.customer_details.email
    temporary_password = None
    if tenant.owner is None:
        # Reservas hechas antes de que la compra registrara al dueño.
        temporary_password = secrets.token_urlsafe(12)
        tenant.owner = get_user_model().objects.create_user(
            username=tenant.subdominio,
            email=email,
            password=temporary_password,
        )
    else:
        tenant.owner.is_active = True
        tenant.owner.save(update_fields=['is_active'])
    tenant.estado = Tenant.Status.ACTIVE
    tenant.email_admin = email
    tenant.telefono = tenant.telefono or session.customer_details.phone or ''
    tenant.stripe_customer_id = session.customer or tenant.stripe_customer_id
    tenant.save()

    today = timezone.localdate()
    months = 12 if tenant.billing_cycle == Tenant.BillingCycle.ANNUAL else 1
    amount = _soles(session.amount_total)
    Licencia.objects.create(
        restaurante=tenant,
        plan=tenant.plan_id,
        fecha_inicio=today,
        fecha_vencimiento=_add_months(today, months),
        monto_pagado=amount,
        stripe_subscription_id=session.subscription or '',
    )
    PagoStripe.objects.create(
        restaurante=tenant,
        stripe_checkout_id=session.id,
        monto=amount,
        moneda=session.currency,
        raw_payload=_json_payload(session),
    )

    message = f'Tu restaurante ya está activo en https://{tenant.subdominio}.{settings.ROOT_DOMAIN}\n\n'
    if temporary_password:
        message += f'Usuario: {tenant.subdominio}\nContraseña temporal: {temporary_password}\n'
    else:
        message += f'Inicia sesión en {settings.LANDING_URL}/login con tu correo y tu contraseña.\n'

    # Si el correo falla se revierte todo y Stripe reintenta: la contraseña no se guarda en claro.
    send_mail(
        subject=f'Tu acceso a DeliSmart: {tenant.nombre}',
        message=message,
        from_email=None,
        recipient_list=[email],
    )
    return True


@transaction.atomic
def complete_checkout(session_id):
    """Confirma el pago al volver de Stripe y entrega al dueño para iniciar su sesión una sola vez."""
    tenant = Tenant.objects.select_for_update().filter(stripe_session_id=session_id).first()
    if tenant is None:
        raise Tenant.DoesNotExist
    if tenant.login_issued_at is not None:
        raise CheckoutLoginUsed

    session = get_stripe_client().v1.checkout.sessions.retrieve(session_id)
    if session.status != 'complete' or session.payment_status == 'unpaid':
        raise CheckoutNotPaid

    provision_tenant(session)
    tenant.refresh_from_db()
    tenant.login_issued_at = timezone.now()
    tenant.save(update_fields=['login_issued_at', 'updated_at'])
    return tenant.owner


def sync_pending_checkouts():
    """Activa los checkouts pagados cuyo webhook no llegó. Devuelve cuántos activó."""
    pending = Tenant.objects.filter(
        estado=Tenant.Status.PENDING,
        updated_at__gte=timezone.now() - CHECKOUT_LIFETIME,
    ).exclude(stripe_session_id='')

    activated = 0
    client = get_stripe_client()
    for tenant in pending:
        try:
            session = client.v1.checkout.sessions.retrieve(tenant.stripe_session_id)
        except stripe.StripeError:
            logger.exception('No se pudo consultar la sesión %s', tenant.stripe_session_id)
            continue
        if session.status == 'complete' and provision_tenant(session):
            activated += 1
    return activated


def _invoice_subscription_id(invoice):
    # La API de Stripe movió este campo a `parent`; las cuentas antiguas siguen enviando el anterior.
    data = invoice.to_dict()
    details = (data.get('parent') or {}).get('subscription_details') or {}
    return details.get('subscription') or data.get('subscription')


@transaction.atomic
def renew_license(invoice):
    """Registra el cobro de una renovación y extiende la licencia. Stripe puede repetir el evento."""
    # El primer cobro ya entra por checkout.session.completed.
    if invoice.billing_reason == 'subscription_create':
        return

    subscription_id = _invoice_subscription_id(invoice)
    license_ = (
        Licencia.objects.select_for_update().filter(stripe_subscription_id=subscription_id).first()
        if subscription_id
        else None
    )
    if license_ is None:
        logger.error('Factura sin licencia: %s', invoice.id)
        return

    amount = _soles(invoice.amount_paid)
    _, created = PagoStripe.objects.get_or_create(
        stripe_checkout_id=invoice.id,
        defaults={
            'restaurante_id': license_.restaurante_id,
            'monto': amount,
            'moneda': invoice.currency,
            'raw_payload': _json_payload(invoice),
        },
    )
    if not created:
        return

    period_end = max(line.period.end for line in invoice.lines.data)
    license_.fecha_vencimiento = timezone.localdate(datetime.fromtimestamp(period_end, tz=UTC))
    license_.monto_pagado += amount
    license_.estado = Licencia.Status.ACTIVE
    license_.save()


@transaction.atomic
def cancel_subscription(subscription):
    """Stripe da por terminada la suscripción: se cancela la licencia y se corta el acceso."""
    license_ = (
        Licencia.objects.select_for_update().filter(stripe_subscription_id=subscription.id).first()
    )
    if license_ is None:
        return
    license_.estado = Licencia.Status.CANCELLED
    license_.save()
    Tenant.objects.filter(pk=license_.restaurante_id).update(estado=Tenant.Status.SUSPENDED)


def _stripe_field(obj, name):
    """Lee un campo opcional: desde stripe 15, un StripeObject ya no es un dict y no tiene `.get()`."""
    return obj.to_dict().get(name)


def _stripe_period_end(subscription):
    # Las versiones nuevas de la API de Stripe guardan el periodo en cada ítem de la suscripción.
    data = subscription.to_dict()
    items = (data.get('items') or {}).get('data') or []
    ends = [item.get('current_period_end') for item in items if item.get('current_period_end')]
    end = max(ends) if ends else data.get('current_period_end')
    return timezone.localdate(datetime.fromtimestamp(end, tz=UTC)) if end else None


def _managed_subscription(tenant):
    """Licencia vigente del restaurante y su suscripción en Stripe, listas para modificar."""
    license_ = (
        Licencia.objects.select_for_update()
        .filter(restaurante=tenant)
        .order_by('-fecha_inicio', '-id')
        .first()
    )
    if license_ is None or not license_.stripe_subscription_id:
        raise SubscriptionError('Este restaurante no tiene una suscripción de Stripe asociada.')
    if license_.estado == Licencia.Status.CANCELLED:
        raise SubscriptionError('La suscripción ya está cancelada.')

    client = get_stripe_client()
    try:
        subscription = client.v1.subscriptions.retrieve(license_.stripe_subscription_id)
    except stripe.InvalidRequestError as exc:
        logger.warning('Suscripción %s no encontrada: %s', license_.stripe_subscription_id, exc)
        raise SubscriptionError(
            'La suscripción no existe en la cuenta de Stripe actual. Puede venir de una cuenta anterior.'
        ) from exc
    if subscription.status in ('canceled', 'incomplete_expired'):
        raise SubscriptionError('La suscripción ya terminó en Stripe.')
    return client, license_, subscription


def _ensure_stripe_product(client, plan):
    if not plan.stripe_product_id:
        product = client.v1.products.create(params={
            'name': f'DeliSmart {plan.nombre}',
            'metadata': {'plan_id': plan.codigo},
        })
        plan.stripe_product_id = product.id
        plan.save(update_fields=['stripe_product_id', 'updated_at'])
    return plan.stripe_product_id


def _record_paid_invoice(client, subscription):
    """Registra al momento el cobro de un upgrade, sin esperar el webhook."""
    invoice_id = _stripe_field(subscription, 'latest_invoice')
    if not invoice_id or not isinstance(invoice_id, str):
        return
    invoice = client.v1.invoices.retrieve(invoice_id)
    if invoice.status == 'paid' and invoice.billing_reason != 'subscription_create':
        renew_license(invoice)


@transaction.atomic
def change_plan(tenant, plan_id, billing_cycle):
    """
    Cambia el plan en Stripe. Un upgrade cobra la diferencia al instante y solo se aplica si el
    cobro sale bien; un downgrade deja el saldo a favor para la próxima factura.
    """
    tenant = Tenant.objects.select_for_update().get(pk=tenant.pk)
    try:
        plan = get_plan(plan_id, active_only=True)
    except Plan.DoesNotExist as exc:
        raise SubscriptionError('Ese plan no está disponible.') from exc
    if plan.codigo == tenant.plan_id and billing_cycle == tenant.billing_cycle:
        raise SubscriptionError('Ya tienes este plan.')

    client, license_, subscription = _managed_subscription(tenant)
    current = Plan.objects.filter(codigo=tenant.plan_id).first()
    upgrade = (
        current is None
        or (billing_cycle == 'annual' and tenant.billing_cycle != 'annual')
        or monthly_equivalent(plan, billing_cycle) > monthly_equivalent(current, tenant.billing_cycle)
    )
    item = subscription['items'].data[0]
    price_data = stripe_item_price_data(plan, billing_cycle, _ensure_stripe_product(client, plan))
    params = {
        'items': [{'id': item.id, 'price_data': price_data}],
        'proration_behavior': 'always_invoice' if upgrade else 'create_prorations',
    }
    if upgrade:
        params['payment_behavior'] = 'pending_if_incomplete'
    updated = client.v1.subscriptions.update(subscription.id, params=params)
    if _stripe_field(updated, 'pending_update'):
        raise SubscriptionError(
            'Stripe no pudo cobrar la diferencia. Actualiza tu método de pago e inténtalo de nuevo.'
        )
    # Cambiar de plan anula una cancelación programada.
    updated = client.v1.subscriptions.update(subscription.id, params={
        'cancel_at_period_end': False,
        'metadata': {'subdomain': tenant.subdominio, 'restaurant_name': tenant.nombre, 'plan_id': plan.codigo},
    })

    tenant.plan_id = plan.codigo
    tenant.billing_cycle = billing_cycle
    tenant.save(update_fields=['plan_id', 'billing_cycle', 'updated_at'])
    license_.plan = plan.codigo
    license_.cancelar_al_vencer = False
    license_.fecha_vencimiento = _stripe_period_end(updated) or license_.fecha_vencimiento
    license_.save()
    if upgrade:
        _record_paid_invoice(client, updated)
        license_.refresh_from_db()
    return license_


@transaction.atomic
def schedule_cancellation(tenant, *, immediately=False):
    """Por defecto la suscripción sigue hasta el fin del periodo pagado; `immediately` corta el acceso ya."""
    client, license_, subscription = _managed_subscription(tenant)
    if immediately:
        cancelled = client.v1.subscriptions.cancel(subscription.id)
        cancel_subscription(cancelled)
        license_.refresh_from_db()
        return license_
    client.v1.subscriptions.update(subscription.id, params={'cancel_at_period_end': True})
    license_.cancelar_al_vencer = True
    license_.save()
    return license_


@transaction.atomic
def resume_subscription(tenant):
    client, license_, subscription = _managed_subscription(tenant)
    client.v1.subscriptions.update(subscription.id, params={'cancel_at_period_end': False})
    license_.cancelar_al_vencer = False
    license_.save()
    return license_


@transaction.atomic
def sync_subscription(subscription):
    """`customer.subscription.updated`: refleja en la licencia lo que se cambió desde Stripe."""
    license_ = (
        Licencia.objects.select_for_update().filter(stripe_subscription_id=subscription.id).first()
    )
    if license_ is None or license_.estado == Licencia.Status.CANCELLED:
        return
    license_.cancelar_al_vencer = bool(_stripe_field(subscription, 'cancel_at_period_end'))
    license_.fecha_vencimiento = _stripe_period_end(subscription) or license_.fecha_vencimiento
    license_.save()


def _portal_configuration(client):
    """El portal necesita una configuración; en un sandbox nuevo no existe ninguna."""
    existing = client.v1.billing_portal.configurations.list(params={'active': True, 'limit': 1})
    if existing.data:
        return existing.data[0].id
    created = client.v1.billing_portal.configurations.create(params={
        'business_profile': {'headline': 'DeliSmart: gestiona tu suscripción'},
        'features': {
            'invoice_history': {'enabled': True},
            'payment_method_update': {'enabled': True},
            'customer_update': {'enabled': True, 'allowed_updates': ['email', 'name', 'phone']},
        },
    })
    return created.id


def billing_portal_url(tenant, return_url):
    """Customer Portal de Stripe: tarjeta, datos de facturación y facturas."""
    if not tenant.stripe_customer_id:
        raise SubscriptionError('Este restaurante no tiene un cliente de Stripe asociado.')
    client = get_stripe_client()
    try:
        session = client.v1.billing_portal.sessions.create(params={
            'customer': tenant.stripe_customer_id,
            'return_url': return_url,
            'locale': 'es',
            'configuration': _portal_configuration(client),
        })
    except stripe.InvalidRequestError as exc:
        logger.warning('No se pudo abrir el portal de %s: %s', tenant.subdominio, exc)
        raise SubscriptionError(
            'El cliente no existe en la cuenta de Stripe actual. Puede venir de una cuenta anterior.'
        ) from exc
    return session.url
