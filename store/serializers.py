import json
import re
from pathlib import Path

from rest_framework import serializers

from .delivery import MIN_FEE, RATES
from .models import Category, Product, ProductImage, ProductVariant, SiteSettings, Order, OrderItem

LOCATIONS = json.loads(Path(__file__).with_name("locations.json").read_text(encoding="utf-8"))


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name", "slug", "image"]


class SettingsSerializer(serializers.ModelSerializer):
    announcement = serializers.SerializerMethodField()

    delivery_rates = serializers.SerializerMethodField()
    delivery_fee = serializers.SerializerMethodField()

    def get_delivery_rates(self, obj):
        return RATES

    def get_delivery_fee(self, obj):
        return str(MIN_FEE)

    def get_announcement(self, obj):
        if obj.announcement in ("التوصيل إلى مختلف ولايات الجزائر بـ {fee} دج فقط", "التوصيل إلى مختلف ولايات الجزائر بـ 600 دج فقط"):
            return f"التوصيل ابتداءً من {MIN_FEE} دج حسب الولاية وطريقة الاستلام"
        return obj.announcement.replace("{fee}", str(MIN_FEE))

    class Meta:
        model = SiteSettings
        exclude = ["id"]


class ImageSerializer(serializers.ModelSerializer):
    image = serializers.SerializerMethodField()

    def get_image(self, obj):
        return obj.image.url

    class Meta:
        model = ProductImage
        fields = ["color", "image"]


class VariantSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductVariant
        fields = ["id", "size", "color_name", "color_hex", "stock"]


class ProductSerializer(serializers.ModelSerializer):
    images = ImageSerializer(many=True)
    variants = VariantSerializer(many=True)

    class Meta:
        model = Product
        exclude = ["is_active"]


class RequestedItem(serializers.Serializer):
    variant = serializers.IntegerField(min_value=1, max_value=2147483647)
    quantity = serializers.IntegerField(min_value=1, max_value=999)


class CheckoutSerializer(serializers.Serializer):
    full_name = serializers.CharField(min_length=3, max_length=120)
    phone = serializers.CharField(max_length=20)
    wilaya = serializers.CharField(max_length=100)
    municipality = serializers.CharField(max_length=100)
    delivery_method = serializers.ChoiceField(choices=["home", "desk"], required=False)
    address = serializers.CharField(max_length=300, allow_blank=True, required=False)
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True)
    items = RequestedItem(many=True, allow_empty=False, max_length=50)
    promo_code = serializers.CharField(max_length=32, required=False)

    def validate_promo_code(self, value):
        return value.upper()

    expected_total = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)

    def validate_phone(self, value):
        phone = re.sub(r"[\s-]", "", value)
        if not re.fullmatch(r"(?:0|\+213)[567][0-9]{8}", phone):
            raise serializers.ValidationError("رقم الهاتف غير صحيح")
        return phone.replace("+213", "0")

    def validate(self, data):
        if data["municipality"] not in LOCATIONS.get(data["wilaya"], []):
            raise serializers.ValidationError("تحقق من الولاية والبلدية")
        method = data.get("delivery_method", "home")
        if method not in RATES.get(data["wilaya"], {}):
            raise serializers.ValidationError("طريقة التوصيل غير متاحة لهذه الولاية")
        if method == "home" and len(data.get("address", "")) < 5:
            raise serializers.ValidationError("أدخل العنوان بالتفصيل")
        if method == "desk":
            data["address"] = ""
        rows = data["items"]
        if len({item["variant"] for item in rows}) != len(rows):
            raise serializers.ValidationError("لا تكرر نفس الخيار")
        return data


class ItemReceipt(serializers.ModelSerializer):
    class Meta:
        model = OrderItem
        fields = ["product_name", "color", "size", "quantity", "unit_price", "total_price"]


class Receipt(serializers.ModelSerializer):
    items = ItemReceipt(many=True)

    class Meta:
        model = Order
        fields = ["reference", "items", "subtotal", "promo_code", "promo_percent", "discount", "delivery_method", "delivery_fee", "total"]
