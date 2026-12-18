from django.conf import settings
from django.core.files import File
from django.core.management.base import BaseCommand
from django.db import transaction

from store.models import Category, Product, ProductImage, ProductVariant, SiteSettings


STYLES = [
    ("atlas", "الأطلس", 8900, [("زيتوني", "#48482a"), ("أسود", "#222225")], "تطريز نباتي عريض يزيّن الصدر وحافة القلنسوة"),
    ("sahara", "الصحراء", 8200, [("جملي", "#b98657"), ("بني", "#523229")], "جدائل دقيقة على الأكمام والصدر بألوان الصحراء"),
    ("casbah", "القصبة", 9400, [("فحمي", "#333234"), ("رمادي", "#a6a3a1")], "نقوش هندسية مستوحاة من زليج القصبة"),
    ("tlemcen", "تلمسان", 9900, [("عاجي", "#eee2ca"), ("رملي", "#d7b286")], "تطريز فاتح تنساب خيوطه على طول فتحة العنق"),
]


class Command(BaseCommand):
    help = "Install illustrative products without replacing existing records."

    @transaction.atomic
    def handle(self, **options):
        SiteSettings.objects.get_or_create(pk=1)
        category, _ = Category.objects.get_or_create(slug="qashabiyas", defaults={"name": "قشابيات"})
        for i, (slug, name, price, colors, detail) in enumerate(STYLES):
            product, created = Product.objects.get_or_create(slug=slug, defaults=dict(
                category=category, name="قشابية " + name, price=price, old_price=9100 if i == 1 else None,
                description=detail + "، بقصّة رحبة تمنحك الدفء وحرية الحركة.",
                material="مزيج صوف بنسيج كثيف وملمس ناعم، مع أزرار مجدولة من لون القماش.",
                care_instructions="تُنظّف على الجاف، وتُحفظ مطويّة بعيدًا عن الرطوبة.",
                size_guide="اختر حسب محيط الصدر بالسنتيمتر\nS  88–94\nM  95–101\nL  102–108\nXL  109–115\nXXL  116–122",
                is_featured=True, is_demo=True))
            if not created:
                continue
            for j, (color, hex_code) in enumerate(colors):
                for size, _ in ProductVariant.SIZES:
                    ProductVariant.objects.create(product=product, color_name=color, color_hex=hex_code,
                        size=size, stock=0 if j and size == "XXL" else 12, sku=f"DEMO-{slug}-{j}-{size}")
                for k in range(3):
                    path = settings.BASE_DIR / "demo" / f"{i}-{j}-{k}.webp"
                    with path.open("rb") as image:
                        ProductImage.objects.create(product=product, image=File(image, name=path.name),
                                                    color=color, display_order=j * 3 + k)
        self.stdout.write("Demo catalog ready. Prices and photos are illustrative.")
