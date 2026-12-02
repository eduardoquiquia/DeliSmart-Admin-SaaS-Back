from rest_framework import serializers, status, viewsets
from rest_framework.permissions import SAFE_METHODS, IsAuthenticated
from rest_framework.response import Response

from tenants.models import Licencia, Plan, Tenant
from tenants.plans import annual_amount, soles

from .permissions import IsSuperuser


class PlanSerializer(serializers.ModelSerializer):
    precio_anual = serializers.SerializerMethodField()
    suscriptores = serializers.SerializerMethodField()

    class Meta:
        model = Plan
        fields = (
            'id', 'codigo', 'nombre', 'descripcion', 'precio_mensual', 'precio_anual', 'descuento_anual',
            'caracteristicas', 'activo', 'destacado', 'orden', 'suscriptores',
        )

    def get_precio_anual(self, plan):
        return str(soles(annual_amount(plan)))

    def get_suscriptores(self, plan):
        return Tenant.objects.filter(plan_id=plan.codigo, estado=Tenant.Status.ACTIVE).count()

    def validate_codigo(self, value):
        # Restaurantes y licencias guardan el código: cambiarlo los dejaría sin plan.
        if self.instance is not None and value != self.instance.codigo:
            raise serializers.ValidationError('El código no se puede cambiar una vez creado el plan.')
        return value

    def validate_precio_mensual(self, value):
        if value <= 0:
            raise serializers.ValidationError('El precio debe ser mayor que cero.')
        return value

    def validate_descuento_anual(self, value):
        if value > 90:
            raise serializers.ValidationError('El descuento anual no puede superar el 90 %.')
        return value

    def validate_caracteristicas(self, value):
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise serializers.ValidationError('Usa una lista de textos.')
        return [item.strip() for item in value if item.strip()]

    def update(self, instance, validated_data):
        renamed = 'nombre' in validated_data and validated_data['nombre'] != instance.nombre
        plan = super().update(instance, validated_data)
        if renamed and plan.stripe_product_id:
            # El producto de Stripe guarda el nombre viejo: se crea otro al próximo cambio de plan.
            plan.stripe_product_id = ''
            plan.save(update_fields=['stripe_product_id', 'updated_at'])
        return plan


class IsSuperuserOrReadOnly(IsAuthenticated):
    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        return request.method in SAFE_METHODS or IsSuperuser().has_permission(request, view)


class PlanViewSet(viewsets.ModelViewSet):
    """Catálogo de planes. Los dueños solo leen los activos; el superusuario los administra."""

    permission_classes = [IsSuperuserOrReadOnly]
    serializer_class = PlanSerializer
    lookup_field = 'codigo'

    def get_queryset(self):
        plans = Plan.objects.all()
        return plans if self.request.user.is_superuser else plans.filter(activo=True)

    def destroy(self, request, *args, **kwargs):
        plan = self.get_object()
        in_use = (
            Tenant.objects.filter(plan_id=plan.codigo).exists()
            or Licencia.objects.filter(plan=plan.codigo).exists()
        )
        if in_use:
            return Response(
                {'detail': 'Hay restaurantes con este plan: desactívalo en lugar de eliminarlo.'},
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)
