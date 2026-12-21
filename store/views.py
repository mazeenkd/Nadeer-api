import hashlib
import json
from decimal import Decimal, ROUND_HALF_UP
from .models import Promotion
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.middleware.csrf import get_token
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from rest_framework import generics
from rest_framework.decorators import api_view
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from . import serializers as api
from .models import Category, Product, ProductVariant, Order, OrderItem, SiteSettings


@api_view(["GET"])
def settings(request):
    return Response(api.SettingsSerializer(SiteSettings.current()).data)


@never_cache
@api_view(["GET"])
def checkout(request):
    return Response({"token": get_token(request), "locations": api.LOCATIONS, "rates": api.RATES})


@never_cache
@api_view(["GET"])
def promo(request):
    code = request.query_params.get("code", "").strip().upper()
    offer = Promotion.objects.filter(code=code, active=True).first() if 0 < len(code) <= 32 else None
    if not offer:
        return Response({"detail": "رمز الخصم غير صالح أو متوقف."}, status=400)
    return Response({"code": offer.code, "percent": offer.percent})


class Categories(generics.ListAPIView):
    queryset = Category.objects.filter(is_active=True).order_by("id")
    serializer_class = api.CategorySerializer

    def get_serializer_context(self):
        return {}


catalog = Product.objects.filter(is_active=True, category__is_active=True).prefetch_related("images", "variants")


class Products(generics.ListAPIView):
    serializer_class = api.ProductSerializer

    def get_queryset(self):
        q = self.request.query_params
        products = catalog.order_by("id")
        if q.get("featured") == "true":
            products = products.filter(is_featured=True)
        if q.get("category"):
            products = products.filter(category__slug=q["category"])
        term = q.get("search", "")[:80].strip()
        if term:
            products = products.filter(Q(name__icontains=term) | Q(description__icontains=term)
                                       | Q(variants__color_name__icontains=term)).distinct()
        return products


class ProductDetail(generics.RetrieveAPIView):
    queryset = catalog
    serializer_class = api.ProductSerializer
    lookup_field = "slug"


class Conflict(APIException):
    status_code = 409
    default_detail = "تغيّر المخزون، يرجى تحديث الصفحة ومراجعة الكمية."


def replay(order, fingerprint):
    if order.fingerprint != fingerprint:
        raise Conflict("استُخدم رقم المحاولة لطلب مختلف")
    return Response(api.Receipt(order).data)


@transaction.atomic
def create_order(key, fingerprint, data):
    previous = Order.objects.filter(request_key=key).first()
    if previous:
        return replay(previous, fingerprint)
    quantities = {i["variant"]: i["quantity"] for i in data.pop("items")}
    variants = ProductVariant.objects.select_for_update().select_related("product").filter(
        pk__in=quantities, product__is_active=True, product__category__is_active=True
    ).order_by("pk")
    if len(variants) != len(quantities):
        raise Conflict()
    items = []
    subtotal = Decimal("0")
    for variant in variants:
        product = variant.product
        qty = quantities[variant.pk]
        updated = ProductVariant.objects.filter(pk=variant.pk, stock__gte=qty).update(stock=F("stock") - qty)
        if not updated:
            raise Conflict()
        subtotal += qty * product.price
        items.append(OrderItem(product=product, product_name=product.name, variant=variant,
                               color=variant.color_name, size=variant.size, quantity=qty,
                               unit_price=product.price, total_price=qty * product.price))
    fee = api.RATES[data["wilaya"]][data.get("delivery_method", "home")]
    discount = Decimal("0")
    if code := data.get("promo_code"):
        offer = Promotion.objects.select_for_update().filter(code=code, active=True).first()
        if not offer:
            raise Conflict("رمز الخصم غير صالح أو متوقف. احذفه أو أدخل رمزًا آخر.")
        discount = (subtotal * offer.percent / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        data.update(promotion=offer, promo_percent=offer.percent, discount=discount)
    total = subtotal - discount + fee
    if total != data.pop("expected_total", total) or total >= 10**10:
        raise Conflict("تغيّر المبلغ. حدّث الصفحة وراجع الطلب قبل التأكيد.")
    order = Order.objects.create(request_key=key, fingerprint=fingerprint, **data,
                                 subtotal=subtotal, delivery_fee=fee, total=total)
    for item in items:
        item.order = order
    OrderItem.objects.bulk_create(items)
    return Response(api.Receipt(order).data, status=201)


@method_decorator(never_cache, name="dispatch")
@method_decorator(csrf_protect, name="dispatch")
class Orders(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "order"

    def post(self, request):
        try:
            key = UUID(request.headers.get("Idempotency-Key", ""))
            if key.version != 4:
                raise ValueError
        except ValueError:
            return Response({"detail": "رقم المحاولة غير صالح"}, status=400)
        form = api.CheckoutSerializer(data=request.data)
        if not form.is_valid():
            return Response({"detail": "تحقق من بيانات التوصيل وخيارات المنتج.", "errors": form.errors}, status=400)
        data = form.validated_data
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
        try:
            return create_order(key, fingerprint, data)
        except IntegrityError:
            previous = Order.objects.filter(request_key=key).first()
            if not previous:
                raise
            return replay(previous, fingerprint)
