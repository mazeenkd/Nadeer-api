from io import BytesIO
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from PIL import Image, ImageOps


def money(**kwargs):
    return models.DecimalField(max_digits=12, decimal_places=2,
                               validators=[MinValueValidator(0)], **kwargs)


class StoreImageField(models.ImageField):
    """Re-encode every new upload before making it public."""

    def clean(self, value, model_instance):
        value = super().clean(value, model_instance)
        if value and not value._committed:
            if value.size > 8 * 1024 * 1024:
                raise ValidationError("Image trop lourde (8 Mo maximum).")
            try:
                with Image.open(value.file, formats=["JPEG", "PNG", "WEBP"]) as img:
                    if img.width * img.height > 24000000:
                        raise ValidationError("Maximum 24 mégapixels.")
                    photo = ImageOps.exif_transpose(img).convert("RGB")
                    photo.thumbnail((2400, 2400))
                    out = BytesIO()
                    photo.save(out, "WEBP", quality=88)
            except (OSError, Image.DecompressionBombError) as exc:
                raise ValidationError("Image JPEG, PNG ou WebP invalide.") from exc
            return ContentFile(out.getvalue(), name=uuid4().hex + ".webp")
        return value


class Category(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)
    image = StoreImageField(upload_to="categories/", blank=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class Product(models.Model):
    name = models.CharField(max_length=160)
    slug = models.SlugField(unique=True)
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    description = models.TextField()
    price = money()
    old_price = money(null=True, blank=True)
    material = models.TextField()
    care_instructions = models.TextField()
    size_guide = models.TextField()
    is_featured = models.BooleanField(default=False, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    is_demo = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def clean(self):
        if self.old_price is not None and self.price is not None and self.old_price <= self.price:
            raise ValidationError({"old_price": "Doit dépasser le prix actuel."})

    def __str__(self):
        return self.name


class ProductImage(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images")
    image = StoreImageField(upload_to="products/")
    color = models.CharField(max_length=50, blank=True, help_text="Même nom que la variante. Vide pour toutes.")
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "id"]


class ProductVariant(models.Model):
    SIZES = [(x, x) for x in ("S", "M", "L", "XL", "XXL")]
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="variants")
    color_name = models.CharField(max_length=50)
    color_hex = models.CharField(max_length=7, validators=[RegexValidator(r"^#[a-fA-F0-9]{6}$")])
    size = models.CharField(max_length=3, choices=SIZES)
    stock = models.PositiveIntegerField(default=0)
    sku = models.CharField(max_length=80, unique=True)

    class Meta:
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["product", "color_name", "size"], name="unique_option")]

    def __str__(self):
        return self.sku


def reference():
    return "ND-" + uuid4().hex[:16].upper()


class Promotion(models.Model):
    code = models.CharField(max_length=32, unique=True)
    influencer = models.CharField(max_length=100)
    percent = models.PositiveSmallIntegerField()
    active = models.BooleanField(default=True)


class Order(models.Model):
    promotion = models.ForeignKey(Promotion, null=True, blank=True, on_delete=models.PROTECT)
    promo_code = models.CharField(max_length=32, blank=True)
    promo_percent = models.PositiveSmallIntegerField(default=0)
    discount = money(default=0)
    class Status(models.TextChoices):
        NEW = "new", "Nouvelle commande"
        CONFIRMED = "confirmed", "Confirmée"
        PREPARING = "preparing", "En préparation"
        SHIPPED = "shipped", "Expédiée"
        DELIVERED = "delivered", "Livrée"
        CANCELLED = "cancelled", "Annulée"
        RETURNED = "returned", "Retournée"

    reference = models.CharField(max_length=24, default=reference, unique=True)
    request_key = models.UUIDField(unique=True)
    fingerprint = models.CharField(max_length=64)
    full_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=10, db_index=True)
    wilaya = models.CharField(max_length=100, db_index=True)
    municipality = models.CharField(max_length=100)
    address = models.CharField(max_length=300)
    notes = models.TextField(blank=True)
    internal_notes = models.TextField(blank=True)
    subtotal = money()
    delivery_method = models.CharField(max_length=8, choices=[("home", "Domicile"), ("desk", "Stop desk")], default="home")
    delivery_fee = money()
    total = money()
    status = models.CharField(max_length=20, choices=Status, default=Status.NEW, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def __str__(self):
        return self.reference


class OrderItem(models.Model):
    order = models.ForeignKey(Order, related_name="items", on_delete=models.CASCADE)
    product = models.ForeignKey(Product, null=True, on_delete=models.SET_NULL)
    product_name = models.CharField(max_length=160)
    variant = models.ForeignKey(ProductVariant, null=True, on_delete=models.SET_NULL)
    color = models.CharField(max_length=50)
    size = models.CharField(max_length=3)
    quantity = models.PositiveIntegerField()
    unit_price = money()
    total_price = money()


class SiteSettings(models.Model):
    delivery_fee = money(default=600)
    whatsapp = models.CharField(max_length=15, blank=True, validators=[RegexValidator(r"^[1-9][0-9]{7,14}$")],
                                help_text="Indicatif inclus, sans + ni espaces.")
    instagram = models.URLField(blank=True)
    facebook = models.URLField(blank=True)
    announcement = models.CharField(max_length=180, default="التوصيل إلى مختلف ولايات الجزائر بـ {fee} دج فقط")
    hero_image = StoreImageField(upload_to="hero/", blank=True)
    hero_title = models.CharField(max_length=90, default="نضارة تليق بك")
    hero_subtitle = models.CharField(max_length=150, default="قشابيات بلمسة عصرية")

    class Meta:
        verbose_name_plural = "Paramètres de la boutique"

    @classmethod
    def current(cls):
        return cls.objects.filter(pk=1).first() or cls(pk=1)

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def __str__(self):
        return "NADEER"
