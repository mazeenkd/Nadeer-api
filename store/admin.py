import csv

from django.contrib import admin
from django.http import HttpResponse
from django.utils.html import format_html

from .models import Category, Order, OrderItem, Product, ProductImage, ProductVariant, SiteSettings

admin.site.site_header = "NADEER | نضير"
admin.site.site_title = "NADEER"


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "is_active")
    list_editable = ("is_active",)


class ImageInline(admin.TabularInline):
    model = ProductImage
    extra = 1


class VariantInline(admin.TabularInline):
    model = ProductVariant
    extra = 1


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "price", "is_active", "is_featured", "is_demo")
    list_editable = ("price", "is_active", "is_featured")
    list_filter = ("category", "is_active", "is_featured", "is_demo")
    search_fields = ("name", "slug", "variants__sku")
    inlines = [ImageInline, VariantInline]


class OrderInline(admin.TabularInline):
    model = OrderItem
    can_delete = False
    extra = 0
    fields = readonly_fields = ("product_name", "color", "size", "quantity", "unit_price", "total_price")

    def has_add_permission(self, request, obj=None):
        return False


def status_action(status):
    def update(modeladmin, request, queryset):
        updated = queryset.update(status=status)
        modeladmin.message_user(request, f"{updated} commande(s) • {status.label}")

    update.__name__ = f"set_{status.value}"
    update.short_description = "Statut → " + status.label
    update.allowed_permissions = ["change"]
    return update


def safe_cell(value):
    text = str(value)
    if text.lstrip().startswith(("=", "-", "+", "@")) or text.startswith(("0", "\t", "\r", "\n")):
        return "'" + text
    return text


@admin.action(description="Exporter les commandes (CSV)", permissions=["view"])
def export(modeladmin, request, queryset):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="nadeer.csv"'
    response["Cache-Control"] = "private, no-store"
    response.write("\ufeff")
    writer = csv.writer(response, delimiter=";", quoting=csv.QUOTE_ALL)
    writer.writerow(["Référence", "Date", "Client", "Téléphone", "Wilaya", "Commune", "Adresse",
                     "Notes", "Statut", "Articles", "Code promo", "Remise", "Mode de livraison", "Livraison", "Total DZD"])
    for order in queryset.prefetch_related("items"):
        items = ", ".join(f"{i.product_name} {i.color} {i.size} ×{i.quantity}" for i in order.items.all())
        writer.writerow(map(safe_cell, [order.reference, order.created_at.isoformat(), order.full_name,
            order.phone, order.wilaya, order.municipality, order.address, order.notes,
            order.get_status_display(), items, order.promo_code, order.discount, order.get_delivery_method_display(), order.delivery_fee, order.total]))
    return response


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("reference", "full_name", "phone", "contact", "wilaya", "total", "status", "created_at")
    list_filter = ("delivery_method", "created_at", "status", "wilaya")
    search_fields = ("reference", "phone")
    ordering = ("-created_at",)
    inlines = [OrderInline]
    exclude = ("fingerprint", "request_key")
    readonly_fields = ("reference", "created_at", "full_name", "phone", "contact", "wilaya",
                       "municipality", "address", "delivery_method", "notes", "subtotal", "delivery_fee", "total")
    actions = [export] + [status_action(s) for s in Order.Status]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Contact")
    def contact(self, obj):
        return format_html('<a href="https://wa.me/213{}" target="_blank" rel="noopener noreferrer">WhatsApp</a>',
                           obj.phone[1:])


@admin.register(SiteSettings)
class SettingsAdmin(admin.ModelAdmin):
    exclude = ("delivery_fee",)

    def has_add_permission(self, request):
        return not SiteSettings.objects.exists() and super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False
