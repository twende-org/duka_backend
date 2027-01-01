from django import forms
from django.contrib import admin

from apps.products.models import (
    B2BStockTransfer, B2BStockTransferItem, Brand, Category, CatalogCategory, CatalogSection,
    FitmentTarget, Inventory, InventoryMovement, MasterProductCompatibility, Product, StockTransfer,
    MasterProduct, InventorySerialItem,
)
# pyrefly: ignore [missing-import]
from apps.products.services import catalog_code_clashes, catalog_name_clash, catalog_variant_clash
# pyrefly: ignore [missing-import]
from apps.products.catalog_fields import (
    clean_variant_options, code_entries_for, coerce_answers, fields_of, variant_advice,
    variant_answers, variant_lists,
)


@admin.register(CatalogSection)
class CatalogSectionAdmin(admin.ModelAdmin):
    """Which shelf of the catalogue a curator is allowed to fill.

    The empty ones are the hiring targets: a section with no rows is a vertical
    whose shops still fall back to the whole catalogue in the picker.
    """

    list_display = ('name', 'name_sw', 'key', 'products_in_section', 'categories_in_section',
                    'is_active', 'sort_order')
    search_fields = ('name', 'name_sw', 'key')
    readonly_fields = ('created_at', 'updated_at')
    ordering = ('sort_order', 'name')

    @admin.display(description='catalogue rows')
    def products_in_section(self, obj):
        return obj.products.count()

    @admin.display(description='allowed words')
    def categories_in_section(self, obj):
        return obj.categories.count()


@admin.register(CatalogCategory)
class CatalogCategoryAdmin(admin.ModelAdmin):
    """The words a curator is allowed to use, held per section.

    A name here is what a merchant's own shelf is later created from, so this is
    the list that decides whether a vertical has one "Smartphones" pill or three.
    """

    list_display = ('name_sw', 'name', 'section', 'products_using', 'is_active', 'sort_order')
    list_filter = ('section', 'is_active')
    search_fields = ('name', 'name_sw', 'section__name')
    readonly_fields = ('created_at', 'updated_at')
    ordering = ('section', 'sort_order', 'name')

    @admin.display(description='catalogue rows')
    def products_using(self, obj):
        return MasterProduct.objects.filter(section=obj.section, category_name__iexact=obj.name).count()


@admin.register(FitmentTarget)
class FitmentTargetAdmin(admin.ModelAdmin):
    """The tree a product is said to fit: make, then model, then engine.

    The parent and section filters are the whole point of this page: a curator correcting a lane's
    fits works one branch at a time, and a flat list of every target in the country turns a merge
    into a scroll. ``name_key`` is read-only because it is the fold, not a second name — the row is
    renamed by editing ``name``, which rewrites the key with it.
    """

    list_display = ('name', 'path', 'section', 'target_type', 'products_fitted', 'children_count',
                    'is_active', 'sort_order')
    list_filter = ('section', 'parent', 'target_type', 'is_active')
    search_fields = ('name', 'name_key')
    readonly_fields = ('name_key', 'created_at', 'updated_at')
    ordering = ('section', 'sort_order', 'name')

    @admin.display(description='under', ordering='parent__name')
    def path(self, obj):
        """Who this row hangs under, so "GL" reads as "Toyota GL" rather than a floating code."""
        return obj.parent.name if obj.parent_id else '— top of tree —'

    @admin.display(description='products fitted')
    def products_fitted(self, obj):
        return obj.compatible_products.count()

    @admin.display(description='below it')
    def children_count(self, obj):
        return obj.children.count()


@admin.register(MasterProductCompatibility)
class MasterProductCompatibilityAdmin(admin.ModelAdmin):
    """Every claim that a product fits a thing, with the note that qualifies it.

    Read as a worklist rather than a log: filtering to unverified rows is how a lead spends an hour
    confirming a lane's fits, and the same filter with ``is_verified`` false and one target chosen is
    the list of what that bike still has nobody standing behind.
    """

    list_display = ('master_product', 'fitment_target', 'fit_note', 'is_verified', 'created_at')
    list_filter = ('is_verified', 'fitment_target__section', 'fitment_target__target_type')
    search_fields = ('master_product__name', 'master_product__brand', 'fitment_target__name',
                     'fit_note')
    readonly_fields = ('created_at', 'updated_at')
    list_select_related = ('master_product', 'fitment_target')
    ordering = ('-created_at',)


@admin.register(Brand)
class BrandAdmin(admin.ModelAdmin):
    """Each maker the catalogue files under, once.

    The count is the reason this page exists: a maker holding two rows shows two numbers that are
    both wrong, and the one a curator acts on is whichever row the last typist happened to hit.
    ``brand_type`` is set by hand here — nothing may guess whether a box is genuine.
    """

    list_display = ('name', 'brand_type', 'products_filed', 'spellings_filed', 'is_active', 'created_at')
    list_filter = ('brand_type', 'is_active')
    search_fields = ('name', 'name_key')
    readonly_fields = ('name_key', 'created_at', 'updated_at')
    ordering = ('name',)

    @admin.display(description='catalogue rows')
    def products_filed(self, obj):
        return obj.master_products.count()

    @admin.display(description='spellings it answers for')
    def spellings_filed(self, obj):
        # More than one is the folding doing its job on rows the typists spelled differently; a
        # number climbing past that is the free-text column still drifting onto a new spelling.
        return obj.master_products.values('brand').distinct().count()


class MasterProductAdminForm(forms.ModelForm):
    """One dropdown does the filing: category, section and lane all follow it.

    ``category_name`` reaches a merchant's shop as a real ``Category`` row when
    their staff tap a catalogue item in, and ``niche`` is what the picker filters
    on — so free text here multiplies shelves, and a lane that disagrees with the
    section hides a row from the very shops it was typed for. Neither is left
    editable: the row is linked to the word picked, and the columns are written from
    that link every time the row saves.
    """

    catalog_category = forms.ChoiceField(
        label='Category (chagua kutoka orodha)', choices=(),
        help_text='Pick from the list. A new word needs its own entry under Catalogue categories first.',
    )
    # Typed as a comma run because that is how a person says it — "20L, 30L, 50L" — and the
    # raw JSON textarea a ``fields = '__all__'`` form builds for these two columns is how a
    # row ends up holding ``"30L"`` where the picker expects ``{"value": "30L"}``. Declaring
    # them under their own names replaces that textarea and keeps them writable.
    size_options = forms.CharField(
        label='Sizes this comes in (saizi)', required=False,
        help_text='One row per product, not one per size: 20L, 30L, 50L. A shop taps in only the ones it stocks.',
    )
    colour_options = forms.CharField(
        label='Colours this comes in (rangi)', required=False,
        help_text='e.g. nyekundu, buluu. Leave blank when the product does not come in colours.',
    )

    class Meta:
        model = MasterProduct
        fields = '__all__'
        # The review queue's own columns: a form that could set them would let an
        # admin page publish a row without writing who did it. A row filed here
        # still takes the model's ``approved`` default, exactly as before.
        exclude = ('review_status', 'submitted_by', 'submitted_by_email', 'submitted_at',
                   'published_by', 'published_by_email', 'published_at')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        categories = (
            CatalogCategory.objects.select_related('section').filter(is_active=True)
            .order_by('section__sort_order', 'sort_order', 'name')
        )
        grouped = {}
        for category in categories:
            grouped.setdefault(str(category.section_id), []).append((str(category.pk), category.label()))
        self.fields['catalog_category'].choices = [('', '— pick a category —')] + [
            (str(section), grouped[str(section.pk)])
            for section in CatalogSection.objects.filter(is_active=True)
            if str(section.pk) in grouped
        ]
        for field in ('category', 'category_name', 'section', 'niche'):
            self.fields[field].required = False
            self.fields[field].widget = forms.HiddenInput()

        # ``model_to_dict`` would hand the JSON column to a text box as a Python repr, so
        # the row's own sizes go back the way a person typed them.
        sizes, colours = variant_lists(self.instance)
        self.initial['size_options'] = ', '.join(option['value'] for option in sizes)
        self.initial['colour_options'] = ', '.join(option['value'] for option in colours)

        if self.instance.pk:
            match = self._matching_category(categories)
            if match:
                self.initial['catalog_category'] = str(match.pk)

    def _matching_category(self, categories):
        row = self.instance
        pool = categories
        if row.section_id:
            scoped = [c for c in pool if c.section_id == row.section_id]
            pool = scoped or pool
        return next((c for c in pool if c.name.lower() == (row.category_name or '').lower()), None)

    def clean(self):
        cleaned = super().clean()
        pk = cleaned.get('catalog_category')
        if not pk:
            return cleaned
        category = CatalogCategory.objects.select_related('section').filter(pk=pk).first()
        if category is None:
            self.add_error('catalog_category', 'That category is no longer listed — pick one from the menu.')
            return cleaned
        cleaned['category'] = category
        cleaned['category_name'] = category.name
        cleaned['section'] = category.section
        cleaned['niche'] = category.section.key

        # Tidy on the way in, the same way the curator API does: a row stored as
        # "Sunco  5L" is the one case the exact-name prefilter below can miss, and
        # collapsing the spaces here means it cannot be filed twice later.
        for field in ('name', 'brand'):
            if cleaned.get(field):
                cleaned[field] = ' '.join(str(cleaned[field]).split())

        # Same reasoning as the answers shaping: a row filed from here is still the row a
        # thousand shops tap in, so it cannot be allowed to hold a spelling the till has
        # no filter for.
        if 'attributes' in cleaned:
            cleaned['attributes'] = coerce_answers(
                fields_of(category), cleaned.get('attributes') or {})
        for column in ('size_options', 'colour_options'):
            if column in cleaned:
                cleaned[column] = clean_variant_options(cleaned[column])

        name = (cleaned.get('name') or '').strip()
        if name:
            clash = catalog_name_clash(name, cleaned.get('brand') or '', exclude=self.instance)
            if clash is not None:
                # The sizes this very filing offers, so the message can point at the row it
                # clashed with instead of telling the typist to invent a second name.
                values = variant_answers(cleaned.get('attributes'))
                for column in ('size_options', 'colour_options'):
                    values += [option['value'] for option in cleaned.get(column) or []]
                hint = variant_advice(clash, values)
                self.add_error('name', (
                    f'"{str(clash).strip()}" is already in the catalogue as {clash.review_status}. '
                    'Edit that row instead of adding a second one.'
                    + (f' {hint}' if hint else '')
                ))
            else:
                # "Ndoo 50L" beside a row "Ndoo" stocked in 20L and 30L: the names differ, so the
                # guard above is blind to it and the family splits in every shop's picker.
                variant = catalog_variant_clash(name, cleaned.get('brand') or '', exclude=self.instance)
                if variant:
                    self.add_error('name', variant)
        entries = code_entries_for(cleaned.get('barcode'), cleaned.get('size_options'),
                                   cleaned.get('colour_options'))
        for code, scope, option, other, held in catalog_code_clashes(entries, exclude=self.instance):
            column = {'size': 'size_options', 'colour': 'colour_options'}.get(
                scope, 'barcode')
            named = 'That code' if scope == 'row' else f'The code on "{option}"'
            rival = (f'already on "{str(other).strip()}" as "{held}"' if held else
                     f'already filed under "{str(other).strip()}"')
            self.add_error(column if column in cleaned else 'barcode',
                           f'{named} is {rival}. Edit that row instead.')
        return cleaned


@admin.register(MasterProduct)
class MasterProductAdmin(admin.ModelAdmin):
    """Platform catalogue curation — the only merchant-neutral data in the app.

    ``is_active`` stays the kill switch the picker respects, and an admin row is
    filed ``approved`` like every row typed here before the review queue existed.
    The review and attribution columns are read-only on purpose: publishing is the
    curation API's decision, where it writes a ``CatalogEdit`` naming who did it.
    Django's own admin log covers an edit made here.
    """

    form = MasterProductAdminForm
    list_display = ('name', 'brand', 'category_name', 'section', 'niche', 'barcode',
                    'requires_imei', 'is_verified', 'review_status', 'is_active', 'created_at')
    list_filter = ('section', 'niche', 'category_name', 'requires_imei', 'is_verified',
                   'is_active', 'review_status')
    search_fields = ('name', 'brand', 'barcode', 'category_name')
    list_select_related = ('section',)
    readonly_fields = ('created_at', 'updated_at', 'review_status', 'submitted_by',
                       'submitted_by_email', 'submitted_at', 'published_by',
                       'published_by_email', 'published_at')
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
