from rest_framework import serializers
from apps.products.models import (
    Product, Category, MerchantCategory, Inventory, InventoryMovement, StockTransfer,
    CatalogCategory, MasterProduct, InventorySerialItem,
)
from apps.shops.models import Shop, Branch
# pyrefly: ignore [missing-import]
from apps.core.catalog_policy import can_write_section
# pyrefly: ignore [missing-import]
from apps.products.services import (
    catalog_code_clashes, catalog_name_clash, catalog_variant_clash,
)
from apps.products.catalog_fields import (
    clean_variant_options, coerce_answers, code_entries_for, fields_of, variant_advice,
    variant_answers, variant_lists,
)
from apps.core.legacy import LegacyPrimaryKeyRelatedField, app_id
# pyrefly: ignore [missing-import]
from apps.products.selectors import (
    maker_summary, product_fit_lines, product_fit_payload, variant_line_id,
)
from django.contrib.auth import get_user_model
from django.utils.text import slugify

User = get_user_model()


class BlankableDateField(serializers.DateField):
    """Accepts "" the way Firestore did: the product form posts an empty date."""

    def validate_empty_values(self, data):
        if data == '' and not self.read_only:
            return (True, None)
        return super().validate_empty_values(data)


class CategorySerializer(serializers.ModelSerializer):
    shopId = LegacyPrimaryKeyRelatedField(source='shop', queryset=Shop.objects.all(), required=False)
    legacyId = serializers.CharField(source='legacy_id', read_only=True)
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)
    updatedAt = serializers.DateTimeField(source='updated_at', read_only=True)

    class Meta:
        model = Category
        fields = '__all__'
        read_only_fields = ('id', 'created_at', 'updated_at')
        extra_kwargs = {'shop': {'required': False}}
        # ``shopId`` and the auto-generated ``shop`` field map to the same
        # source, which breaks DRF's unique-together validator; the (shop, name)
        # rule is enforced in validate() instead.
        validators = []

    def validate(self, attrs):
        if self.instance is None and 'shop' not in attrs:
            raise serializers.ValidationError({'shopId': 'This field is required.'})
        shop = attrs.get('shop', getattr(self.instance, 'shop', None))
        name = attrs.get('name', getattr(self.instance, 'name', None))
        if shop and name:
            clash = Category.objects.filter(shop=shop, name__iexact=name)
            if self.instance is not None:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise serializers.ValidationError(
                    {'name': 'A category with this name already exists for this shop.'})
        return attrs


class MerchantCategorySerializer(serializers.ModelSerializer):
    shopId = LegacyPrimaryKeyRelatedField(source='shop', queryset=Shop.objects.all())
    parentId = LegacyPrimaryKeyRelatedField(
        source='parent', queryset=MerchantCategory.objects.all(), required=False, allow_null=True
    )
    sortOrder = serializers.IntegerField(source='sort_order', required=False)
    legacyId = serializers.CharField(source='legacy_id', read_only=True)
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)
    updatedAt = serializers.DateTimeField(source='updated_at', read_only=True)

    class Meta:
        model = MerchantCategory
        fields = '__all__'
        read_only_fields = ('id', 'created_at', 'updated_at')
        extra_kwargs = {'shop': {'required': False}}
        # ``parentId``/``parent`` and ``shopId``/``shop`` each map to one model
        # field, which breaks DRF's constraint-derived UniqueTogetherValidator;
        # the (shop, parent, name) rule is enforced in validate() instead.
        validators = []

    def validate(self, attrs):
        if self.instance is None:
            if 'shop' not in attrs:
                raise serializers.ValidationError({'shopId': 'This field is required.'})
            if not attrs.get('slug'):
                name = attrs.get('name') or 'category'
                attrs['slug'] = slugify(name)[:255] or 'category'

        shop = attrs.get('shop', getattr(self.instance, 'shop', None))
        name = attrs.get('name', getattr(self.instance, 'name', None))
        parent = attrs.get('parent', getattr(self.instance, 'parent', None))
        if shop and name:
            clash = MerchantCategory.objects.filter(shop=shop, parent=parent, name__iexact=name)
            if self.instance is not None:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise serializers.ValidationError(
                    {'name': 'A category with this name already exists at this level of the tree.'})

        # Max 3 levels; also rejects a parent that points back into this node's
        # own subtree (self-parenting and cycles) when moving a category.
        node, seen = parent, set()
        for _ in range(5):
            if node is None:
                break
            if self.instance is not None and node.pk == self.instance.pk:
                raise serializers.ValidationError(
                    {'parentId': 'A category cannot be nested inside itself or its own children.'})
            if node.pk in seen:
                break
            seen.add(node.pk)
            node = node.parent
        if len(seen) >= 3:
            raise serializers.ValidationError(
                {'parentId': 'Categories can only be nested 3 levels deep.'})
        return attrs


class ProductSerializer(serializers.ModelSerializer):
    # camelCase aliases accept the frontend payload and mirror it back in responses;
    # snake_case keys stay writable/readable for internal callers (lossless parity).
    shopId = LegacyPrimaryKeyRelatedField(source='shop', queryset=Shop.objects.all(), required=False)
    categoryId = LegacyPrimaryKeyRelatedField(source='category', queryset=Category.objects.all(), required=False, allow_null=True)
    branchId = LegacyPrimaryKeyRelatedField(source='branch', queryset=Branch.objects.all(), required=False, allow_null=True)
    # Read-only display name: the app shows product.category as text, while the
    # writable relation travels as categoryId.
    category = serializers.SerializerMethodField()
    categories = serializers.JSONField(source='marketplace_categories', required=False, allow_null=True)
    marketplaceCategoryId = serializers.CharField(source='marketplace_category_id', required=False, allow_blank=True, allow_null=True)
    merchantCategoryId = serializers.CharField(source='merchant_category_id', required=False, allow_blank=True, allow_null=True)
    buyingPrice = serializers.DecimalField(source='buying_price', max_digits=12, decimal_places=2, required=False)
    sellingPrice = serializers.DecimalField(source='selling_price', max_digits=12, decimal_places=2, required=False)
    wholesalePrice = serializers.DecimalField(source='wholesale_price', max_digits=12, decimal_places=2, required=False)
    taxRate = serializers.DecimalField(source='tax_rate', max_digits=5, decimal_places=2, required=False)
    imageUrl = serializers.CharField(source='image_url', required=False, allow_blank=True, allow_null=True)
    imageUrls = serializers.JSONField(source='image_urls', required=False, allow_null=True)
    expiryDate = BlankableDateField(source='expiry_date', required=False, allow_null=True)
    storeLocation = serializers.CharField(source='store_location', required=False, allow_blank=True, allow_null=True)
    reviewCount = serializers.IntegerField(source='review_count', required=False)
    publishToFacebook = serializers.BooleanField(source='publish_to_facebook', required=False)
    publishToDirectory = serializers.BooleanField(source='publish_to_directory', required=False)
    publishToDeliveryApp = serializers.BooleanField(source='publish_to_delivery_app', required=False)
    sourceProductId = serializers.CharField(source='source_product_id', required=False, allow_blank=True, allow_null=True)
    supplierShopId = serializers.CharField(source='supplier_shop_id', required=False, allow_blank=True, allow_null=True)
    # Catalog link is written by the tap-to-add service only. Read-only here so a
    # generic product PATCH — which any shop role can send — cannot repoint or
    # unpoint a shop row behind the catalogue's back.
    masterProduct = LegacyPrimaryKeyRelatedField(source='master_product', read_only=True)
    # The same link under the name the app's own catalogue calls use, and the one variant of that row
    # this shelf is stocked at. Both read-only and both derived: the tap writes the link, ``Product.save``
    # writes the size and colour the variant is matched on, and nothing a merchant can send here may
    # repoint either — a product form that could choose a catalogue variant could un-file one.
    masterProductId = LegacyPrimaryKeyRelatedField(source='master_product', read_only=True)
    masterVariantId = serializers.SerializerMethodField()
    # What the catalogue says the shelf on this row fits, in the picker's own shape. Read-only and
    # derived for the same reason ``masterProductId`` is: a merchant files fits on the shared row, never
    # on their own stock line. It is carried on the product read so the till can answer "what have I got
    # for a Boxer" from the list it already fetched — the fits arrive prefetched per page, so a shelf
    # that came from no catalogue row costs nothing.
    fitments = serializers.SerializerMethodField()
    requiresImei = serializers.BooleanField(source='requires_imei', required=False)
    legacyId = serializers.CharField(source='legacy_id', read_only=True)
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)
    updatedAt = serializers.DateTimeField(source='updated_at', read_only=True)

    def get_masterVariantId(self, product):
        return variant_line_id(product)

    def get_fitments(self, product):
        return product_fit_lines(product)

    class Meta:
        model = Product
        fields = '__all__'
        # ``sizeKey``/``colourKey`` are what the shelf rule and the tap read; they are derived from
        # the words on the row by ``Product.save()`` and are read here so a till can be matched,
        # never typed.
        read_only_fields = ('id', 'created_at', 'updated_at', 'size_key', 'colour_key')
        extra_kwargs = {'shop': {'required': False}, 'master_product': {'read_only': True}}
        # ``shopId`` and the generated ``shop`` field both map to ``Product.shop``, which the
        # shelf-line constraint also names, so DRF's constraint-derived validator asserts here. It
        # could not have got the rule right anyway: the constraint only covers rows that are live
        # and linked to a catalogue row, and a plain unique-together check sees neither. The table
        # refuses the twin and ``ProductViewSet.perform_update`` says which line was in the way.
        validators = []

    def get_category(self, obj):
        return obj.category.name if obj.category else None

    def validate(self, attrs):
        if self.instance is None and 'shop' not in attrs:
            raise serializers.ValidationError({'shopId': 'This field is required.'})
        return attrs


class ProductBulkImportSerializer(serializers.Serializer):
    """Excel-import payload: the browser parses the file and posts plain rows.

    Rows carry the export's column keys (``name``/``barcode``/``sku``/
    ``category``/``unit``/``buyingPrice``/``sellingPrice``/``quantity``);
    matching, field updates and the stock ledger happen in
    ``apps.products.services.bulk_import_products``.
    """

    shopId = LegacyPrimaryKeyRelatedField(source='shop', queryset=Shop.objects.all())
    branchId = LegacyPrimaryKeyRelatedField(
        source='branch', queryset=Branch.objects.all(), required=False, allow_null=True
    )
    rows = serializers.ListField(
        child=serializers.DictField(), allow_empty=False, min_length=1, max_length=500
    )


class InventorySerializer(serializers.ModelSerializer):
    # camelCase aliases accept the frontend payload and mirror it back in responses;
    # snake_case keys stay writable/readable for internal callers (lossless parity).
    productId = LegacyPrimaryKeyRelatedField(
        source='product', queryset=Product.objects.filter(is_active=True))
    branchId = LegacyPrimaryKeyRelatedField(source='branch', queryset=Branch.objects.all())
    # The app keys stock rows by shop + product; the row itself only links to a branch.
    shopId = serializers.SerializerMethodField()
    minStock = serializers.IntegerField(source='low_stock_threshold', required=False)
    allocatedQty = serializers.IntegerField(source='allocated_qty', required=False)
    lastUpdated = serializers.DateTimeField(source='updated_at', read_only=True)
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)
    updatedAt = serializers.DateTimeField(source='updated_at', read_only=True)

    class Meta:
        model = Inventory
        fields = '__all__'
        read_only_fields = ('id', 'created_at', 'updated_at')
        # ``productId`` shadows ``product`` (same source), which breaks DRF's
        # unique-together validator; the (product, branch) rule lives in the DB.
        validators = []

    def get_shopId(self, obj):
        return app_id(obj.branch.shop)


class InventoryMovementSerializer(serializers.ModelSerializer):
    productId = LegacyPrimaryKeyRelatedField(
        source='product', queryset=Product.objects.filter(is_active=True))
    productName = serializers.CharField(source='product.name', read_only=True)
    branchId = LegacyPrimaryKeyRelatedField(source='branch', queryset=Branch.objects.all())
    shopId = serializers.SerializerMethodField()
    type = serializers.ChoiceField(source='movement_type', choices=InventoryMovement.MOVEMENT_TYPES, required=False)
    quantityChanged = serializers.IntegerField(source='quantity_changed', required=False)
    previousQty = serializers.IntegerField(source='previous_qty', required=False)
    newQty = serializers.IntegerField(source='new_qty', required=False)
    userId = serializers.PrimaryKeyRelatedField(source='user', read_only=True)
    userName = serializers.SerializerMethodField()
    # Firestore movements carried a `date`; the app still reads it for history rows.
    date = serializers.DateTimeField(source='created_at', read_only=True)
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)
    updatedAt = serializers.DateTimeField(source='updated_at', read_only=True)

    class Meta:
        model = InventoryMovement
        fields = '__all__'
        read_only_fields = ('id', 'created_at', 'updated_at')
        extra_kwargs = {'product': {'required': False}, 'branch': {'required': False}}

    def get_shopId(self, obj):
        return app_id(obj.branch.shop)

    def get_userName(self, obj):
        if obj.user:
            return obj.user.get_full_name() or obj.user.username
        return None


class InventoryAdjustmentSerializer(serializers.Serializer):
    """Accepts the app's camelCase adjust payload and the internal snake_case one.

    Ids may be Django UUIDs or Firestore legacy ids; ``branchId`` is optional so
    the app's product-only callers (initial stock, sold-out dialog) keep working.
    """

    product_id = serializers.CharField(required=False)
    productId = serializers.CharField(source='product_id', required=False)
    branch_id = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    branchId = serializers.CharField(source='branch_id', required=False, allow_blank=True, allow_null=True)
    movement_type = serializers.ChoiceField(
        choices=InventoryMovement.MOVEMENT_TYPES, default='adjustment', required=False
    )
    movementType = serializers.ChoiceField(
        source='movement_type', choices=InventoryMovement.MOVEMENT_TYPES, required=False
    )
    quantity = serializers.IntegerField()
    reason = serializers.CharField(required=False, allow_blank=True, max_length=255)

    def validate(self, attrs):
        # ``product_id``/``productId`` are two spellings of one required field.
        if not attrs.get('product_id'):
            raise serializers.ValidationError({'productId': 'This field is required.'})
        return attrs


class StockTransferSerializer(serializers.ModelSerializer):
    shopId = LegacyPrimaryKeyRelatedField(source='shop', queryset=Shop.objects.all(), required=False)
    fromBranchId = LegacyPrimaryKeyRelatedField(source='from_branch', queryset=Branch.objects.all(), required=False)
    toBranchId = LegacyPrimaryKeyRelatedField(source='to_branch', queryset=Branch.objects.all(), required=False)
    productId = LegacyPrimaryKeyRelatedField(
        source='product', queryset=Product.objects.filter(is_active=True), required=False)
    createdBy = serializers.PrimaryKeyRelatedField(
        source='created_by', queryset=User.objects.all(), required=False, allow_null=True
    )
    productName = serializers.CharField(source='product.name', read_only=True)
    createdByName = serializers.SerializerMethodField()
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)
    completedAt = serializers.DateTimeField(source='completed_at', read_only=True)

    class Meta:
        model = StockTransfer
        fields = '__all__'
        read_only_fields = ('id', 'created_at', 'updated_at', 'completed_at')
        extra_kwargs = {
            'shop': {'required': False},
            'from_branch': {'required': False},
            'to_branch': {'required': False},
            'product': {'required': False},
        }

    def validate(self, attrs):
        if self.instance is None:
            pairs = {
                'shopId': 'shop', 'productId': 'product',
                'fromBranchId': 'from_branch', 'toBranchId': 'to_branch',
            }
            missing = {alias: ['This field is required.'] for alias, source in pairs.items() if source not in attrs}
            if missing:
                raise serializers.ValidationError(missing)
        return attrs

    def get_createdByName(self, obj):
        if obj.created_by:
            return obj.created_by.get_full_name() or obj.created_by.username
        return None


class MasterProductSerializer(serializers.ModelSerializer):
    """One shared-catalogue row, as the tap-to-add picker renders it.

    Read-only by design in Phase 1: the catalogue is curated through the Django
    admin and the seeder, never through the merchant API, so no tenant write can
    reach another tenant's picker. ``alreadyAdded`` comes from the selector's
    annotation and reads false when no ``shopId`` was sent.
    """

    categoryName = serializers.CharField(source='category_name', read_only=True)
    imageUrl = serializers.CharField(source='image_url', read_only=True)
    requiresImei = serializers.BooleanField(source='requires_imei', read_only=True)
    defaultWarranty = serializers.CharField(source='default_warranty', read_only=True)
    # The same promise counted in months, so a picker can offer "at least a year" without reading
    # every warranty sentence. Null is common and honest: a sack of cement has no warranty, and the
    # text column still carries whatever wording the row was filed with.
    warrantyMonths = serializers.IntegerField(source='warranty_months', read_only=True)
    isVerified = serializers.BooleanField(source='is_verified', read_only=True)
    isActive = serializers.BooleanField(source='is_active', read_only=True)
    alreadyAdded = serializers.BooleanField(source='already_added', read_only=True)
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)
    updatedAt = serializers.DateTimeField(source='updated_at', read_only=True)
    # Read through the same cleaner the duplicate guards use, so a row that predates
    # variants — or carries a bare NULL in the column — still arrives as a list the
    # picker can map over instead of something each caller has to defend against.
    size_options = serializers.SerializerMethodField()
    colour_options = serializers.SerializerMethodField()
    sizeOptions = serializers.SerializerMethodField()
    colourOptions = serializers.SerializerMethodField()
    # Which of those lists this shop has already tapped, so the picker shows a chip as stocked
    # rather than inviting a second one beside it. Empty without a ``shopId`` on the request.
    addedSizes = serializers.SerializerMethodField()
    addedColours = serializers.SerializerMethodField()
    # Which maker row the free-text ``brand`` folds onto, and what the row is said to fit. Read-only
    # both: a picker may show a merchant that "Sunco" is one filed maker holding 40 rows, and that a
    # brake shoe answers for a bike, but neither is a thing a tap-in can decide. The view loads them
    # for the whole page at once (``prefetch_catalog_refs``), so a page costs no extra query.
    brandRef = serializers.SerializerMethodField()
    fitments = serializers.SerializerMethodField()

    class Meta:
        model = MasterProduct
        fields = '__all__'
        # Nothing on this table is client-writable in Phase 1.
        read_only_fields = (
            'id', 'created_at', 'updated_at', 'name', 'brand', 'brand_ref', 'category_name',
            'niche', 'section', 'barcode', 'image_url', 'default_warranty', 'warranty_months',
            'requires_imei', 'attributes', 'is_verified', 'is_active',
        )

    def get_size_options(self, row):
        return clean_variant_options(row.size_options)

    def get_colour_options(self, row):
        return clean_variant_options(row.colour_options)

    get_sizeOptions = get_size_options
    get_colourOptions = get_colour_options

    def get_addedSizes(self, row):
        return self.context.get('carried', {}).get(str(row.pk), {}).get('sizes', [])

    def get_addedColours(self, row):
        return self.context.get('carried', {}).get(str(row.pk), {}).get('colours', [])

    def get_brandRef(self, row):
        """The filed maker behind this row's brand text, or null while the text names nothing filed.

        Null is the honest answer and it is common: ``brand`` stays free text, so a maker typed after
        the last ``backfill_brands`` run has rows but no link yet. A client that needs the wording
        reads ``brand``, which is what the row was filed with.
        """
        brand = row.brand_ref
        return maker_summary(brand) if brand else None

    def get_fitments(self, row):
        """Every thing this product is said to fit, each labelled with its whole branch.

        ``is_verified`` rides along rather than gating the list: an unconfirmed fit is still the
        answer a shop is being given, and a picker that hid it would read as "no brake shoe for that
        bike" — the failure the fitment table was built to end.
        """
        return [product_fit_payload(fit) for fit in row.fitments.all()]


#: How many details one catalogue row may carry. A word asks for a handful; the rest is
#: the leftovers a photo had on it. Past this, the merchant's own form inherits a wall.
MAX_ATTR_KEYS = 24

#: The longest warranty a row may state in months. A century is not a promise anyone sells in this
#: catalogue — it is the shape a mistake takes: a typist who means "expires 2026" and types the year
#: into a months box. Refusing the number is cheaper than a filter on cover length that counts one
#: handset as older than the shop holding it.
WARRANTY_MONTHS_MAX = 1200


class _WordPickField(serializers.UUIDField):
    """A shelf word sent as its id, and read back as its id.

    The write side is a plain uuid so ``validate()`` stays the one place that explains
    a bad pick — a word that was retired, or one belonging to a vertical this curator
    does not hold — instead of DRF's generic "object does not exist". The read side has
    to unwrap the row the model now hands back, or the field would serialise to the
    word's name and a client round-tripping the object it fetched would file garbage.
    """

    def to_representation(self, value):
        if isinstance(value, CatalogCategory):
            value = value.pk
        return str(value) if value else None


class MasterProductCuratorSerializer(serializers.ModelSerializer):
    """A catalogue row as the curation tab reads and files it.

    Two rules do the protecting here.

    A curator picks a ``category`` id instead of typing a word. That word reaches
    every merchant's shop as a real ``Category`` row when their staff tap a row in,
    so the free-text field — and ``section``/``niche`` with it — is derived from the
    pick, exactly as the Django admin form already does. A client cannot mint a
    second spelling of a shelf.

    ``is_active``, ``review_status`` and ``is_verified`` are not writable. Those are
    the publish decision, and publishing belongs to a lead on someone else's row —
    otherwise the person typing 150 products a day also decides they are true.
    """

    category = _WordPickField(required=False, allow_null=True)
    # The word's own id, so the edit dialog can preselect it: a row filed before the link
    # existed has no ``category`` to read, and a form that cannot show the current pick looks
    # like data loss. ``categoryId`` resolves that from the word's spelling either way.
    categoryId = serializers.SerializerMethodField()
    categoryName = serializers.CharField(source='category_name', read_only=True)
    categorySw = serializers.SerializerMethodField()
    sectionKey = serializers.SerializerMethodField()
    imageUrl = serializers.CharField(source='image_url', required=False, allow_blank=True, allow_null=True)
    defaultWarranty = serializers.CharField(source='default_warranty', required=False, allow_blank=True)
    # The promise counted as a number, beside the sentence rather than replacing it. Writable from the
    # desk because the typist reads it off the carton; blank means "not stated", which is why the column
    # is nullable instead of defaulting to 0 — a zero on a row would be a claim about its cover.
    warrantyMonths = serializers.IntegerField(
        source='warranty_months', required=False, allow_null=True, min_value=0,
        max_value=WARRANTY_MONTHS_MAX,
        error_messages={'invalid': 'Warranty months has to be a whole number of months, or blank.',
                        'max_value': 'That is more than a century of cover. A year typed as 2026 '
                                     'belongs in the warranty text, not in months.'},
    )
    requiresImei = serializers.BooleanField(source='requires_imei', required=False)
    # The sizes and colours this product comes in, so one row stands for the family instead
    # of one row per size. Anything readable arrives as a list: a client sends ``["20L",
    # "30L"]`` or ``[{"value": "30L", "barcode": "618…"}]``, and the spreadsheet cell that
    # says "20L · 30L · 50L" is the same answer as the three chips.
    sizeOptions = serializers.JSONField(source='size_options', required=False, allow_null=True)
    colourOptions = serializers.JSONField(source='colour_options', required=False, allow_null=True)
    isVerified = serializers.BooleanField(source='is_verified', read_only=True)
    isActive = serializers.BooleanField(source='is_active', read_only=True)
    reviewStatus = serializers.CharField(source='review_status', read_only=True)
    submittedByEmail = serializers.CharField(source='submitted_by_email', read_only=True)
    # The id, not only the address: "you cannot approve your own typing" is decided on
    # ``submitted_by``, and an account with no email must still see that rule applied.
    submittedBy = serializers.CharField(source='submitted_by', read_only=True)
    submittedAt = serializers.DateTimeField(source='submitted_at', read_only=True)
    publishedByEmail = serializers.CharField(source='published_by_email', read_only=True)
    publishedAt = serializers.DateTimeField(source='published_at', read_only=True)
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)
    updatedAt = serializers.DateTimeField(source='updated_at', read_only=True)
    # The desk's two vocabulary answers, read the same way the merchant picker reads them: which filed
    # maker this row's brand text folds onto, and every thing it is said to fit. Both are read-only
    # *here* because neither is a column the form saves. The view links the maker after the row is
    # written — a fold onto a filed ``Brand``, or a desk ask when nothing matches — and applies the
    # picked fits to their own table, so a client cannot point a row at a vocabulary row by id guess.
    brandRef = serializers.SerializerMethodField()
    fitments = serializers.SerializerMethodField()

    class Meta:
        model = MasterProduct
        fields = (
            'id', 'name', 'brand', 'category', 'categoryId', 'categoryName', 'categorySw', 'section',
            'sectionKey', 'niche', 'barcode', 'imageUrl', 'defaultWarranty', 'warrantyMonths',
            'requiresImei',
            'attributes', 'sizeOptions', 'colourOptions', 'isVerified', 'isActive', 'reviewStatus',
            'submittedByEmail', 'submittedBy',
            'submittedAt', 'publishedByEmail', 'publishedAt', 'createdAt', 'updatedAt',
            'brandRef', 'fitments',
        )
        read_only_fields = ('id', 'section', 'niche', 'is_verified', 'is_active', 'review_status')

    def get_brandRef(self, row):
        brand = row.brand_ref
        return maker_summary(brand) if brand else None

    def get_fitments(self, row):
        return [product_fit_payload(fit) for fit in row.fitments.all()]

    def get_categoryId(self, obj):
        listed = self._listed(obj)
        return str(listed['pk']) if listed else ''

    def get_categorySw(self, obj):
        listed = self._listed(obj)
        return listed['name_sw'] if listed else ''

    def get_sectionKey(self, obj):
        return obj.section.key if obj.section else obj.niche

    def _words(self):
        """Every listed word, indexed once per response instead of once per row.

        A 50-row page would otherwise run a query for each row's label, and the
        whole list is a hundred-odd rows that the section dropdown loads anyway.
        """
        if getattr(self, '_word_index', None) is None:
            by_section, by_key, by_pk = {}, {}, {}
            rows = CatalogCategory.objects.filter(is_active=True).values(
                'pk', 'name', 'name_sw', 'section_id', 'section__key')
            for row in rows:
                name = row['name'].strip().lower()
                by_section[(row['section_id'], name)] = row
                by_key.setdefault((row['section__key'], name), row)
                by_pk[row['pk']] = row
            self._word_index = (by_section, by_key, by_pk)
        return self._word_index

    def _listed(self, obj):
        """The word a row belongs to, read from its link and falling back to its text.

        The link is the answer a rename cannot break: a lead who retitles "Sugar & Salt"
        to "Munyu na Sukari" leaves every row filed under it holding the old spelling
        until that row is next saved, so text alone would drop the shelf out of the edit
        dialog. Rows typed before the link existed still resolve the old way.
        """
        by_section, by_key, by_pk = self._words()
        if obj.category_id and obj.category_id in by_pk:
            return by_pk[obj.category_id]
        if not obj.category_name:
            return None
        name = obj.category_name.strip().lower()
        if obj.section_id:
            return by_section.get((obj.section_id, name)) or by_key.get((obj.niche, name))
        return by_key.get((obj.niche, name))

    def validate_attributes(self, value):
        """Keep one row's details usable by the thousand shops that will inherit them.

        ``attributes`` is copied verbatim onto a merchant's own product row when they tap
        the catalogue row in, so a key typed as "Internal Storage" here becomes the name
        of that fact everywhere. Bounded, blank-free, scalar-only — and an empty value is
        dropped rather than stored, because ``{"ram": ""}`` reads as a real answer later.
        """
        if value in (None, ''):
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError('Send the details as key and value pairs.')
        out = {}
        for key, raw in value.items():
            if not isinstance(key, str):
                continue
            name = ' '.join(key.split())[:40]
            if not name or isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
                continue
            text = ' '.join(str(raw).split())[:200]
            if not text:
                continue
            if name.lower() in {held.lower() for held in out}:
                continue
            out[name] = text
            if len(out) >= MAX_ATTR_KEYS:
                break
        return out

    def validate_sizeOptions(self, value):
        return clean_variant_options(value)

    def validate_colourOptions(self, value):
        return clean_variant_options(value)

    def validate_name(self, value):
        name = ' '.join(str(value or '').split())
        if not name:
            raise serializers.ValidationError('A product needs a name.')
        return name

    def validate_brand(self, value):
        return ' '.join(str(value or '').split())

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = self.instance
        pick = attrs.pop('category', None)
        listed = None
        if pick is None:
            # An edit that leaves the category alone keeps the row in its own
            # vertical; a new row has no vertical until a word is picked.
            if instance is None or not instance.category_name:
                raise serializers.ValidationError({
                    'category': 'Pick a category from the list — the shelf a merchant '
                                'taps into is built from that word.'
                })
        else:
            listed = CatalogCategory.objects.select_related('section').filter(
                pk=pick, is_active=True,
            ).first()
            if listed is None:
                raise serializers.ValidationError({
                    'category': 'That category is no longer listed. Ask a catalogue lead '
                                'to add the word, then pick it.'
                })
            if instance is not None and instance.section_id and instance.section_id != listed.section_id:
                raise serializers.ValidationError({
                    'category': f'That word belongs to "{listed.section.name}", but this row '
                                f'sits in "{instance.section.name}". File it there instead.'
                })
            request = self.context.get('request')
            if request is not None and not can_write_section(request.user, listed.section.key):
                # The vertical ceiling, enforced on the pick rather than on a form
                # field the tab hides: a phones curator cannot reach the grocery
                # shelf by posting a grocery word it never showed them.
                raise serializers.ValidationError({
                    'category': f'"{listed.name}" belongs to "{listed.section.name}", '
                                'which is not one of your verticals.',
                })
            # Not the three columns the desk used to write by hand: the row's own ``save()``
            # copies the word's spelling, vertical and key onto them. One place states it, so no
            # door can leave a text copy that disagrees with the word it points at.
            attrs['category'] = listed
        # Only an answer the caller actually sent gets shaped. A PATCH that renames a row
        # without resending its details would otherwise hand back an empty dict and wipe the
        # shelf's own answers — the one edit a typist makes most often.
        answers = attrs.get('attributes')
        if isinstance(answers, dict) and answers:
            attrs['attributes'] = coerce_answers(
                fields_of(self._word_behind(attrs, instance, listed)), answers)
        self._reject_duplicate(attrs, instance)
        return attrs

    def _word_behind(self, attrs, instance, listed):
        """The shelf word whose details list the answers are being filed against.

        A re-edit that leaves the pick alone still owes the same shaping, or the row ends
        up half-canonical: filed "used" last month, "Mitumba" again today.
        """
        if listed is not None:
            return listed
        name = (attrs.get('category_name') or getattr(instance, 'category_name', '') or '')
        section_id = attrs.get('section_id') or getattr(instance, 'section_id', None)
        if not name:
            return None
        return CatalogCategory.objects.filter(
            section_id=section_id, name__iexact=name.strip(), is_active=True).first()

    def _reject_duplicate(self, attrs, instance):
        """The same product under another spelling, or a code already on the shelf.

        The table now refuses a second live row for one product on its own, through the
        row's ``identity_key``. This is the refusal in front of that one: it can name the row,
        say what state it stands in, and point a size-bearing filing at the option list it
        belongs on — none of which a constraint is able to explain.

        Rejected rows do not clash, either here or in the constraint's condition: a curator is
        allowed to re-file something a lead turned down, while pending rows do count, so two
        people cannot queue the same product twice.
        """
        name = attrs.get('name') or getattr(instance, 'name', '')
        brand = attrs.get('brand', getattr(instance, 'brand', ''))
        clash = catalog_name_clash(name, brand, exclude=instance)
        if clash is not None:
            detail = (f'"{str(clash).strip()}" is already in the catalogue as '
                      f'{clash.review_status}. Edit that row instead of adding a second one.')
            # The size or colour this filing states that the existing row does not, which is
            # the only honest reading of a clash like "Ndoo 30L" against "Ndoo 20L": they are
            # one product, and the second row is the shelf splitting in every merchant's picker.
            answers = attrs.get('attributes') if isinstance(attrs.get('attributes'), dict) else {}
            values = variant_answers(answers)
            for column in ('size_options', 'colour_options'):
                values += [option['value'] for option in clean_variant_options(attrs.get(column))]
            hint = variant_advice(clash, values)
            if hint:
                detail = f'{detail} {hint}'
            raise serializers.ValidationError({'name': detail})

        # The size written into the name is the other way one product becomes two rows, and the
        # exact-identity guard above cannot see it: "Ndoo 50L" is not the same string as "Ndoo".
        variant = catalog_variant_clash(name, brand, exclude=instance)
        if variant:
            raise serializers.ValidationError({'name': variant})

        # Every code this filing states, not just the column: a size's code is printed on the box a
        # shop sells, and a row that quietly keeps a code two rows claim is the duplicate a till
        # discovers rather than the desk.
        entries = code_entries_for(
            attrs.get('barcode', getattr(instance, 'barcode', '')),
            attrs.get('size_options', getattr(instance, 'size_options', None)),
            attrs.get('colour_options', getattr(instance, 'colour_options', None)),
        )
        for code, scope, option, owner, held in catalog_code_clashes(entries, exclude=instance):
            field = {'size': 'sizeOptions', 'colour': 'colourOptions'}.get(scope, 'barcode')
            named = 'That code' if scope == 'row' else f'The code on "{option}"'
            rival = (f'already on "{str(owner).strip()}" as "{held}"' if held else
                     f'already filed under "{str(owner).strip()}"')
            raise serializers.ValidationError({field: (
                f'{named} is {rival}. Edit that row instead of filing a second box.'
            )})


class SerialNumberInputSerializer(serializers.Serializer):
    """One physical device: its primary IMEI, optional extra IMEIs, or a serial."""

    imeiNumber = serializers.CharField(source='imei_number', required=False, allow_blank=True, max_length=100)
    additionalImeiNumbers = serializers.ListField(
        source='additional_imei_numbers', child=serializers.CharField(max_length=100),
        required=False, allow_empty=True,
    )
    serialNumber = serializers.CharField(source='serial_number', required=False, allow_blank=True, max_length=100)
    notes = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        imei = (attrs.get('imei_number') or '').strip()
        serial = (attrs.get('serial_number') or '').strip()
        if not imei and not serial:
            raise serializers.ValidationError(
                {'imeiNumber': 'Provide an IMEI number or a serial number.'})
        extras = []
        for value in attrs.get('additional_imei_numbers') or []:
            code = str(value).strip()
            if code and code != imei and code not in extras:
                extras.append(code)
        attrs['imei_number'] = imei
        attrs['additional_imei_numbers'] = extras
        attrs['serial_number'] = serial
        return attrs


class TapToAddVariantSerializer(serializers.Serializer):
    """The chip a rep tapped: which size, and which colour, of one family row.

    Both keys are optional and only the ones actually named narrow the match, so a shop that
    stocks a bucket by size alone sends ``{"size": "30L"}`` instead of inventing a blank colour.
    ``color`` is accepted beside ``colour`` because the shelf column this lands in is spelled that
    way — a picker that has to guess the spelling is how two rows for one bucket appear.
    """

    size = serializers.CharField(required=False, allow_blank=True, max_length=40)
    colour = serializers.CharField(required=False, allow_blank=True, max_length=40)
    color = serializers.CharField(required=False, allow_blank=True, max_length=40)

    def validate(self, attrs):
        def phrase(value):
            return ' '.join(str(value or '').split())

        colour = phrase(attrs.get('colour')) or phrase(attrs.get('color'))
        attrs.pop('color', None)
        attrs['size'], attrs['colour'] = phrase(attrs.get('size')), colour
        if not any(attrs.values()):
            raise serializers.ValidationError('Name a size or a colour, or leave the variant out.')
        return attrs


class TapToAddItemSerializer(serializers.Serializer):
    """One catalogue line in a tap-to-add batch: what to add, at what price.

    Prices are optional and only the keys actually sent are written, so a tap
    can restock without silently zeroing a margin the merchant set by hand.
    ``quantity`` may be omitted entirely when ``imeiNumbers`` are scanned — the
    service then counts the devices.
    """

    masterProductId = LegacyPrimaryKeyRelatedField(
        source='master_product', queryset=MasterProduct.objects.all()
    )
    buyingPrice = serializers.DecimalField(
        source='buying_price', max_digits=12, decimal_places=2, required=False, allow_null=True
    )
    sellingPrice = serializers.DecimalField(
        source='selling_price', max_digits=12, decimal_places=2, required=False, allow_null=True
    )
    wholesalePrice = serializers.DecimalField(
        source='wholesale_price', max_digits=12, decimal_places=2, required=False, allow_null=True
    )
    quantity = serializers.IntegerField(required=False, min_value=0)
    publishToDirectory = serializers.BooleanField(
        source='publish_to_directory', required=False, allow_null=True
    )
    imeiNumbers = serializers.ListField(
        source='imei_numbers', child=serializers.CharField(max_length=100),
        required=False, allow_empty=True,
    )
    serialItems = serializers.ListField(
        source='serial_items', child=SerialNumberInputSerializer(),
        required=False, allow_empty=False, max_length=500,
    )
    variant = TapToAddVariantSerializer(required=False, allow_null=True)

    def validate(self, attrs):
        items = attrs.get('serial_items')
        numbers = attrs.get('imei_numbers')
        if items and numbers:
            raise serializers.ValidationError(
                {'serialItems': 'Provide either "serialItems" or "imeiNumbers", not both.'})
        if not items and numbers:
            attrs['serial_items'] = [
                {'imei_number': str(number).strip(), 'additional_imei_numbers': []}
                for number in numbers if str(number).strip()
            ]
        attrs.pop('imei_numbers', None)
        chosen = attrs.pop('variant', None) or {}
        if chosen:
            master = attrs['master_product']
            sizes, colours = variant_lists(master)
            # A row nobody gave an option list to has no chip to tap. Refusing the variant rather
            # than stocking a one-off keeps that row behaving on a shop shelf exactly as it does
            # in the catalogue, which is the whole catalogue as it stands today.
            if not sizes and not colours:
                raise serializers.ValidationError(
                    {'variant': f'"{master.name}" comes in one form; add it as it is.'})
        attrs['variant'] = chosen
        return attrs


class TapToAddSerializer(serializers.Serializer):
    """``POST /api/v1/products/tap-to-add/`` payload.

    Matching, category resolution, the stock ledger and the IMEI checks all live
    in ``apps.products.services.bulk_tap_to_add_products``.
    """

    shopId = LegacyPrimaryKeyRelatedField(source='shop', queryset=Shop.objects.all())
    branchId = LegacyPrimaryKeyRelatedField(
        source='branch', queryset=Branch.objects.all(), required=False, allow_null=True
    )
    items = serializers.ListField(
        child=TapToAddItemSerializer(), allow_empty=False, min_length=1, max_length=200
    )


class SerialItemSerializer(serializers.ModelSerializer):
    """One tracked device unit, in the shape the phone screen reads."""

    shopId = LegacyPrimaryKeyRelatedField(source='shop', read_only=True)
    productId = LegacyPrimaryKeyRelatedField(source='product', read_only=True)
    branchId = LegacyPrimaryKeyRelatedField(source='branch', read_only=True)
    imeiNumber = serializers.CharField(source='imei_number', read_only=True)
    additionalImeiNumbers = serializers.ListField(
        source='additional_imei_numbers', child=serializers.CharField(), read_only=True
    )
    imeiNumbers = serializers.SerializerMethodField()
    serialNumber = serializers.CharField(source='serial_number', read_only=True)
    saleItemId = serializers.CharField(source='sale_item_id', read_only=True)
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)
    updatedAt = serializers.DateTimeField(source='updated_at', read_only=True)

    class Meta:
        model = InventorySerialItem
        fields = '__all__'
        # ``imeiNumber``/``serialNumber``/``branchId`` shadow model fields, which
        # would otherwise feed DRF's unique-together validator; the (shop, imei)
        # rule is enforced by the DB constraint and the service.
        validators = []

    def get_imeiNumbers(self, obj) -> list[str]:
        numbers = []
        for value in [obj.imei_number, *(obj.additional_imei_numbers or [])]:
            code = str(value or '').strip()
            if code and code not in numbers:
                numbers.append(code)
        return numbers


class SerialBulkAddSerializer(serializers.Serializer):
    """``POST /api/v1/products/{id}/serials/`` payload.

    Accepts the scanner-friendly flat list (``imeiNumbers``) and the richer
    object list (``items``); either way the service receives ``items``.
    """

    items = serializers.ListField(
        child=SerialNumberInputSerializer(), required=False, allow_empty=False, max_length=500
    )
    imeiNumbers = serializers.ListField(
        source='imei_numbers', child=serializers.CharField(max_length=100),
        required=False, allow_empty=False, max_length=500
    )
    branchId = LegacyPrimaryKeyRelatedField(
        source='branch', queryset=Branch.objects.all(), required=False, allow_null=True
    )
    addToStock = serializers.BooleanField(
        source='add_to_stock', required=False, default=True,
        help_text='Raise Inventory by the number of units registered.',
    )

    def validate(self, attrs):
        items, numbers = attrs.get('items'), attrs.get('imei_numbers')
        if not items and not numbers:
            raise serializers.ValidationError(
                {'items': 'Provide "items" or a list of "imeiNumbers".'})
        if items and numbers:
            raise serializers.ValidationError(
                {'items': 'Provide either "items" or "imeiNumbers", not both.'})
        if not items:
            attrs['items'] = [{'imei_number': str(n).strip()} for n in numbers if str(n).strip()]
        attrs.pop('imei_numbers', None)
        return attrs
