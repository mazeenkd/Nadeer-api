from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum, F
from .models import Promotion
from django.middleware.csrf import get_token
from django.urls import path
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from rest_framework import serializers
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.generics import get_object_or_404
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from .admin import export
from .models import Category, Order, Product, ProductImage, ProductVariant, SiteSettings
from .serializers import ImageSerializer, ItemReceipt

LOW_STOCK = 3


class LoginThrottle(AnonRateThrottle):
    rate = "8/min"
    scope = "staff_login"

    def get_cache_key(self, request, view):
        if request.method == "POST":
            return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


def can(user, action, model):
    return user.has_perm(f"store.{action}_{model._meta.model_name}")


def require(user, action, model):
    if can(user, action, model) or (action == "view" and can(user, "change", model)):
        return
    raise PermissionDenied()


def session_data(request):
    user = request.user
    staff = user.is_active and user.is_staff
    return {
        "token": get_token(request),
        "username": user.get_username() if staff else "",
        "permissions": [
            f"{action}_{model._meta.model_name}"
            for model in (Product, ProductImage, ProductVariant, Order, SiteSettings, Category, Promotion)
            for action in ("view", "add", "change")
            if staff and can(user, action, model)
        ],
    }


class Credentials(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(trim_whitespace=False, max_length=4096)


@method_decorator(never_cache, name="dispatch")
@method_decorator(csrf_protect, name="dispatch")
class Session(APIView):
    authentication_classes = [SessionAuthentication]
    throttle_classes = [LoginThrottle]

    def get(self, request):
        return Response(session_data(request))

    def post(self, request):
        credentials = Credentials(data=request.data)
        credentials.is_valid(raise_exception=True)
        user = authenticate(request._request, **credentials.validated_data)
        if not user or not user.is_staff or not user.is_active:
            return Response({"detail": "تعذّر تسجيل الدخول. تحقّق من بيانات حساب الإدارة."}, status=400)
        login(request._request, user)
        request.user = user
        return Response(session_data(request))

    def delete(self, request):
        logout(request._request)
        return Response({"token": get_token(request), "username": "", "permissions": []})


@method_decorator(never_cache, name="dispatch")
class StaffView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAdminUser]

    def page(self, queryset, serializer):
        pagination = PageNumberPagination()
        rows = pagination.paginate_queryset(queryset, self.request)
        return Response({"count": pagination.page.paginator.count,
                         "pages": pagination.page.paginator.num_pages,
                         "results": serializer(rows, many=True).data})


class StaleUpdate(APIException):
    status_code = 409
    default_detail = "تغيّرت البيانات منذ فتح الصفحة. حدّث القائمة وراجع التغييرات."


class StaffOrder(serializers.ModelSerializer):
    items = ItemReceipt(many=True)

    class Meta:
        model = Order
        fields = ["id", "reference", "full_name", "phone", "wilaya", "municipality", "address",
                  "notes", "internal_notes", "status", "promo_code", "promo_percent", "discount", "subtotal", "delivery_fee", "total",
                  "created_at", "delivery_method", "items"]


class OrderChange(serializers.Serializer):
    status = serializers.ChoiceField(choices=Order.Status.choices)
    internal_notes = serializers.CharField(allow_blank=True, max_length=5000)
    previous_status = serializers.ChoiceField(choices=Order.Status.choices)
    previous_notes = serializers.CharField(allow_blank=True, trim_whitespace=False)


class OrderFilter(serializers.Serializer):
    promotion_id = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    status = serializers.ChoiceField(choices=Order.Status.choices, required=False)
    date = serializers.DateField(required=False)
    wilaya = serializers.CharField(max_length=100, required=False)
    search = serializers.CharField(max_length=120, required=False, allow_blank=True)


class Orders(StaffView):
    def get(self, request):
        require(request.user, "view", Order)
        filters = OrderFilter(data=request.query_params)
        filters.is_valid(raise_exception=True)
        values = filters.validated_data
        search = values.pop("search", "")
        if "date" in values:
            values["created_at__date"] = values.pop("date")
        orders = Order.objects.filter(**values).order_by("-created_at", "-pk")
        if search:
            orders = orders.filter(Q(reference__icontains=search) | Q(phone__contains=search)
                                   | Q(full_name__icontains=search))
        if request.query_params.get("export") == "csv":
            return export(None, request, orders)
        response = self.page(orders.prefetch_related("items"), StaffOrder)
        response.data["wilayas"] = list(Order.objects.order_by("wilaya").values_list("wilaya", flat=True).distinct())
        return response


class EditOrder(StaffView):
    def patch(self, request, pk):
        require(request.user, "change", Order)
        form = OrderChange(data=request.data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        updated = Order.objects.filter(
            pk=pk, status=values.pop("previous_status"), internal_notes=values.pop("previous_notes")
        ).update(**values)
        if not updated:
            raise StaleUpdate()
        return Response(status=204)


class StockItem(serializers.ModelSerializer):
    product_name = serializers.CharField(source="product.name")

    class Meta:
        model = ProductVariant
        fields = ["id", "sku", "product_name", "color_name", "color_hex", "size", "stock"]


class StockChange(serializers.Serializer):
    stock = serializers.IntegerField(min_value=0, max_value=2147483647)
    previous_stock = serializers.IntegerField(min_value=0, max_value=2147483647)


class Stock(StaffView):
    def get(self, request):
        require(request.user, "view", ProductVariant)
        variants = ProductVariant.objects.select_related("product").order_by("product_id", "pk")
        search = request.query_params.get("search", "")[:120].strip()
        if search:
            variants = variants.filter(Q(product__name__icontains=search) | Q(sku__icontains=search)
                                       | Q(color_name__icontains=search))
        level = request.query_params.get("level")
        if level == "empty":
            variants = variants.filter(stock=0)
        elif level == "low":
            variants = variants.filter(stock__lte=LOW_STOCK)
        return self.page(variants, StockItem)


class EditStock(StaffView):
    def patch(self, request, pk):
        require(request.user, "change", ProductVariant)
        form = StockChange(data=request.data)
        form.is_valid(raise_exception=True)
        values = form.validated_data
        updated = ProductVariant.objects.filter(pk=pk, stock=values["previous_stock"]).update(stock=values["stock"])
        if not updated:
            raise StaleUpdate()
        return Response(status=204)


class Overview(StaffView):
    def get(self, request):
        result = {}
        if can(request.user, "view", Order) or can(request.user, "change", Order):
            orders = Order.objects.all()
            result["orders"] = orders.aggregate(
                total=Count("id"), new=Count("id", filter=Q(status=Order.Status.NEW)),
                delivered=Sum(F("subtotal") - F("discount"), filter=Q(status=Order.Status.DELIVERED), default=0))
            recent = orders.order_by("-created_at", "-pk").prefetch_related("items")[:5]
            result["recent"] = StaffOrder(recent, many=True).data
        if can(request.user, "view", ProductVariant) or can(request.user, "change", ProductVariant):
            variants = ProductVariant.objects.all()
            result["inventory"] = variants.aggregate(
                units=Sum("stock", default=0), low=Count("id", filter=Q(stock__lte=LOW_STOCK)))
            low = variants.filter(stock__lte=LOW_STOCK).select_related("product").order_by("stock", "pk")[:5]
            result["low"] = StockItem(low, many=True).data
        return Response(result)


class CatalogItem(serializers.ModelSerializer):
    images = ImageSerializer(many=True, read_only=True)

    class Meta:
        model = Product
        fields = ["id", "name", "slug", "category", "description", "material", "care_instructions",
                  "size_guide", "price", "old_price", "is_active", "is_featured", "is_demo", "images"]

    def validate(self, attrs):
        price = attrs.get("price", getattr(self.instance, "price", None))
        old = attrs.get("old_price", getattr(self.instance, "old_price", None))
        if old is not None and price is not None and old <= price:
            raise serializers.ValidationError({"old_price": "السعر السابق يجب أن يكون أكبر من السعر الحالي."})
        return attrs


class CategoryForm(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["name", "slug"]


class Categories(StaffView):
    def post(self, request):
        require(request.user, "add", Category)
        form = CategoryForm(data=request.data)
        form.is_valid(raise_exception=True)
        form.save()
        return Response(status=201)


class Catalog(StaffView):
    def get(self, request):
        require(request.user, "view", Product)
        products = Product.objects.order_by("-pk").prefetch_related("images")
        search = request.query_params.get("search", "")[:120].strip()
        if search:
            products = products.filter(Q(name__icontains=search) | Q(slug__icontains=search))
        response = self.page(products, CatalogItem)
        response.data["categories"] = list(Category.objects.order_by("pk").values("id", "name", "is_active"))
        return response

    def post(self, request):
        require(request.user, "add", Product)
        form = CatalogItem(data=request.data)
        form.is_valid(raise_exception=True)
        form.save()
        return Response(form.data, status=201)


class EditProduct(StaffView):
    @transaction.atomic
    def patch(self, request, pk):
        require(request.user, "change", Product)
        product = get_object_or_404(Product.objects.select_for_update(), pk=pk)
        form = CatalogItem(product, data=request.data, partial=True)
        form.is_valid(raise_exception=True)
        form.save()
        return Response(form.data)


class NewVariant(serializers.ModelSerializer):
    class Meta:
        model = ProductVariant
        fields = ["product", "color_name", "color_hex", "size", "sku", "stock"]


class Variants(StaffView):
    def post(self, request):
        require(request.user, "add", ProductVariant)
        form = NewVariant(data=request.data)
        form.is_valid(raise_exception=True)
        form.save()
        return Response(status=201)


class Images(StaffView):
    parser_classes = [MultiPartParser]

    def post(self, request, pk):
        require(request.user, "add", ProductImage)
        product = get_object_or_404(Product, pk=pk)
        photo = ProductImage(product=product, color=request.data.get("color", ""),
                             image=request.FILES.get("image"), display_order=request.data.get("display_order", 0))
        try:
            photo.full_clean()
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict) from exc
        photo.save()
        return Response(status=201)


class SettingsForm(serializers.ModelSerializer):
    class Meta:
        model = SiteSettings
        fields = ["whatsapp", "instagram", "facebook", "announcement",
                  "hero_title", "hero_subtitle"]


class Preferences(StaffView):
    def get(self, request):
        require(request.user, "view", SiteSettings)
        return Response(SettingsForm(SiteSettings.current()).data)

    @transaction.atomic
    def patch(self, request):
        require(request.user, "change", SiteSettings)
        settings = SiteSettings.objects.select_for_update().filter(pk=1).first()
        if settings is None:
            require(request.user, "add", SiteSettings)
        form = SettingsForm(settings or SiteSettings(pk=1), data=request.data, partial=True)
        form.is_valid(raise_exception=True)
        form.save()
        return Response(form.data)


class PromotionForm(serializers.ModelSerializer):
    percent = serializers.IntegerField(min_value=1, max_value=100)
    code = serializers.RegexField(r"^[a-zA-Z0-9_-]+$", max_length=32)
    uses = serializers.IntegerField(read_only=True)
    delivered = serializers.IntegerField(read_only=True)
    cancelled = serializers.IntegerField(read_only=True)
    returned = serializers.IntegerField(read_only=True)

    def validate_code(self, value):
        code = value.upper()
        if Promotion.objects.filter(code=code).exclude(pk=getattr(self.instance, "pk", None)).exists():
            raise serializers.ValidationError("رمز مستخدم")
        return code

    class Meta:
        model = Promotion
        fields = ["id", "influencer", "code", "percent", "active", "uses",
                  "delivered", "cancelled", "returned"]


class Promotions(StaffView):
    def get(self, request):
        require(request.user, "view", Promotion)
        promotions = Promotion.objects.annotate(
            uses=Count("order"),
            delivered=Count("order", filter=Q(order__status=Order.Status.DELIVERED)),
            cancelled=Count("order", filter=Q(order__status=Order.Status.CANCELLED)),
            returned=Count("order", filter=Q(order__status=Order.Status.RETURNED)),
        ).order_by("-pk")
        return self.page(promotions, PromotionForm)

    def post(self, request):
        require(request.user, "add", Promotion)
        form = PromotionForm(data=request.data)
        form.is_valid(raise_exception=True)
        form.save()
        return Response(status=201)


class EditPromotion(StaffView):
    def patch(self, request, pk):
        require(request.user, "change", Promotion)
        form = PromotionForm(get_object_or_404(Promotion, pk=pk), data=request.data, partial=True)
        form.is_valid(raise_exception=True)
        form.save()
        return Response(status=204)


urlpatterns = [
    path("promotions/", Promotions.as_view()),
    path("promotions/<int:pk>/", EditPromotion.as_view()),
    path("session/", Session.as_view()),
    path("overview/", Overview.as_view()),
    path("orders/", Orders.as_view()),
    path("orders/<int:pk>/", EditOrder.as_view()),
    path("stock/", Stock.as_view()),
    path("stock/<int:pk>/", EditStock.as_view()),
    path("products/", Catalog.as_view()),
    path("categories/", Categories.as_view()),
    path("products/<int:pk>/", EditProduct.as_view()),
    path("products/<int:pk>/images/", Images.as_view()),
    path("variants/", Variants.as_view()),
    path("settings/", Preferences.as_view()),
]
