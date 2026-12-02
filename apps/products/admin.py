from django.contrib import admin

from apps.products.models import (
    B2BStockTransfer, B2BStockTransferItem, Category, CatalogSection, Inventory,
    InventoryMovement, Product, StockTransfer, MasterProduct, InventorySerialItem,
)


@admin.register(CatalogSection)
class CatalogSectionAdmin(admin.ModelAdmin):
    """Which shelf of the catalogue a curator is allowed to fill.

    The empty ones are the hiring targets: a section with no rows is a vertical
    whose shops still fall back to the whole catalogue in the picker.
    """

    list_display = ('name_sw', 'name', 'key', 'products_in_section', 'is_active', 'sort_order')
    search_fields = ('name', 'name_sw', 'key')
    readonly_fields = ('created_at', 'updated_at')
    ordering = ('sort_order', 'name')

    @admin.display(description='catalogue rows')
    def products_in_section(self, obj):
        return obj.products.count()


@admin.register(MasterProduct)
class MasterProductAdmin(admin.ModelAdmin):
    """Platform catalogue curation — the only merchant-neutral data in the app.

    Phase 1 has no merchant-facing write path for these rows, so this is where
    the catalogue gets built and corrected; ``is_active`` is the kill switch the
    picker respects.
    """

    list_display = ('name', 'brand', 'category_name', 'section', 'niche', 'barcode',
                    'requires_imei', 'is_verified', 'is_active', 'created_at')
    list_filter = ('section', 'niche', 'category_name', 'requires_imei', 'is_verified', 'is_active')
    search_fields = ('name', 'brand', 'barcode', 'category_name')
    list_select_related = ('section',)
    readonly_fields = ('created_at', 'updated_at')
    ordering = ('name',)


@admin.register(InventorySerialItem)
class InventorySerialItemAdmin(admin.ModelAdmin):
    list_display = ('imei_number', 'serial_number', 'product', 'shop', 'branch', 'status',
                    'sale_item', 'created_at')
    list_filter = ('status', 'shop', 'branch')
    search_fields = ('imei_number', 'serial_number', 'product__name', 'shop__name')
    # sale_item is searched by uuid, so it stays a raw id rather than a picker.
    raw_id_fields = ('shop', 'product', 'branch', 'sale_item')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'shop', 'created_at')
    search_fields = ('name', 'shop__name')
    raw_id_fields = ('shop',)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('name', 'shop', 'sku', 'status', 'buying_price', 'selling_price', 'is_active', 'created_at')
    list_filter = ('status', 'is_active', 'condition', 'shop')
    search_fields = ('name', 'sku', 'barcode', 'shop__name')
    raw_id_fields = ('shop', 'category', 'branch')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(Inventory)
class InventoryAdmin(admin.ModelAdmin):
    list_display = ('product', 'branch', 'quantity', 'allocated_qty', 'low_stock_threshold')
    search_fields = ('product__name', 'branch__name')
    raw_id_fields = ('product', 'branch')
    list_filter = ('branch',)


@admin.register(InventoryMovement)
class InventoryMovementAdmin(admin.ModelAdmin):
    list_display = ('product', 'branch', 'movement_type', 'quantity_changed', 'previous_qty', 'new_qty', 'created_at')
    list_filter = ('movement_type', 'branch')
    search_fields = ('product__name', 'reason')
    raw_id_fields = ('product', 'branch', 'user')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(StockTransfer)
class StockTransferAdmin(admin.ModelAdmin):
    list_display = ('shop', 'from_branch', 'to_branch', 'product', 'quantity', 'status', 'created_at')
    list_filter = ('status',)
    search_fields = ('shop__name', 'product__name')
    raw_id_fields = ('shop', 'from_branch', 'to_branch', 'product', 'created_by')


class B2BStockTransferItemInline(admin.TabularInline):
    model = B2BStockTransferItem
    extra = 0
    raw_id_fields = ('product', 'received_product')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(B2BStockTransfer)
class B2BStockTransferAdmin(admin.ModelAdmin):
    list_display = ('from_shop', 'to_shop', 'status', 'reference', 'completed_at', 'created_at')
    list_filter = ('status', 'from_shop', 'to_shop')
    search_fields = ('from_shop__name', 'to_shop__name', 'reference')
    raw_id_fields = ('from_shop', 'to_shop', 'from_branch', 'to_branch', 'created_by', 'completed_by')
    inlines = (B2BStockTransferItemInline,)
    readonly_fields = ('created_at', 'updated_at')
