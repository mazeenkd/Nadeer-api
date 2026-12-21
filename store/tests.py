from io import BytesIO
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms import modelform_factory
from django.test import Client, TestCase
from PIL import Image

from .models import Category, Order, Product, ProductImage, ProductVariant, SiteSettings


class StoreTests(TestCase):
    def setUp(self):
        cache.clear()
        category = Category.objects.create(name="قشابيات", slug="coats")
        self.p = Product.objects.create(name="الأطلس", slug="atlas", category=category,
                                        price=8900, is_featured=True)
        self.variants = [
            ProductVariant.objects.create(product=self.p, color_name="زيتوني", color_hex="#344438",
                                            size=size, stock=3, sku=size)
            for size in ("S", "M")
        ]
        self.data = dict(full_name="اختبار المتجر", phone="+213 550000000", wilaya="الجزائر",
                         municipality="الجزائر الوسطى", address="عنوان تجريبي",
                         items=[dict(variant=self.variants[0].pk, quantity=1, price=1)],
                         delivery_fee=0, total=1)
        self.key = str(uuid4())

    def submit(self, **changes):
        return self.client.post("/api/orders/", self.data | changes, content_type="application/json",
                                HTTP_IDEMPOTENCY_KEY=self.key)

    def test_direct_price_snapshot_privacy_and_retry(self):
        response = self.submit()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["total"], "9500.00")
        self.assertEqual(Order.objects.get().phone, "0550000000")
        self.assertNotIn("phone", response.json())
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.p.price = 5000
        self.p.save()
        self.assertEqual(response.json(), self.submit().json())
        self.assertEqual(self.submit(address="عنوان مختلف").status_code, 409)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(ProductVariant.objects.get(size="S").stock, 2)
        self.assertEqual(self.client.get("/api/orders/").status_code, 405)
        self.assertEqual(self.client.get("/api/orders/" + response.json()["reference"] + "/").status_code, 404)

    def test_promo(self):
        from .models import Promotion
        offer = Promotion.objects.create(code="AMAL", influencer="Amal", percent=15)
        self.assertEqual(self.client.get("/api/promo/?code=amal").json(), {"code":"AMAL","percent":15})
        self.assertEqual(self.submit(promo_code="other").status_code, 409)
        self.assertEqual(self.submit(promo_code="amal", expected_total="9500").status_code, 409)
        result = self.submit(promo_code=" amal ", expected_total="8165", discount=9999).json()
        self.assertEqual(result["discount"], "1335.00")
        offer.active = False
        offer.save()
        self.assertEqual(self.submit(promo_code="amal", expected_total="8165").json(), result)
        self.key = str(uuid4())
        self.assertEqual(self.submit(promo_code="amal").status_code, 409)
        self.assertEqual(ProductVariant.objects.get(size="S").stock, 2)

    def test_fixed_cart_fee(self):
        items = [dict(variant=v.pk, quantity=2) for v in self.variants]
        result = self.submit(items=items).json()
        self.assertEqual((result["delivery_fee"], result["total"]), ("600.00", "36200.00"))
        self.assertEqual(len(result["items"]), 2)

    def test_delivery_quotes_and_pickup(self):
        SiteSettings.objects.create(delivery_fee=750)
        public = self.client.get("/api/settings/").json()
        self.assertIn("300", public["announcement"])
        checkout = self.client.get("/api/checkout/").json()
        self.assertEqual(public["delivery_rates"], checkout["rates"])
        self.assertEqual(len(checkout["rates"]), 56)
        self.assertTrue(checkout["rates"].keys() <= checkout["locations"].keys())
        self.assertEqual(checkout["rates"]["بشار"], {"home": 1300, "desk": 900})
        self.assertEqual(self.submit(delivery_method="unknown").status_code, 400)
        self.assertEqual(self.submit(delivery_method="desk", expected_total=9000).status_code, 409)
        response = self.submit(delivery_method="desk", address="", delivery_fee=0, expected_total=9300)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["delivery_fee"], "400.00")
        self.assertEqual(Order.objects.get().delivery_method, "desk")

    def test_wilaya_price_with_discount(self):
        from .models import Promotion
        from .serializers import LOCATIONS
        Promotion.objects.create(code="SAVE", influencer="Test", percent=10)
        for name in ("برج باجي مختار", "عين قزام", "آفلو"):
            self.assertEqual(self.submit(wilaya=name, municipality=LOCATIONS[name][0]).status_code, 400)
        response = self.submit(wilaya="جانت", municipality=LOCATIONS["جانت"][0],
                               delivery_method="home", promo_code="SAVE")
        self.assertEqual(response.json()["total"], "10260.00")
        self.assertEqual(response.json()["delivery_fee"], "2250.00")

    def test_validation(self):
        for changes in [dict(phone="0451234567"), dict(wilaya="وهران"), dict(address=""),
                        dict(items=[]), dict(items=self.data["items"] * 2),
                        dict(items=[dict(variant=1, quantity=-2)])]:
            self.assertEqual(self.submit(**changes).status_code, 400)
        self.key = "abc"
        self.assertEqual(self.submit().status_code, 400)
        self.assertFalse(Order.objects.exists())

    def test_atomic_rollback_and_sold_out(self):
        self.assertEqual(self.submit(expected_total="1.00").status_code, 409)
        items = [dict(variant=v.pk, quantity=i + 3) for i, v in enumerate(self.variants)]
        self.assertEqual(self.submit(items=items).status_code, 409)
        self.assertFalse(Order.objects.exists())
        self.assertEqual(ProductVariant.objects.get(size="S").stock, 3)
        self.assertEqual(self.submit(items=items[:1]).status_code, 201)
        self.key = str(uuid4())
        self.assertEqual(self.submit().status_code, 409)
        self.assertEqual(Order.objects.count(), 1)

    def test_public_catalog(self):
        url = "/api/products/?featured=true&category=coats&search=زيتوني"
        self.assertEqual(self.client.get(url).json()["count"], 1)
        Category.objects.update(is_active=False)
        self.assertEqual(self.client.get(url).json()["count"], 0)
        self.assertEqual(self.client.get("/api/products/atlas/").status_code, 404)
        self.assertEqual(self.submit().status_code, 409)

    def test_csrf_and_locations(self):
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(self.submit().status_code, 403)
        payload = self.client.get("/api/checkout/").json()
        self.assertEqual(len(payload["locations"]), 69)
        self.assertEqual(sum(map(len, payload["locations"].values())), 1541)
        self.client.defaults["HTTP_X_CSRFTOKEN"] = payload["token"]
        self.assertEqual(self.submit().status_code, 201)

    def test_admin_workflow(self):
        ref = self.submit().json()["reference"]
        url = "/admin/store/order/"
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(get_user_model().objects.create_superuser(username="test"))
        self.assertContains(self.client.get(url), ref)
        order = Order.objects.get()
        self.assertContains(self.client.get(f"{url}{order.pk}/change/"), self.p.name)
        selection = {"_selected_action": [order.pk]}
        self.client.post(url, selection | {"action": "set_confirmed"})
        order.refresh_from_db()
        self.assertEqual(order.status, "confirmed")
        csv = self.client.post(url, selection | {"action": "export"})
        self.assertIn(ref, csv.content.decode())

    def test_admin_image_reencoding(self):
        form_type = modelform_factory(ProductImage, fields=["product", "image"])
        raw = BytesIO()
        Image.new("RGB", (60, 60)).save(raw, "PNG")
        file = SimpleUploadedFile("photo.png", raw.getvalue(), "image/png")
        with TemporaryDirectory() as folder, self.settings(MEDIA_ROOT=folder):
            form = form_type({"product": self.p.pk}, {"image": file})
            self.assertTrue(form.is_valid(), form.errors)
            image = form.save().image
            self.assertTrue(image.name.endswith(".webp"))
            with Image.open(image.path) as result:
                self.assertEqual(result.format, "WEBP")
