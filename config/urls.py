from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path

from store import views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/settings/", views.settings),
    path("api/categories/", views.Categories.as_view()),
    path("api/products/", views.Products.as_view()),
    path("api/products/<slug:slug>/", views.ProductDetail.as_view()),
    path("api/checkout/", views.checkout),
    path("api/orders/", views.Orders.as_view()),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
