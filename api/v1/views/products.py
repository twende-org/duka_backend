from datetime import timedelta
from decimal import Decimal

from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, Throttled
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle, UserRateThrottle
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from apps.products.models import (
    Product, Category, MerchantCategory, Inventory, InventoryMovement, StockTransfer,
    CatalogCategory, CatalogEdit, CatalogSection, CatalogCredit, MasterProduct, InventorySerialItem,
)
from api.v1.serializers.products import (
    ProductSerializer, CategorySerializer, MerchantCategorySerializer,
    InventorySerializer, InventoryMovementSerializer, StockTransferSerializer,
    MasterProductSerializer, MasterProductCuratorSerializer, TapToAddSerializer,
    SerialItemSerializer, SerialBulkAddSerializer,
)
from apps.products.services import (
    CATALOG_PAYOUT_BUNDLE_ROWS, adjust_inventory, ask_reply, bulk_import_products,
    bulk_tap_to_add_products, bundle_split,
    catalog_barcode_clash, catalog_clash_payload, catalog_name_clash, catalog_variant_payload,
    came_from_ai, catalog_snapshot, grant_catalog_credit, identity_conflict_note, log_catalog_edit,
    payout_board, payout_rate, record_ai_drafts, register_serial_items, resolve_catalog_asks,
    shelf_twin_note, typed_work, void_catalog_credits,
)
from apps.products.selectors import (
    brand_suggestions, carried_variants, catalog_asks, catalog_coverage, catalog_facets,
    search_master_products, unfiled_rows, variant_suggestions, warranty_suggestions,
)
# pyrefly: ignore [missing-import]
from apps.core.permissions import IsCatalogCurator, IsCatalogLead, IsPlatformAdmin
# pyrefly: ignore [missing-import]
from apps.core.catalog_policy import (
    CATALOG_UNDO_WINDOW_DAYS, CURATOR_DAILY_WRITE_CAP, can_read_section, can_retire_row,
    can_write_section, curator_section_keys, is_lead, readable_section_keys,
    seconds_to_daily_reset, writes_left_today,
)
from apps.shops.models import Branch, Shop, live_membership
from apps.users.models import User
from apps.shops.services import ensure_main_branch
from apps.shops.permissions import ShopScopedQuerysetMixin, assert_shop_access, MANAGEMENT_ROLES
from apps.core.legacy import LegacyLookupMixin, filter_by_ref, resolve_legacy_pk
from apps.core.pagination import StandardPagination
from apps.core.utils import first_param
# pyrefly: ignore [missing-import]
from apps.core.assistant import AssistantError, extract_catalog_products
# pyrefly: ignore [missing-import]
from apps.products.catalog_ai import (
    offered_words, prompt_words, shape_drafts, unit_tracked,
)
from apps.products.catalog_fields import (
    MAX_FIELDS_PER_WORD, catalog_code_key, fields_of, normalize_fields,
)

LOW_STOCK_TRUTHY = {'1', 'true', 'yes'}
CATALOG_PAGE_SIZE = 24


class ProductViewSet(LegacyLookupMixin, ShopScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Product.objects.all().order_by('-created_at')
    serializer_class = ProductSerializer
    permission_classes = [IsAuthenticated]
    shop_paths = ('shop_id',)

    def get_queryset(self):
        # Soft-deleted products (``is_active=False``) leave every merchant and
        # storefront read: the row stays for receipts, sales history and the IMEI
        # register, which is the whole point of not deleting it.
        queryset = self.scope_queryset(super().get_queryset()).filter(is_active=True)
        params = self.request.query_params

        shop_id = first_param(params, 'shop_id', 'shopId')
        category_id = first_param(params, 'category_id', 'categoryId')
        branch_id = first_param(params, 'branch_id', 'branchId')
        status_filter = params.get('status')
        search = params.get('search')

        if shop_id:
            queryset = filter_by_ref(queryset, 'shop_id', shop_id, Shop)
        if category_id:
            queryset = filter_by_ref(queryset, 'category_id', category_id, Category)
        if branch_id:
            queryset = filter_by_ref(queryset, 'branch_id', branch_id, Branch)
        if status_filter:
            queryset = queryset.filter(status=status_filter)
        if search:
            queryset = queryset.filter(
                Q(name__icontains=search) | Q(sku__icontains=search)
                | Q(barcode__icontains=search) | Q(brand__icontains=search)
            )
        if (params.get('low_stock') or params.get('lowStock') or '').lower() in LOW_STOCK_TRUTHY:
            queryset = queryset.filter(
                inventory__quantity__lte=F('inventory__low_stock_threshold')
            ).distinct()

        return queryset

    def perform_create(self, serializer):
        assert_shop_access(self.request.user, serializer.validated_data['shop'].id)
        serializer.save()

    def perform_update(self, serializer):
        shop = serializer.validated_data.get('shop', serializer.instance.shop)
        assert_shop_access(self.request.user, shop.id)
        # ``is_active`` is the soft-delete switch, so turning it off is exactly as
        # much a management act as deleting the row — and the app PUTs whole
        # product objects back, so only a real change of value counts.
        if 'is_active' in serializer.validated_data and (
            serializer.validated_data['is_active'] != serializer.instance.is_active
        ):
            assert_shop_access(self.request.user, shop.id, roles=MANAGEMENT_ROLES)
        try:
            # A savepoint rather than letting the error reach the transaction: once the database has
            # refused, the message below still has to read the line it refused to collide with.
            with transaction.atomic():
                serializer.save()
        except IntegrityError:
            raise DRFValidationError(
                {self._edited_chip(serializer): self._shelf_refusal(serializer)})

    @staticmethod
    def _edited_chip(serializer):
        """Which column to blame, so the form marks the box the merchant actually typed."""
        return 'color' if 'color' in serializer.validated_data else 'size'

    def _shelf_refusal(self, serializer):
        """The line this shop already holds, worded for the person whose edit was refused.

        The merchant's own product form is the door that can build a twin without meaning to: retyping
        a shelf's size as "20 litres" when the shop already carries a "20L" line makes two rows of
        stock for one bucket, and the till then counts it twice. ``masterProduct`` is read-only on this
        serializer, so only a row the tap created can collide — and the answer has to name the line to
        edit instead, not the constraint that fired.
        """
        row = serializer.instance
        data = serializer.validated_data
        return shelf_twin_note(
            data.get('shop', row.shop), row.master_product,
            data.get('size', row.size) or '', data.get('color', row.color) or '', exclude=row)

    def perform_destroy(self, instance):
        """Soft-delete: take the product off the shelves, keep the audit trail.

        A phone shop's product row is the anchor for every IMEI ever sold under
        it, and ``InventorySerialItem.product`` is ``PROTECT`` precisely so a
        delete cannot erase that history. So the API retires the row instead:
        ``is_active=False`` hides it from the merchant list, the storefront and
        search, while receipts, the movement ledger and the unit register keep
        their link. Django admin can still restore it by ticking the flag back.

        The publish toggles go with it, mirroring the Firestore delete that made
        the document vanish from every channel at once: the delivery-app mirror
        drops through the existing true -> false signal, and nothing auto-posts
        or re-lists a product the merchant removed. A restore re-publishes
        deliberately rather than resurrecting listings the merchant thought gone.

        Owner and manager only — an attendant can still sell the product, they
        just cannot make it disappear for everyone.
        """
        assert_shop_access(self.request.user, instance.shop_id, roles=MANAGEMENT_ROLES)
        instance.is_active = False
        instance.publish_to_directory = False
        instance.publish_to_facebook = False
        instance.publish_to_delivery_app = False
        instance.save(update_fields=[
            'is_active', 'publish_to_directory', 'publish_to_facebook',
            'publish_to_delivery_app', 'updated_at',
        ])

    @action(detail=False, methods=['post'], url_path='bulk_import')
    def bulk_import(self, request):
        """
        Bulk product import (the Excel round-trip's write side).

        The browser parses the spreadsheet and posts the plain rows; each row
        is matched to an existing product (barcode, then case-insensitive
        name) and updated, or created when unknown. A row's ``quantity`` is
        the counted stock and lands through ``adjust_inventory``, so every
        change gets a movement-ledger record. Rows are independent: one bad
        row never rolls back the others.
        """
        from api.v1.serializers.products import ProductBulkImportSerializer
        from rest_framework.exceptions import ValidationError as DRFValidationError

        serializer = ProductBulkImportSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        shop = serializer.validated_data['shop']
        assert_shop_access(request.user, shop.id)

        try:
            summary, results = bulk_import_products(
                shop,
                serializer.validated_data['rows'],
                user=request.user,
                branch=serializer.validated_data.get('branch'),
            )
        except ValidationError as e:
            raise DRFValidationError({"detail": list(e.messages) if hasattr(e, 'messages') else str(e)})

        return Response({'summary': summary, 'results': results})

    @action(detail=False, methods=['post'], url_path='tap-to-add')
    def tap_to_add(self, request):
        """Add shared-catalogue products to a shop in one tap.

        The picker sends the catalogue ids it found (uuid, or a Firestore-era id
        for rows the seeder never touched) plus this shop's own prices and, for
        a phone shop, the IMEI numbers scanned off the boxes. Everything that
        decides *what* lands — matching against what the shop already carries,
        category resolution, the stock ledger, the IMEI checks — is in
        ``bulk_tap_to_add_products``; one failing line rolls the whole batch
        back, so a merchant never ends up with half a catalogue.
        """
        from rest_framework.exceptions import ValidationError as DRFValidationError

        serializer = TapToAddSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        shop = serializer.validated_data['shop']
        assert_shop_access(request.user, shop.id)

        try:
            products = bulk_tap_to_add_products(
                shop=shop,
                user=request.user,
                branch=serializer.validated_data.get('branch'),
                items_payload=serializer.validated_data['items'],
            )
        except ValidationError as e:
            raise DRFValidationError(
                {"detail": list(e.messages) if hasattr(e, 'messages') else str(e)})

        return Response({
            'products': ProductSerializer(products, many=True).data,
            # What the tap actually did, since two sizes of one row arriving side by side looks
            # like nothing from the product list alone — and a size this shop stocks that the
            # catalogue never filed is worth saying out loud, because that is what tells the
            # merchant their ask reached a lead rather than vanishing into the shelf.
            'summary': {
                'added': sum(1 for product in products if product.tap_outcome == 'added'),
                'restocked': sum(1 for product in products if product.tap_outcome == 'restocked'),
                # Each entry carries the ask's state, and a decided one carries the lead's reason: the
                # moment a rep taps a size the platform refused is the only moment they are standing in
                # front of it, and a refusal that arrives nowhere is a refusal nobody hears.
                'requested': [
                    {'product': product.name, **ask}
                    for product in products for ask in product.tap_requested
                ],
            },
        }, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get', 'post'], url_path='serials')
    def serials(self, request, pk=None):
        """The individual devices sitting on one product's shelf.

        ``GET`` lists them — all statuses by default, ``?unitStatus=in_stock``
        to narrow — and ``POST`` registers scanned units, raising stock by the
        same count unless ``addToStock`` is false. The unit filter is spelled
        ``unitStatus``, not ``status``: this route sits under the product
        resource, whose own ``?status=`` already filters the *product* row
        (``get_queryset`` above), so reusing the name would 404 every call.
        The product comes from the already shop-scoped queryset, so another
        shop's serial never appears; the membership check is the same one the
        write paths use.
        """
        from rest_framework.exceptions import ValidationError as DRFValidationError

        product = self.get_object()
        assert_shop_access(request.user, product.shop_id)

        if request.method == 'GET':
            queryset = InventorySerialItem.objects.filter(product=product).order_by('-created_at')
            status_filter = first_param(request.query_params, 'unit_status', 'unitStatus')
            if status_filter:
                if status_filter not in dict(InventorySerialItem.STATUS_CHOICES):
                    raise DRFValidationError({'unitStatus': f'Unknown status "{status_filter}".'})
                queryset = queryset.filter(status=status_filter)
            page = self.paginate_queryset(queryset)
            data = SerialItemSerializer(
                page if page is not None else queryset, many=True
            ).data
            if page is not None:
                return self.get_paginated_response(data)
            return Response(data)

        serializer = SerialBulkAddSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            created = register_serial_items(
                shop=product.shop,
                product=product,
                branch=serializer.validated_data.get('branch'),
                user=request.user,
                serial_list=serializer.validated_data['items'],
                add_to_stock=serializer.validated_data.get('add_to_stock', True),
            )
        except ValidationError as e:
            raise DRFValidationError(
                {"detail": list(e.messages) if hasattr(e, 'messages') else str(e)})

        return Response(
            SerialItemSerializer(created, many=True).data,
            status=status.HTTP_201_CREATED,
        )


class MasterProductSearchView(APIView):
    """Shared-catalogue browse/search behind the tap-to-add picker.

    ``GET /api/v1/master-products/?q=&niche=&niches=&category=&brand=&shopId=&page=``
    answers DRF page-number pagination of ``MasterProductSerializer`` rows,
    ranked the way the marketplace search ranks products so an exact barcode
    lookup lands first and an empty ``q`` is plain browse order (name).

    Deliberately *not* built on ``ShopScopedQuerysetMixin``: a catalogue row
    belongs to no shop, so its ``shop_id__in`` filter would return nothing. The
    only gate is ``is_active`` — this table is platform data every shop reads.

    ``shopId`` does not filter the results either; it annotates each row with
    ``alreadyAdded`` so the picker can show what the merchant already carries.
    That annotation reveals one shop's shelf, so the id is access-checked like
    any other shop-scoped read.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        params = request.query_params

        shop = None
        shop_ref = first_param(params, 'shop_id', 'shopId')
        if shop_ref:
            pk = resolve_legacy_pk(Shop, shop_ref)
            shop = Shop.objects.filter(pk=pk).first() if pk else None
            if shop is not None:
                assert_shop_access(request.user, shop.id)

        # `niches` scopes the picker to the merchant's lanes; both repeated
        # params and one comma-separated param are accepted.
        niches = []
        for chunk in params.getlist('niches'):
            niches.extend(part.strip() for part in chunk.split(',') if part.strip())

        results = search_master_products(
            query=first_param(params, 'q', 'search') or '',
            niche=(first_param(params, 'niche') or '').strip() or None,
            niches=niches or None,
            category_name=(first_param(params, 'category', 'category_name', 'categoryName') or '').strip() or None,
            brand=(first_param(params, 'brand') or '').strip() or None,
            shop=shop,
        )

        # The selector returns a ranked list once a query carries signal, and a
        # queryset for a plain browse; StandardPagination accepts both.
        paginator = StandardPagination()
        paginator.page_size = CATALOG_PAGE_SIZE
        page = paginator.paginate_queryset(results, request, view=self)
        rows = list(page if page is not None else results)
        serializer = MasterProductSerializer(rows, many=True, context={
            # Each chip marks itself added from what this shop already carries, so a rep who
            # stocked the 20L last week sees it tapped instead of tapping a second bucket.
            'carried': carried_variants(shop, [row.pk for row in rows]),
        })
        return paginator.get_paginated_response(serializer.data)


class MasterProductFacetsView(APIView):
    """``GET /api/v1/master-products/facets/?shopId=`` — the picker's filter rails.

    Category and brand counts for the whole lane a shop browses, so the rails
    list every word in that vertical instead of only the words on the pages the
    merchant has scrolled through. Same shop gate as the search endpoint: this
    counts one shop's view of the catalogue, so the id is access-checked.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        params = request.query_params
        shop = None
        shop_ref = first_param(params, 'shop_id', 'shopId')
        if shop_ref:
            pk = resolve_legacy_pk(Shop, shop_ref)
            shop = Shop.objects.filter(pk=pk).first() if pk else None
            if shop is not None:
                assert_shop_access(request.user, shop.id)

        niches = []
        for chunk in params.getlist('niches'):
            niches.extend(part.strip() for part in chunk.split(',') if part.strip())

        niche = (first_param(params, 'niche') or '').strip() or None
        return Response(catalog_facets(
            shop=shop, niche=niche, niches=niches or None,
        ))


class CatalogMasterProductViewSet(viewsets.ModelViewSet):
    """``/api/v1/catalog/master-products/`` — the curation surface for a typing team.

    Three things make this safe to open to staff who are not platform admins:

    * Scope. A curator lists and files inside their own verticals; a lead reads
      every vertical and is the only one who turns a row on. The rule lives in
      ``apps.core.catalog_policy``, not here, so a route added later cannot
      re-invent a weaker one.
    * Nothing publishes itself. A filed row is saved ``is_active=False`` and stays
      invisible to every merchant until a lead publishes it — and a lead cannot
      publish the row they typed, which is what stops one person's bad day from
      reaching a thousand shops.
    * Everything is attributed and reversible. Each change writes a ``CatalogEdit``
      with the state it replaced, which is also what ``restore/`` puts back.

    ``PUT`` is not offered: a partial edit is the only thing a form on a phone does.
    """

    serializer_class = MasterProductCuratorSerializer
    permission_classes = [IsAuthenticated, IsCatalogCurator]
    throttle_scope = 'catalog_write'
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']
    REVIEW_ACTIONS = ('publish', 'reject', 'restore')
    # Reads that answer "what does the catalogue already hold in this column". The letters typed belong
    # to the box being filled, not to the rows the desk lists, so the list's own search narrowing must
    # not run on them: a size lives inside a row's JSON list, where no name search can find it, and
    # applying the filter would answer "no such size filed" about a row that files it.
    SUGGESTION_ACTIONS = ('brands', 'variants', 'warranties')

    def get_permissions(self):
        if self.action in self.REVIEW_ACTIONS:
            # The review actions judge whoever filed the row, so the object check on
            # the editing path — "is this your row to type?" — is the wrong question
            # here. Scope is decided inside each action instead.
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsCatalogCurator()]

    def get_throttles(self):
        # Only writes are rate-limited: a lead working through the queue reads all
        # morning, and that is not the flood this rate exists to stop.
        if self.request.method in ('GET', 'HEAD', 'OPTIONS'):
            return []
        return [ScopedRateThrottle()]

    def get_queryset(self):
        user = self.request.user
        keys = readable_section_keys(user)
        rows = MasterProduct.objects.select_related('section').order_by('-updated_at')
        if not user.is_superuser:
            if not keys:
                return MasterProduct.objects.none()
            # Rows typed before their vertical was linked are named only by niche;
            # treating them as nobody's would hide live catalogue rows from the
            # people hired to fix them.
            rows = rows.filter(Q(section__key__in=keys) | Q(section__isnull=True, niche__in=keys))

        params = self.request.query_params
        section = first_param(params, 'section')
        if section:
            rows = rows.filter(Q(section__key=section) | Q(section__isnull=True, niche=section))
        # The desk's second level: a shelf word narrows the table to the rows filed under it.
        category = first_param(params, 'category', 'categoryId', 'category_id')
        if category:
            rows = rows.filter(category_name__iexact=self._readable_word_name(category))
        review = first_param(params, 'review_status', 'reviewStatus')
        if review and review != 'all':
            wanted = [part.strip() for part in review.split(',') if part.strip()]
            rows = rows.filter(review_status__in=wanted)
        mine = first_param(params, 'mine')
        if mine and str(mine).lower() in LOW_STOCK_TRUTHY:
            rows = rows.filter(submitted_by=str(user.pk))
        search = '' if self.action in self.SUGGESTION_ACTIONS else (
            params.get('search') or params.get('q') or '').strip()
        if search:
            found = (Q(name__icontains=search) | Q(brand__icontains=search)
                     | Q(barcode__icontains=search))
            key = catalog_code_key(search)
            if key:
                # Digits typed at the desk are a scan of a box, and the box may be one a row keeps
                # on a size rather than in its barcode column. Without the index this search answers
                # "nothing filed" and the lead files the duplicate they came to check for.
                found |= Q(codes__code_key=key)
            rows = rows.filter(found).distinct()
        return rows

    def _readable_word_name(self, raw):
        """The shelf word a ``category`` param names, refusing one it may not read.

        The word selects rows by name, so its own vertical is the only thing standing
        between this filter and rows in a vertical the caller was not hired for — the
        queryset is already section-scoped, and a word outside that scope is a refusal,
        not a narrower list.

        A bad id is an error rather than an ignored param: a typo that quietly returns
        nothing reads as "this shelf is empty", which is the wrong answer to send to the
        people whose job is to notice empty shelves.
        """
        pk = resolve_legacy_pk(CatalogCategory, raw)
        # ``is_active`` is not part of the lookup: a retired word still names rows that
        # exist, and hiding them would look like the rows had gone.
        word = CatalogCategory.objects.select_related('section').filter(
            pk=pk,
        ).first() if pk else None
        if word is None:
            raise DRFValidationError({'category': 'No catalogue word with that id.'})
        user = self.request.user
        if not user.is_superuser and not can_read_section(user, word.section.key):
            raise PermissionDenied('That vertical is not one you can read.')
        return word.name

    def _save_row(self, serializer, **attrs):
        """Save a catalogue row, refusing out loud if the database catches a duplicate first.

        The serializer already turned away a row that is already filed, so an ``IntegrityError``
        here means the collision arrived between that check and this write — the pair a vertical
        is staffed in filing one product a second apart. The identity constraint exists to let
        exactly one of those through, and whoever lost has to be handed the row they hit instead
        of a server error.
        """
        try:
            with transaction.atomic():
                return serializer.save(**attrs)
        except IntegrityError:
            data = serializer.validated_data
            row = serializer.instance
            note = identity_conflict_note(
                data.get('name') or getattr(row, 'name', ''),
                data.get('brand', getattr(row, 'brand', '')), exclude=row)
            raise DRFValidationError({'name': note or (
                'That row collides with one already filed. Refresh the list and edit that row.'
            )})

    def perform_create(self, serializer):
        self._raise_if_capped()
        user = self.request.user
        via_ai = came_from_ai(
            user,
            serializer.validated_data.get('brand'),
            serializer.validated_data.get('name'),
            declared=bool(first_param(self.request.data, 'viaAi', 'via_ai')),
        )
        row = self._save_row(
            serializer,
            review_status='pending', is_active=False,
            submitted_by=str(user.pk),
            submitted_by_email=user.email or user.username or '',
            submitted_at=timezone.now(),
            # A row typed here by a signed-in person is the only kind that can ever
            # be worth money. Uploads and pre-queue rows keep the default and pay
            # nothing, whoever ran them.
            credit_eligible=True,
            # Typed by hand pays full; a row the camera read pays half, because the
            # platform bought the model call. Fixed on the row now, so a later change of
            # rate cannot rewrite what this row was promised.
            filed_via_ai=via_ai,
        )
        log_catalog_edit(row, user, 'created', {}, catalog_snapshot(row))

    def perform_update(self, serializer):
        self._raise_if_capped()
        before = catalog_snapshot(serializer.instance)
        row = self._save_row(serializer)
        log_catalog_edit(row, self.request.user, 'edited', before, catalog_snapshot(row))

    def perform_destroy(self, instance):
        """Switch the row off; never delete it.

        ``Product.master_product`` is ``SET_NULL``, so a hard delete silently
        unlinks every shop that carries the row — their provenance, their future
        restocks from the catalogue, gone. A lead can undo this from the audit row.

        The approval decision is left alone. ``review_status`` records what a lead
        judged the typing, ``is_active`` records whether merchants can see it, and
        conflating them made a curator's own "switch off" read on the panel as
        though a lead had rejected their work — and dropped the row out of the
        duplicate guard, so the same product could be filed a second time.
        """
        before = catalog_snapshot(instance)
        instance.is_active = False
        instance.save(update_fields=['is_active', 'updated_at'])
        log_catalog_edit(instance, self.request.user, 'retired', before, catalog_snapshot(instance))

    @action(detail=False, methods=['get'], url_path='clash')
    def clash(self, request):
        """Would this name or code collide with a row the catalogue already holds?

        Asked while the form is still on screen, so a typist hears about the duplicate before
        they have typed the whole row rather than after a refusal that costs them the typing.
        The answer comes from the duplicate guard's own functions: identity is brand and name
        folded together, and a second implementation of that rule on the client is how one
        door starts accepting what the other refuses.
        """
        name = (request.query_params.get('name') or '').strip()
        brand = (request.query_params.get('brand') or '').strip()
        barcode = (request.query_params.get('barcode') or '').strip()
        exclude = self._row_to_exclude(request.query_params.get('exclude'))
        return Response({
            'name': (catalog_clash_payload(
                catalog_name_clash(name, brand, exclude=exclude), 'name', typed_name=name)
                # A size written into the name is not the same *string* as the row it belongs to,
                # so the desk needs the second answer beside the first: same product, other size.
                or catalog_variant_payload(name, brand, exclude=exclude)),
            'barcode': catalog_clash_payload(catalog_barcode_clash(barcode, exclude=exclude), 'barcode'),
        })

    @action(detail=False, methods=['get'], url_path='brands')
    def brands(self, request):
        """Which brands does the catalogue already hold, and how many rows each carries?

        Asked while the brand box is still being typed into, so a typist taps a spelling the book
        already uses instead of adding a fourth one — the split that shows a shop one maker as three
        brands holding a third of its products each. Scope comes from the desk's own queryset, which
        means a curator is offered their verticals' brands and rows a teammate typed this morning but
        no lead has published yet still count: those are the very rows being duplicated.

        An empty answer is not a refusal, and a listed brand is not a permission slip. A maker
        nobody has filed stays typable, because brands arrive weekly and a closed list at the only
        door staff can use would keep a new one out of the catalogue.
        """
        typed = ' '.join((request.query_params.get('q') or '').split())
        return Response({'brands': brand_suggestions(self.get_queryset(), q=typed)})

    @action(detail=False, methods=['get'], url_path='variants')
    def variants(self, request):
        """Which sizes (or colours) does the catalogue already file in this vertical?

        Asked while the size box is still being typed into, so a typist taps ``30L`` instead of
        adding a fourth spelling of the same bucket — and a bucket written four ways is four shelves
        in every shop that tapped the row in. ``kind`` is ``size`` or ``colour``; scope is the desk's
        own queryset, so a vertical's previously-typed sizes answer even before a lead publishes them.

        A size nobody has filed stays typable, exactly as with brands: sizes arrive with stock, and a
        closed list would keep a new one out of the catalogue.
        """
        kind = (request.query_params.get('kind') or 'size').strip().lower()
        kind = 'colour' if kind.startswith('colour') or kind.startswith('color') else 'size'
        typed = ' '.join((request.query_params.get('q') or '').split())
        return Response({
            'kind': kind,
            'variants': variant_suggestions(self.get_queryset(), kind=kind, q=typed),
        })

    @action(detail=False, methods=['get'], url_path='warranties')
    def warranties(self, request):
        """Which warranties does the catalogue already promise in this vertical?

        The same read as ``brands``, on the warranty column: the wording most rows already wear, so a
        typist taps ``12 months warranty`` instead of adding ``1 year warranty`` as a second way to say
        it. Scope is the desk's own queryset, so a teammate's unpublished rows count too.

        Four at most, and the box next to them stays typeable — a guarantee nobody has filed yet is
        still a guarantee a row can carry.
        """
        typed = ' '.join((request.query_params.get('q') or '').split())
        return Response({'warranties': warranty_suggestions(self.get_queryset(), q=typed)})

    def _row_to_exclude(self, raw):
        """The row being edited, so a form never reports itself as its own duplicate."""
        pk = (raw or '').strip()
        if not pk:
            return None
        try:
            return self.get_queryset().filter(pk=pk).first()
        except (ValidationError, ValueError):
            return None

    @action(detail=True, methods=['post'])
    def publish(self, request, pk=None):
        """Turn a filed row on for every matching shop. Lead work, not the typist's."""
        row = self.get_object()
        self._require_lead(request.user)
        self._require_not_own_row(row, request.user, 'publish')
        if row.is_active and row.review_status == 'approved':
            raise DRFValidationError({'detail': 'This row is already live.'})
        with transaction.atomic():
            before = catalog_snapshot(row)
            row.is_active = True
            row.review_status = 'approved'
            row.published_by = str(request.user.pk)
            row.published_by_email = request.user.email or request.user.username or ''
            row.published_at = timezone.now()
            row.save(update_fields=[
                'is_active', 'review_status', 'published_by', 'published_by_email',
                'published_at', 'updated_at',
            ])
            log_catalog_edit(row, request.user, 'published', before, catalog_snapshot(row))
            # The debt is created in this same save, so a row can never go live with
            # nobody owed for it — and never afterwards, so nothing a row goes through
            # later can change what this approval promised.
            grant_catalog_credit(row, request.user)
        return Response(self.get_serializer(row).data)

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        """Send a filed row back: off the shelf, kept for the person who typed it."""
        row = self.get_object()
        self._require_lead(request.user)
        with transaction.atomic():
            before = catalog_snapshot(row)
            row.is_active = False
            row.review_status = 'rejected'
            row.published_by = ''
            row.published_at = None
            row.save(update_fields=[
                'is_active', 'review_status', 'published_by', 'published_at', 'updated_at',
            ])
            log_catalog_edit(row, request.user, 'rejected', before, catalog_snapshot(row))
            # A row whose approval has been taken back is not owed anything, so the
            # unpaid credit goes with it. Anything already paid for stays paid and is
            # settled between two people, not by a silent edit to somebody's payslip.
            void_catalog_credits(row, request.user, 'Approval withdrawn')
        return Response(self.get_serializer(row).data)

    @action(detail=True, methods=['post'])
    def restore(self, request, pk=None):
        """Put back the state a ``retire`` replaced, while the undo window is open."""
        row = self.get_object()
        section_key = row.section.key if row.section else row.niche
        retirement = row.edits.filter(action='retired').first()
        if retirement is None:
            raise DRFValidationError(
                {'detail': 'This row was not switched off, so there is nothing to restore.'}
            )
        age = timezone.now() - retirement.created_at
        if age > timedelta(days=CATALOG_UNDO_WINDOW_DAYS):
            raise DRFValidationError({'detail': (
                f'It has been {age.days} days — a row can only be restored within '
                f'{CATALOG_UNDO_WINDOW_DAYS} days of being switched off.'
            )})
        if not is_lead(request.user):
            if retirement.editor != str(request.user.pk):
                raise PermissionDenied('Only the person who switched this off, or a lead, can put it back.')
            if not can_write_section(request.user, section_key):
                raise PermissionDenied('That vertical is not yours to change.')

        before = catalog_snapshot(row)
        saved = retirement.before or {}
        row.is_active = bool(saved.get('is_active', True))
        row.review_status = saved.get('review_status') or ('approved' if row.is_active else 'pending')
        if saved.get('category_name'):
            row.category_name = saved['category_name']
        row.save(update_fields=['is_active', 'review_status', 'category_name', 'updated_at'])
        log_catalog_edit(row, request.user, 'restored', before, catalog_snapshot(row))
        return Response(self.get_serializer(row).data)

    def _require_lead(self, user):
        if not is_lead(user):
            raise PermissionDenied('Publishing catalogue rows is lead work — this account curates only.')

    def _require_not_own_row(self, row, user, verb):
        """Separation of duties, unless the account is a superuser.

        A lead who can approve their own typing is a single point of failure for
        every shop that taps the row in, and the verticals are staffed in pairs for
        exactly that reason.
        """
        if user.is_superuser or row.submitted_by != str(user.pk):
            return
        raise PermissionDenied(
            f'A lead cannot {verb} their own submission — ask the other lead to review it.'
        )

    def _raise_if_capped(self):
        left = writes_left_today(self.request.user)
        if left == 0:
            raise Throttled(
                wait=seconds_to_daily_reset(self.request.user),
                detail=(
                    f'Daily catalogue limit reached ({CURATOR_DAILY_WRITE_CAP} rows filed or edited). '
                    'Today’s rows stay pending for a lead to publish; the count resets at midnight.'
                ),
            )


class CatalogSectionListView(APIView):
    """``GET /api/v1/catalog/sections/`` — the work list the panel opens on.

    Per vertical: how many rows are live, how many wait for a lead, and whether this account may file
    there. The empty-and-unpublished numbers are the whole point — a vertical with 200 rows and no
    publishes is a vocabulary problem, not a headcount one, and this is where that becomes visible.

    The figures come from :func:`apps.products.selectors.catalog_coverage`, which
    ``audit_catalog_duplicates --coverage`` prints, and they arrive as one aggregate rather than a
    query per vertical: twelve lanes used to cost thirteen round trips, so the panel opened slower as
    the catalogue grew, which is the wrong direction for a screen meant to be looked at daily.

    ``unfiled`` is the row table's remainder. A row with no link whose lane text names no section fits
    no line of the list, and a desk that silently omits it shows a curator a tidy tree while the row
    stays unreachable — so the panel gets the count and the lane texts, and can say the rows exist.
    """

    permission_classes = [IsAuthenticated, IsCatalogCurator]

    def get(self, request):
        user = request.user
        writable = set(curator_section_keys(user))
        visible = set(readable_section_keys(user))
        coverage = catalog_coverage()
        out = [
            {**line, 'canWrite': user.is_superuser or line['key'] in writable}
            for line in coverage
            if user.is_superuser or line['key'] in visible
        ]
        return Response({'sections': out, 'unfiled': unfiled_rows()})


def _raise_if_too_many_fields(raw, fields):
    """Say so when a lead's details list was cut, instead of shrinking it silently.

    A form that keeps sixteen of the forty boxes someone typed, with no message, teaches
    them that nothing they write down is trusted.
    """
    if isinstance(raw, list) and len(raw) > MAX_FIELDS_PER_WORD and len(fields) < len(raw):
        raise DRFValidationError({'fields': (
            f'A shelf can ask for at most {MAX_FIELDS_PER_WORD} details — {len(raw)} were '
            'sent. Merge the ones that mean the same thing and send the rest.'
        )})


def _catalog_word_counts(section_key) -> dict:
    """``{lowercased word: (live, pending)}`` for a whole vertical, in one query.

    The desk lists every word of one section and shows both numbers on its pill, so the
    counts are taken grouped instead of per word: two numbers times forty pills was eighty
    round trips to answer one screen.

    ``category_name`` is free text, so a word owns its rows by name and the grouping has to
    fold case the way ``category_name__iexact`` does. ``Lower()`` groups the same on SQLite
    and Postgres; a Postgres-only fold would count differently in local runs and tests.
    """
    counts = {}
    # ``MasterProduct`` carries a default ordering, and a model's own ``order_by`` joins the
    # GROUP BY of a ``values()`` aggregation — which would split every word into one row
    # per product name.
    for row in (
        MasterProduct.objects.filter(section__key=section_key)
        .annotate(word=Lower('category_name'))
        .values('word')
        .annotate(
            live=Count('pk', filter=Q(is_active=True)),
            pending=Count('pk', filter=Q(review_status='pending')),
        )
        .order_by()
    ):
        counts[row['word']] = (row['live'], row['pending'])
    return counts


def _single_word_counts(word) -> dict:
    """Both numbers for one word, for the payload of a word nobody listed."""
    rows = MasterProduct.objects.filter(
        section__key=word.section.key, category_name__iexact=word.name,
    )
    return {word.name.lower(): (
        rows.filter(is_active=True).count(),
        rows.filter(review_status='pending').count(),
    )}


def _catalog_word_payload(word, counts=None) -> dict:
    """One shelf word as the desk needs it: its labels, its rows, its details.

    ``fields`` is always the list that applies, resolved from the word when a lead has
    configured it and from the vertical's default otherwise — so the form can render
    the boxes without knowing which of the two it came from, and ``ownFields`` is only
    ever used to offer "reset to the vertical's default".

    ``tracksSerials`` rides here for the same reason: which shelves are counted one unit
    at a time is decided in ``catalog_fields``, and a form carrying its own list of phone
    words would offer an IMEI switch on a bag of seed the day that list drifted.

    ``counts`` is a map from :func:`_catalog_word_counts` for the word's own vertical; the
    POST and PATCH answers describe a single word and count it directly.
    """
    live, pending = (counts if counts is not None else _single_word_counts(word)).get(
        word.name.lower(), (0, 0))
    return {
        'id': str(word.pk),
        'name': word.name,
        'nameSw': word.name_sw,
        'label': word.label(),
        'fields': fields_of(word),
        'ownFields': bool(word.fields),
        'tracksSerials': unit_tracked(word.section.key, word.name),
        # ``rows`` stays the live count: the desk sorts pills by it.
        'rows': live,
        'pending': pending,
    }


class CatalogCategoryListView(APIView):
    """``GET|POST /api/v1/catalog/categories/?section=food`` — the allowed words.

    A curator reads them (that is the dropdown); only a lead adds one, because a new
    word is the one thing in this system that creates a shelf inside every merchant's
    shop the moment a staff member taps a row in.
    """

    permission_classes = [IsAuthenticated, IsCatalogCurator]

    def get(self, request):
        key = (request.query_params.get('section') or '').strip()
        if not key or not can_read_section(request.user, key):
            raise PermissionDenied('That vertical is not one you can read.')
        words = (
            CatalogCategory.objects.filter(section__key=key, is_active=True)
            .select_related('section').order_by('sort_order', 'name')
        )
        counts = _catalog_word_counts(key)
        return Response({'categories': [_catalog_word_payload(word, counts) for word in words]})

    def post(self, request):
        if not is_lead(request.user):
            raise PermissionDenied('Adding a catalogue word is lead work.')
        key = str(request.data.get('section') or '').strip()
        name = ' '.join(str(request.data.get('name') or '').split())
        name_sw = ' '.join(str(request.data.get('nameSw', request.data.get('name_sw')) or '').split())
        section = CatalogSection.objects.filter(key__iexact=key, is_active=True).first() if key else None
        if section is None:
            raise DRFValidationError({'section': 'Name the vertical the word belongs to.'})
        if not name:
            raise DRFValidationError({'name': 'A shelf needs a name.'})
        if CatalogCategory.objects.filter(section=section, name__iexact=name).exists():
            raise DRFValidationError({'name': f'"{name}" is already listed in {section.name}.'})
        if not request.user.is_superuser and not can_write_section(request.user, section.key):
            raise PermissionDenied('That vertical is not yours to change.')
        if not name_sw:
            # Refused at the door rather than tidied later: a word with no label reaches every
            # merchant's shop as an English pill in a Swahili interface, and the desk cannot
            # tell them which shelf is the one their staff already filled.
            raise DRFValidationError({'nameSw': (
                f'"{name}" needs its Swahili label — that is what merchants read on the shelf. '
                'The English name stays as the key their own shelf is filed under.'
            )})
        raw_fields = request.data.get('fields')
        fields = normalize_fields(raw_fields) if raw_fields is not None else []
        _raise_if_too_many_fields(raw_fields, fields)

        word = CatalogCategory.objects.create(
            section=section, name=name, name_sw=name_sw, fields=fields,
            sort_order=(section.categories.count()), is_active=True,
        )
        return Response(_catalog_word_payload(word), status=status.HTTP_201_CREATED)


class CatalogCategoryDetailView(APIView):
    """``PATCH /api/v1/catalog/categories/<id>/`` — a lead retunes one shelf.

    The labels and the detail list, nothing else: a word's name is what lands in every
    shop's own category row, so renaming it is not a small edit and stays out of this
    route. Sending ``fields: []`` means "fall back to what the vertical asks", which is
    how a lead undoes an over-specified list without deleting the word.
    """

    permission_classes = [IsAuthenticated, IsCatalogCurator]

    def patch(self, request, pk=None):
        if not is_lead(request.user):
            raise PermissionDenied('Deciding what a shelf asks for is lead work.')
        word_id = resolve_legacy_pk(CatalogCategory, pk) if pk else None
        word = CatalogCategory.objects.select_related('section').filter(
            pk=word_id,
        ).first() if word_id else None
        if word is None:
            raise DRFValidationError({'id': 'No catalogue word with that id.'})
        if not request.user.is_superuser and not can_write_section(request.user, word.section.key):
            raise PermissionDenied('That vertical is not yours to change.')

        update = []
        if 'nameSw' in request.data or 'name_sw' in request.data:
            label = ' '.join(str(
                request.data.get('nameSw', request.data.get('name_sw')) or '').split())[:100]
            if not label:
                # The label is the only Swahili a merchant ever sees on this shelf, and the
                # desk's pill falls back to the English key when it is missing — so blanking it
                # is a rename nobody notices until the pills disagree across shops.
                raise DRFValidationError({'nameSw': (
                    f'"{word.name}" needs its Swahili label. Send the new wording, not a blank.'
                )})
            word.name_sw = label
            update.append('name_sw')
        if 'fields' in request.data:
            raw = request.data.get('fields')
            fields = normalize_fields(raw)
            _raise_if_too_many_fields(raw, fields)
            word.fields = fields
            update.append('fields')
        if not update:
            raise DRFValidationError({'fields': 'Send the details list, the Swahili label, or both.'})
        word.save(update_fields=update + ['updated_at'])
        return Response(_catalog_word_payload(word))


#: A compressed capture is a few hundred KB of base64; this stays under Django's own
#: 2.5 MB request-body limit so an oversized photo is refused with a sentence the typist
#: can act on, not the framework's bare 400.
MAX_DRAFT_IMAGE_CHARS = 2_000_000


class CatalogAiThrottle(UserRateThrottle):
    """Per-account ceiling on catalogue vision calls (scope ``catalog_ai``).

    The merchant scan endpoints are unthrottled because a shop owner photographs a few
    products a day. A typing team works a carton at a time, and every photo is a paid
    upstream call, so the photo path gets its own rate: this stops a stuck camera button
    from spending a month of budget in an hour, while the rows themselves stay under
    ``CURATOR_DAILY_WRITE_CAP``.
    """

    scope = 'catalog_ai'


class CatalogAiDraftView(APIView):
    """``POST /api/v1/catalog/ai-draft/`` -> ``{"drafts": [...], "words": [...]}``.

    Body: ``{image, section?}`` — ``image`` is the compressed data URL the camera capture
    produced, ``section`` narrows the photo to one vertical the caller may file into.

    This is the merchant camera scan pointed at the shared catalogue: the prompt carries
    the caller's own shelf words and the details each word asks for, and the answer comes
    back as drafts with the category already placed on a listed word, the fields filled,
    and a warning where the catalogue already holds that product.

    No catalogue row is written and no daily cap is spent, so a bad photo costs nothing
    but the typist's glance — and the only way a model's guess reaches a merchant is
    through the same pending-review path a typed row takes. What is kept is the memory
    that the call happened: the rows that come of it are worth half, and that has to be
    the platform's record rather than the desk's claim.
    """

    permission_classes = [IsAuthenticated, IsCatalogCurator]
    throttle_classes = [CatalogAiThrottle]

    def post(self, request):
        data = request.data or {}
        image = first_param(data, 'image')
        if not isinstance(image, str) or not image.strip():
            raise DRFValidationError({'image': 'Send the photo as a data URL.'})
        # The camera path compresses before it posts, so a body this big is a raw phone
        # photo. The ceiling has to stay under Django's own 2.5 MB request limit: past
        # that the framework answers with a bare 400 and the typist never learns which
        # of the two problems they have.
        if len(image) > MAX_DRAFT_IMAGE_CHARS:
            raise DRFValidationError({'image': 'That photo is too large — capture it again.'})
        section = str(first_param(data, 'section') or '').strip()
        if section and not can_write_section(request.user, section):
            raise PermissionDenied('That vertical is not yours to file into.')

        words = offered_words(request.user, section)
        if not words:
            raise DRFValidationError({'section': (
                'No category words are listed for your verticals yet, so there is nothing '
                'for a photo to be filed under. Ask a catalogue lead to list the words first.'
            )})
        try:
            answers = extract_catalog_products(image, prompt_words(words))
        except AssistantError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)

        drafts = shape_drafts(answers, words, section)
        for draft in drafts:
            draft['requiresImei'] = unit_tracked(draft['sectionKey'], draft['categoryName'])
        # Still writes no catalogue row and spends no daily cap — but the platform paid
        # for this model call, and the typist's rate for the rows that come of it is
        # half, so the fact has to be kept somewhere the client cannot edit.
        record_ai_drafts(request.user, drafts, section)
        return Response({
            'drafts': drafts,
            # Echoed so the desk can offer the same picks the photo was matched against,
            # including a word a typist has to choose by hand when the model left it out.
            'words': words,
            'readNothing': not drafts,
        })


class CatalogEditListView(APIView):
    """``GET /api/v1/catalog/edits/?days=7&user=&row=`` — the weekly review feed."""

    permission_classes = [IsAuthenticated, IsCatalogLead]

    def get(self, request):
        days = request.query_params.get('days')
        try:
            window = max(1, min(90, int(days or 7)))
        except ValueError:
            raise DRFValidationError({'days': 'Use a whole number of days.'})
        edits = CatalogEdit.objects.select_related('master_product__section').filter(
            created_at__gte=timezone.now() - timedelta(days=window),
        )
        user_ref = first_param(request.query_params, 'user', 'editor')
        if user_ref:
            edits = edits.filter(Q(editor=user_ref) | Q(editor_email__iexact=user_ref))
        row_ref = first_param(request.query_params, 'row', 'masterProductId')
        if row_ref:
            edits = edits.filter(master_product_id=row_ref)

        keys = readable_section_keys(request.user)
        rows = []
        for edit in edits.order_by('-created_at')[:500]:
            row = edit.master_product
            key = row.section.key if row.section else row.niche
            if not request.user.is_superuser and key not in keys:
                continue
            rows.append({
                'id': str(edit.pk),
                'action': edit.action,
                'editor': edit.editor,
                'editorEmail': edit.editor_email,
                'createdAt': edit.created_at,
                'masterProductId': str(row.pk),
                'rowName': str(row),
                'sectionKey': key,
                'before': edit.before,
                'after': edit.after,
                # Only a shop's ask carries these. Read without them, an unanswered request and one a
                # lead closed three weeks ago look identical in the same feed, which is how a queue
                # gets worked twice or not at all.
                'status': edit.status,
                'resolvedBy': edit.resolved_by,
                'resolvedAt': edit.resolved_at,
                'resolutionNote': edit.resolution_note,
            })
        return Response({'edits': rows})


class CatalogAskListView(APIView):
    """``GET /api/v1/catalog/asks/?status=open&row=`` — the desk's queue of shop requests.

    One line per size or colour to file, not per shop that shouted for it, because the work is one
    decision: four shops carrying an unfiled 20L bucket need 20L added once. Each line names every
    shop so a lead can see four trades want it rather than one rep asking twice, and the counts come
    from ``catalog_asks()`` — the same grouping the coverage panel's ``asksOpen`` reads, so the number
    on the vertical and the list behind it cannot disagree.
    """

    permission_classes = [IsAuthenticated, IsCatalogLead]

    def get(self, request):
        wanted = first_param(request.query_params, 'status', 'state') or 'open'
        if wanted == 'all':
            wanted = None
        elif wanted not in ('open', 'answered', 'refused'):
            raise DRFValidationError({'status': 'Use open, answered, refused or all.'})
        row_ref = first_param(request.query_params, 'row', 'masterProductId')
        keys = set(readable_section_keys(request.user))
        groups = []
        for group in catalog_asks(wanted):
            if not request.user.is_superuser and group['sectionKey'] not in keys:
                continue
            if row_ref and group['rowId'] != row_ref:
                continue
            groups.append(group)
        return Response({'asks': groups, 'status': wanted or 'all'})


class CatalogAskResolveView(APIView):
    """``POST /api/v1/catalog/asks/resolve/`` — answer or refuse one desk line.

    The body is the line, not the row: ``{askIds, decision, note}`` as ``catalog_asks()`` served it.
    A lead closes a question in someone else's vertical only if they lead it — the same rule that lets
    a lead retire a bad row but not retype a teammate's, because the answer is what every asking shop
    is then told.
    """

    permission_classes = [IsAuthenticated, IsCatalogLead]

    def post(self, request):
        ask_ids = request.data.get('askIds') or request.data.get('ask_ids') or []
        if not isinstance(ask_ids, (list, tuple)):
            raise DRFValidationError({'askIds': 'Send the ask line as a list of ids.'})
        decision = str(request.data.get('decision') or '').strip().lower()
        asks = CatalogEdit.objects.select_related('master_product').filter(
            pk__in=[str(pk) for pk in ask_ids], action='requested')
        blocked = sorted({str(ask.master_product) for ask in asks
                          if not can_retire_row(request.user, ask.master_product)})
        if blocked:
            raise PermissionDenied(
                'These asks belong to rows in verticals you do not lead: ' + '; '.join(blocked)
                + '. Ask that team to answer them.')
        try:
            closed, skipped = resolve_catalog_asks(
                ask_ids, decision, request.user, note=request.data.get('note') or '')
        except ValidationError as e:
            raise DRFValidationError(
                getattr(e, 'message_dict', None) or {'detail': list(getattr(e, 'messages', []))})
        if not closed:
            raise DRFValidationError({
                'askIds': 'None of those asks was still open — somebody answered them first, or they '
                          'are not asks. Reload the queue.'})
        return Response({'resolved': [ask_reply(ask) for ask in closed], 'skipped': skipped,
                         'decision': decision})


class CatalogMyAskView(APIView):
    """``GET /api/v1/catalog/asks/mine/`` — what this shop asked the catalogue, and what came back.

    The tap reply already carries an answer, but only to a rep who taps that same chip again. A shop
    that asked, got refused, and went on to restock something else never hears, which is how a size
    the platform will not carry is asked for every week for a year. This door reads the same grouping
    the lead's desk reads, so the reason shown at the till is the sentence the lead typed rather than
    a paraphrase of it.

    There is no ``shop`` parameter to forge: the shops come from the caller's own live membership, so
    a rep serving two shops sees both and each line says which one asked. A customer, an expired rep,
    and an agent with no membership here get an empty list.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        shops = list(live_membership(request.user).values_list('shop_id', flat=True))
        return Response({'asks': [{
            'rowId': group['rowId'], 'rowName': group['rowName'], 'kind': group['kind'],
            'value': group['value'], 'spellings': group['spellings'], 'status': group['status'],
            'note': group['note'],
            'askedAt': group['askedAt'], 'resolvedAt': group['resolvedAt'],
            'shopIds': group['shopIds'],
        } for group in catalog_asks(None, shop_ids=shops)]})


class CatalogCreditListView(APIView):
    """``GET /api/v1/catalog/credits/?user=&status=&days=`` — what the typing team has earned.

    Two answers in one call: a line per person (rows accepted, rows still unpaid, the
    money they add up to, and how close that leaves them to the next bundle), and the
    rows behind them. The second half is what makes the first half arguable — someone
    told they earned 3,100 is entitled to see which 31 products bought it.

    Money of the whole team's is not the curators' business, so this board is gated on
    the admin door rather than the catalogue one. A typist's own figures live beside it,
    readable from the desk.
    """

    permission_classes = [IsAuthenticated, IsPlatformAdmin]

    def get(self, request):
        try:
            days = int(request.query_params.get('days') or 0)
        except ValueError:
            raise DRFValidationError({'days': 'Use a whole number of days.'})

        credits = CatalogCredit.objects.select_related('master_product')
        if days > 0:
            credits = credits.filter(created_at__gte=timezone.now() - timedelta(days=days))
        person = first_param(request.query_params, 'user', 'earner')
        if person:
            credits = credits.filter(Q(earner=person) | Q(earner_email__iexact=person))
        status_filter = (request.query_params.get('status') or '').strip()
        if status_filter:
            if status_filter not in {'open', 'paid', 'void'}:
                raise DRFValidationError({'status': 'Use open, paid or void.'})
            credits = credits.filter(status=status_filter)

        board = payout_board(credits, days=days)

        return Response({**board, 'rate': payout_rate()})


class CatalogMyCreditView(APIView):
    """``GET /api/v1/catalog/credits/mine/`` — one typist's own tally, and nothing else.

    A piecework scheme that the workers cannot read is a promise, not a wage. The
    platform-wide board above belongs to the owner's door; this one answers only about
    whoever is asking, so a curator can check their own figures at the desk without
    being handed the team's. There is no ``user`` parameter to forge — the identity is
    taken from the token — and there is no way to settle anything from here.

    The arithmetic is the owner's own function, so the number on a typist's screen and
    the number the owner pays come from the same query, not from two copies of a rule.
    """

    permission_classes = [IsAuthenticated, IsCatalogCurator]

    def get(self, request):
        try:
            days = int(request.query_params.get('days') or 0)
        except ValueError:
            raise DRFValidationError({'days': 'Use a whole number of days.'})

        me = str(request.user.pk)
        board = payout_board(
            CatalogCredit.objects.filter(earner=me), days=days, row_limit=60,
        )
        line = board['people'][0] if board['people'] else {
            'earner': me,
            'earnerEmail': getattr(request.user, 'email', '') or '',
            'open': 0, 'paid': 0, 'void': 0,
            'openAmount': 0.0, 'paidAmount': 0.0, 'voidAmount': 0.0,
            'openAi': 0, 'openManual': 0,
            'bundlesReady': 0,
            'waitingRows': 0,
            'nextBundleIn': CATALOG_PAYOUT_BUNDLE_ROWS,
        }
        if not board['people']:
            # Nobody has been paid yet for this typing, but the typing is still theirs to
            # see: a typist mid-way to their first bundle needs to know how far to go.
            work = typed_work([me], days=days).get(me, {})
            line.update({
                'filed': work.get('filed', 0),
                'filedAi': work.get('from_ai', 0),
                'accepted': work.get('accepted', 0),
                'waitingReview': work.get('waiting', 0),
                'turnedDown': work.get('turned_down', 0),
            })

        return Response({'me': line, 'credits': board['credits'], 'rate': payout_rate()})


class CatalogCreditPayView(APIView):
    """``POST /api/v1/catalog/credits/pay/`` — settle one person's bundle.

    Paying a person is a human act with a receipt, not a side effect of a page load,
    so the reference goes down with the amount: who marked it settled, when, and what
    to quote when the money is questioned later. Nothing is ever deleted here — a credit
    only changes state — and a full bundle is the floor unless the owner says plainly
    that this is a final settlement and the leftover rows are being paid up too.
    """

    permission_classes = [IsAuthenticated, IsPlatformAdmin]

    @staticmethod
    def _resolve_earner(ref):
        """Turn whatever the admin screen holds into the id the credits are filed under.

        A credit stores the account id, the same way the row stores who filed it, so the
        record outlives the account. But a person is known by their email to everyone
        reading a statement, and a payout door that only accepts an unreadable uuid is a
        door that gets a wrong name and pays the wrong person.
        """
        try:
            pk = User.objects.filter(
                Q(pk=ref) | Q(email__iexact=ref) | Q(username=ref),
            ).values_list('pk', flat=True).first()
        except (ValidationError, ValueError):
            pk = None
        if pk:
            return str(pk)
        return CatalogCredit.objects.filter(
            Q(earner=ref) | Q(earner_email__iexact=ref),
        ).values_list('earner', flat=True).first()

    def post(self, request):
        ref = (request.data.get('earner') or '').strip()
        reference = (request.data.get('reference') or '').strip()
        if not ref:
            raise DRFValidationError({'earner': 'Name the person being paid.'})
        if not reference:
            raise DRFValidationError({'reference': 'Record the payment reference or method.'})
        earner = self._resolve_earner(ref)
        if not earner:
            raise DRFValidationError({'earner': f'No catalogue work on record for {ref}.'})

        requested = request.data.get('rows')
        final = bool(request.data.get('final'))
        if requested is not None:
            try:
                rows = int(requested)
            except (TypeError, ValueError):
                raise DRFValidationError({'rows': 'Use a whole number of rows.'})
            if rows < 1:
                raise DRFValidationError({'rows': 'Pay at least one row.'})
        else:
            rows = CATALOG_PAYOUT_BUNDLE_ROWS

        with transaction.atomic():
            open_credits = list(
                CatalogCredit.objects.select_for_update().filter(
                    earner=earner, status='open',
                ).order_by('created_at')
            )
            if not open_credits:
                raise DRFValidationError({'detail': 'Nothing unpaid for this person.'})
            if not final and len(open_credits) < CATALOG_PAYOUT_BUNDLE_ROWS:
                _, remainder = bundle_split(len(open_credits))
                raise DRFValidationError({
                    'detail': (
                        f'{len(open_credits)} accepted rows is short of a bundle of '
                        f'{CATALOG_PAYOUT_BUNDLE_ROWS}. Send final:true if you are settling '
                        f'these {remainder} rows out early.'
                    ),
                })
            if final:
                # Leaving the company settles everything outstanding at once, bundle or
                # not — the alternative is rows that can never reach 50 and so are
                # owed forever.
                rows = len(open_credits)
            if rows > len(open_credits):
                raise DRFValidationError({
                    'rows': f'They have {len(open_credits)} rows unpaid, not {rows}.',
                })

            settling = open_credits[:rows]
            now = timezone.now()
            total = sum((credit.amount for credit in settling), Decimal('0'))
            CatalogCredit.objects.filter(pk__in=[c.pk for c in settling]).update(
                status='paid',
                paid_at=now,
                paid_by=str(request.user.pk),
                paid_by_email=request.user.email or request.user.username or '',
                payment_reference=reference,
                updated_at=now,
            )

        return Response({
            'rows': len(settling),
            'amount': float(total),
            'currency': settling[0].currency,
            'reference': reference,
            'leftWaiting': len(open_credits) - len(settling),
        })


class CategoryViewSet(LegacyLookupMixin, ShopScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Category.objects.all().order_by('name')
    serializer_class = CategorySerializer
    permission_classes = [IsAuthenticated]
    shop_paths = ('shop_id',)

    def get_queryset(self):
        queryset = self.scope_queryset(super().get_queryset())
        shop_id = first_param(self.request.query_params, 'shop_id', 'shopId')
        if shop_id:
            queryset = filter_by_ref(queryset, 'shop_id', shop_id, Shop)
        return queryset

    def perform_create(self, serializer):
        assert_shop_access(self.request.user, serializer.validated_data['shop'].id)
        serializer.save()

    def perform_update(self, serializer):
        shop = serializer.validated_data.get('shop', serializer.instance.shop)
        assert_shop_access(self.request.user, shop.id)
        serializer.save()


class MerchantCategoryViewSet(LegacyLookupMixin, ShopScopedQuerysetMixin, viewsets.ModelViewSet):
    """Merchant-defined categories from the setup wizard (Firestore subcollection parity)."""

    queryset = MerchantCategory.objects.all()
    serializer_class = MerchantCategorySerializer
    permission_classes = [IsAuthenticated]
    shop_paths = ('shop_id',)

    def get_queryset(self):
        queryset = self.scope_queryset(super().get_queryset())
        shop_id = first_param(self.request.query_params, 'shop_id', 'shopId')
        if shop_id:
            queryset = filter_by_ref(queryset, 'shop_id', shop_id, Shop)
        return queryset

    def perform_create(self, serializer):
        assert_shop_access(self.request.user, serializer.validated_data['shop'].id)
        serializer.save()

    def perform_update(self, serializer):
        shop = serializer.validated_data.get('shop', serializer.instance.shop)
        assert_shop_access(self.request.user, shop.id)
        serializer.save()


class InventoryViewSet(LegacyLookupMixin, ShopScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Inventory.objects.all()
    serializer_class = InventorySerializer
    permission_classes = [IsAuthenticated]
    shop_paths = ('branch__shop_id',)

    def get_queryset(self):
        # Allow filtering by shop, branch or product (uuid or Firestore id)
        # ``product__is_active``: a soft-deleted product's stock rows used to
        # vanish with its CASCADE, so the shelf list hides them the same way.
        queryset = (
            self.scope_queryset(super().get_queryset())
            .filter(product__is_active=True)
            .select_related('branch__shop', 'product')
        )
        params = self.request.query_params
        shop_id = first_param(params, 'shop_id', 'shopId')
        branch_id = first_param(params, 'branch_id', 'branchId')
        product_id = first_param(params, 'product_id', 'productId')

        if shop_id:
            queryset = filter_by_ref(queryset, 'branch__shop_id', shop_id, Shop)
        if branch_id:
            queryset = filter_by_ref(queryset, 'branch_id', branch_id, Branch)
        if product_id:
            queryset = filter_by_ref(queryset, 'product_id', product_id, Product)

        return queryset

    def perform_create(self, serializer):
        assert_shop_access(self.request.user, serializer.validated_data['branch'].shop_id)
        serializer.save()

    def perform_update(self, serializer):
        branch = serializer.validated_data.get('branch', serializer.instance.branch)
        assert_shop_access(self.request.user, branch.shop_id)
        serializer.save()


class InventoryMovementViewSet(LegacyLookupMixin, ShopScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = InventoryMovement.objects.all().order_by('-created_at')
    serializer_class = InventoryMovementSerializer
    permission_classes = [IsAuthenticated]
    shop_paths = ('branch__shop_id',)

    def get_queryset(self):
        queryset = self.scope_queryset(super().get_queryset()).select_related(
            'product', 'branch__shop', 'user'
        )
        params = self.request.query_params
        branch_id = first_param(params, 'branch_id', 'branchId')
        product_id = first_param(params, 'product_id', 'productId')

        if branch_id:
            queryset = filter_by_ref(queryset, 'branch_id', branch_id, Branch)
        if product_id:
            queryset = filter_by_ref(queryset, 'product_id', product_id, Product)

        return queryset

    def perform_create(self, serializer):
        assert_shop_access(self.request.user, serializer.validated_data['branch'].shop_id)
        serializer.save(user=self.request.user)

    @action(detail=False, methods=['post'])
    def adjust(self, request):
        """
        Custom endpoint to trigger the atomic inventory adjustment service.

        Accepts the app's camelCase payload (``productId`` + signed ``quantity``,
        ``branchId`` optional) and the internal snake_case one:
        { 'product_id': 'uuid', 'branch_id': 'uuid', 'movement_type': 'adjustment', 'quantity': 10, 'reason': 'Manual count' }
        """
        from api.v1.serializers.products import InventoryAdjustmentSerializer
        from rest_framework.exceptions import NotFound, ValidationError as DRFValidationError

        serializer = InventoryAdjustmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data

        product = Product.objects.filter(
            id=resolve_legacy_pk(Product, data['product_id']), is_active=True
        ).first()
        if product is None:
            raise NotFound({"detail": f"Product with ID {data['product_id']} not found."})

        branch_ref = data.get('branch_id')
        if branch_ref:
            branch = Branch.objects.filter(id=resolve_legacy_pk(Branch, branch_ref)).first()
            if branch is None:
                raise NotFound({"detail": f"Branch with ID {branch_ref} not found."})
        else:
            # The app's product-only callers omit the branch: stock the product's
            # own branch, else the shop's main (or first) branch — creating a
            # Main Branch for Firestore-imported shops that never had one, so
            # initial stock is not silently dropped.
            branch = (
                product.branch
                or Branch.objects.filter(shop_id=product.shop_id, is_main=True).first()
                or Branch.objects.filter(shop_id=product.shop_id).order_by('created_at').first()
                or ensure_main_branch(product.shop)
            )

        assert_shop_access(request.user, branch.shop_id)

        try:
            inventory, movement = adjust_inventory(
                product=product,
                branch=branch,
                movement_type=data.get('movement_type') or 'adjustment',
                quantity_change=data['quantity'],
                user=request.user,
                reason=data.get('reason', '')
            )

            return Response({
                'inventory': InventorySerializer(inventory).data,
                'movement': InventoryMovementSerializer(movement).data
            }, status=status.HTTP_201_CREATED)

        except ValidationError as e:
            # Map Django core ValidationError to DRF ValidationError
            raise DRFValidationError({"detail": list(e.messages) if hasattr(e, 'messages') else str(e)})

class StockTransferViewSet(LegacyLookupMixin, ShopScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = StockTransfer.objects.all()
    serializer_class = StockTransferSerializer
    permission_classes = [IsAuthenticated]
    shop_paths = ('shop_id',)

    def get_queryset(self):
        qs = self.scope_queryset(super().get_queryset())
        shop_id = first_param(self.request.query_params, 'shop_id', 'shopId')
        if shop_id:
            qs = filter_by_ref(qs, 'shop_id', shop_id, Shop)
        return qs

    def perform_create(self, serializer):
        assert_shop_access(self.request.user, serializer.validated_data['shop'].id)
        serializer.save(created_by=self.request.user)

    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        transfer = self.get_object()
        from apps.products.services import process_stock_transfer
        from django.core.exceptions import ValidationError
        
        try:
            transfer = process_stock_transfer(transfer, user=request.user)
            return Response(StockTransferSerializer(transfer).data)
        except ValidationError as e:
            from rest_framework.exceptions import ValidationError as DRFValidationError
            raise DRFValidationError({"detail": str(e)})

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        transfer = self.get_object()
        
        if transfer.status != 'pending':
            from rest_framework.exceptions import ValidationError as DRFValidationError
            raise DRFValidationError({"detail": f"Cannot cancel transfer {transfer.id} with status {transfer.status}."})
            
        transfer.status = 'cancelled'
        transfer.save(update_fields=['status', 'updated_at'])
        
        return Response(StockTransferSerializer(transfer).data)
