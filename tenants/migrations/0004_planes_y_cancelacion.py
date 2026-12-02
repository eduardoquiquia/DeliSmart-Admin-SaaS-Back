from decimal import Decimal

from django.db import migrations, models

# Catálogo inicial. Los códigos siguen siendo los del landing (expreso, pro, cadenas) para no romper el checkout.
PLANES_INICIALES = [
    {
        'codigo': 'expreso',
        'nombre': 'Básico',
        'descripcion': 'Para dark kitchens y cafeterías que quieren empezar a automatizar.',
        'precio_mensual': Decimal('99.00'),
        'orden': 1,
        'caracteristicas': [
            'Asistente IA 24/7 en WhatsApp',
            'Carta digital y toma de pedidos',
            'Panel de pedidos en tiempo real',
            'Soporte por correo',
        ],
    },
    {
        'codigo': 'pro',
        'nombre': 'Regular',
        'descripcion': 'Para restaurantes que quieren operar y vender sin límites.',
        'precio_mensual': Decimal('199.00'),
        'orden': 2,
        'destacado': True,
        'caracteristicas': [
            'Todo lo del plan Básico',
            'Combos y venta cruzada inteligente',
            'Envío automático a cocina',
            'Sincronización de ventas e inventario',
            'Soporte prioritario',
        ],
    },
    {
        'codigo': 'cadenas',
        'nombre': 'Pro',
        'descripcion': 'Para grupos gastronómicos con múltiples locales y operaciones complejas.',
        'precio_mensual': Decimal('349.00'),
        'orden': 3,
        'caracteristicas': [
            'Todo lo del plan Regular',
            'Gestión de múltiples locales',
            'Conexión directa a tu POS',
            'Reportes consolidados',
            'Acompañamiento dedicado',
        ],
    },
]


def crear_planes(apps, schema_editor):
    Plan = apps.get_model('tenants', 'Plan')
    for datos in PLANES_INICIALES:
        Plan.objects.get_or_create(codigo=datos['codigo'], defaults=datos)



class Migration(migrations.Migration):

    dependencies = [
        ('tenants', '0003_tenant_login_issued_at'),
    ]

    operations = [
        migrations.CreateModel(
            name='Plan',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('codigo', models.SlugField(max_length=20, unique=True)),
                ('nombre', models.CharField(max_length=80)),
                ('descripcion', models.CharField(blank=True, max_length=255)),
                ('precio_mensual', models.DecimalField(decimal_places=2, max_digits=10)),
                ('descuento_anual', models.PositiveSmallIntegerField(default=20)),
                ('caracteristicas', models.JSONField(blank=True, default=list)),
                ('activo', models.BooleanField(default=True)),
                ('destacado', models.BooleanField(default=False)),
                ('orden', models.PositiveSmallIntegerField(default=0)),
                ('stripe_product_id', models.CharField(blank=True, max_length=255)),
                ('fecha_creacion', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'ordering': ('orden', 'precio_mensual', 'id'),
            },
        ),
        migrations.AddField(
            model_name='licencia',
            name='cancelar_al_vencer',
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name='licencia',
            name='plan',
            field=models.CharField(max_length=20),
        ),
        migrations.AlterField(
            model_name='tenant',
            name='plan_id',
            field=models.CharField(max_length=20),
        ),
        migrations.RunPython(crear_planes, migrations.RunPython.noop),
    ]
