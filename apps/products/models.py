from django.db import models, transaction
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.db.models.functions import Lower
# pyrefly: ignore [missing-import]
from apps.shops.models import Shop, Branch
# pyrefly: ignore [missing-import]
from apps.core.models import CoreModel
from .catalog_fields import (
    catalog_brand_key, catalog_code_key, catalog_identity, code_entries_for, fitment_key,
    variant_entries_for, variant_key_part, VARIANT_BARCODE_MAX, VARIANT_KEY_MAX, VARIANT_TYPES,
    VARIANT_VALUE_MAX,
)

class Category(CoreModel):
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name='categories')
    name = models.CharField(max_length=255)
    legacy_id = models.CharField(max_length=64, blank=True, null=True, unique=True, db_index=True)

    class Meta:
        verbose_name_plural = 'categories'
        unique_together = ('shop', 'name')
        constraints = [
            models.UniqueConstraint('shop', Lower('name'), name='uniq_category_shop_lower_name'),
        ]
    
    def __str__(self):
        return f"{self.name} ({self.shop.name})"

class MerchantCategory(CoreModel):
    """Merchant-defined category shown in the setup wizard.

    Mirrors the Firestore shops/{shopId}/merchant_categories subcollection.
    """
    STATUS_CHOICES = (('active', 'Active'), ('inactive', 'Inactive'))
    
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name='merchant_categories')
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, blank=True)
    parent = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='children')
    description = models.TextField(blank=True, null=True)
    sort_order = models.IntegerField(default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='active')
    legacy_id = models.CharField(max_length=64, blank=True, null=True, unique=True, db_index=True)
    
    class Meta:
        ordering = ['sort_order']
        verbose_name_plural = 'merchant categories'
        constraints = [
            models.UniqueConstraint(fields=['shop', 'parent', 'name'], name='uniq_merchantcat_shop_parent_name'),
            models.UniqueConstraint(fields=['shop', 'name'], condition=Q(parent__isnull=True), name='uniq_merchantcat_root_name'),
        ]
    
    def __str__(self):
        return f"{self.name} ({self.shop.name})"

class CatalogSection(CoreModel):
    """One curated shelf of the shared catalogue: phones, grocers, salon, hardware.

    Catalogue work is split between people by shop kind, so the split needs a
    row of its own rather than living in the app: ``shop_category_ids`` holds the
    setup-wizard ids of the shops this shelf is for, which is how a picker knows
    a grocer's shop should never be shown handset rows.

    ``key`` deliberately matches the existing ``MasterProduct.niche`` values.
    ``niche`` stays: serializers, the picker filter and the seeder all speak it,
    and two columns naming the same shelf is a cheaper debt than breaking a
    live tap-to-add flow.
    """

    key = models.SlugField(max_length=50, unique=True)
    name = models.CharField(max_length=100)
    name_sw = models.CharField(max_length=100, blank=True)
    shop_category_ids = models.JSONField(default=list, blank=True)
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['sort_order', 'name']
        verbose_name = 'catalogue section'
        verbose_name_plural = 'catalogue sections'

    def __str__(self):
        # English first, the way the curator's desk names it: ``name`` is the word for someone
        # deciding where a product belongs, ``name_sw`` is the merchant's pill.
        return self.name or self.name_sw


class CatalogCategory(CoreModel):
    """One allowed category name inside a catalogue section.

    ``MasterProduct.category_name`` is not decoration: tap-to-add resolves it
    into (or creates) the shop's own :class:`Category`, so a typist writing
    "Televisheni" next to another's "TV" builds two shelves in every merchant's
    shop from one product. Curators pick these rows instead of typing, which is
    what keeps one pill per real thing.

    Lowercased uniqueness per section so "Laptops" and "laptops" cannot both
    exist, the same rule :class:`Category` applies per shop.
    """

    section = models.ForeignKey(CatalogSection, on_delete=models.CASCADE, related_name='categories')
    name = models.CharField(max_length=100)
    # The Swahili label a curator and a merchant actually read on the pill. The
    # English ``name`` is what lands in the shop's own ``Category`` row on a tap,
    # so it stays the wizard's wording; the label lives here rather than in a
    # client-side table so a new vertical needs no app release to be named.
    name_sw = models.CharField(max_length=100, blank=True)
    # The details this kind of product needs: [{"key": "storage", "sw": "Hifadhi",
    # "en": "Storage", "required": true}, ...]. A phone and a bottle of oil are both
    # "products" but the questions worth asking are nothing alike, and the master row
    # holds one free-form ``attributes`` blob with no schema behind it — so the word
    # is the only place that can say what belongs in it. Empty means the vertical's
    # own default list applies (see ``apps.products.catalog_fields``); a lead edits it
    # on the desk, never in the database.
    fields = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.IntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'name']
        verbose_name = 'catalogue category'
        verbose_name_plural = 'catalogue categories'
        constraints = [
            models.UniqueConstraint('section', Lower('name'), name='uniq_catalogcat_section_lower_name'),
        ]

    def __str__(self):
        return self.name

    def label(self) -> str:
        """What a curator reads: the Swahili name, with the English key it files under.

        ``name`` stays visible because it is what lands in the merchant's own
        ``Category`` row on a tap, while ``name_sw`` is what their pill shows.
        """
        return f'{self.name_sw} ({self.name})' if self.name_sw else self.name

    def clean(self):
        """One word, two names: the English key and the Swahili label, never one alone.

        The pair is what makes this table safe to grow by hand, which is the only way it
        grows. ``name`` is the spelling a shop's own :class:`Category` row is built from when
        staff tap a catalogue row in, and ``name_sw`` is what the merchant reads on the pill.
        A word filed without its label is an English shelf standing inside a Swahili shop; a
        word whose key is itself the Swahili phrase files the same shelf twice. Checked here
        rather than only at the desk, so the admin page and any later import answer to it too.
        """
        super().clean()
        if not (self.name_sw or '').strip():
            raise ValidationError({'name_sw': (
                'Add the Swahili label merchants read on the shelf. The English name stays as '
                'the key their own shelf is filed under.'
            )})


class FitmentTarget(CoreModel):
    """What a product fits, filed as a tree instead of hidden inside a size list.

    Today the answer to "which bike is this brake shoe for" is written wherever a typist could put
    it. The rehearsal database holds 26 size entries that are not sizes at all, under 14 distinct
    model names: Masuma files ``Hiace``, ``Prado`` and ``Canter`` in ``size_options`` beside what a
    bucket would hold, and TVS files ``Boxer``, ``Super Series`` and ``Ax100`` the same way. Nothing
    else carries a fit — no product name and no attribute answer names a model — so today the
    question cannot be asked in reverse: show me every part for a Toyota Hiace, because no row says
    Hiace anywhere a query can look. A size list is also the wrong home for it: a shelf cannot carry
    both a bucket size and a vehicle, so a merchant tapping the row gets a picker of half-sizes and
    half-bikes.

    One table covers every vertical rather than vehicles alone, because the shape is the same once
    the words change: a phone case answers to ``Samsung`` then ``Galaxy A15``, a fertiliser to a crop.
    ``target_type`` names what a row is so a make and a model of the same spelling stay tellable
    apart, and a curator picks the parent rather than typing a path.

    A child belongs to its parent outright: ``Boxer`` without ``Bajaj`` answers for nothing and would
    read as a second, different Boxer, so deleting a make deletes what hangs under it. Uniqueness is
    per parent, which is what lets ``GL`` exist as a model under two makes without either being
    refused.
    """

    TYPE_CHOICES = (
        ('make', 'Make'),
        ('model', 'Model'),
        ('engine', 'Engine'),
        ('device', 'Device'),
        ('other', 'Other'),
    )

    # The vertical this tree serves. Nullable because a maker spans lanes — Toyota's parts and a
    # Toyota forklift's service are the same make in two shelves — and SET_NULL so switching a
    # lane off cannot delete the fitment list its shops rely on.
    section = models.ForeignKey(
        CatalogSection, on_delete=models.SET_NULL, null=True, blank=True, related_name='fitment_targets',
    )
    parent = models.ForeignKey(
        'self', on_delete=models.CASCADE, null=True, blank=True, related_name='children',
    )
    target_type = models.CharField(max_length=8, choices=TYPE_CHOICES, default='other')
    name = models.CharField(max_length=120)
    # ``fitment_key(name)`` written down, the way ``identity_key`` is: uniqueness is then a database
    # rule an index answers, not a read-then-write two curators a second apart both pass. Longer than
    # ``name`` because the fold rewrites units, which can add a character.
    name_key = models.CharField(max_length=240, db_index=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.IntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'name']
        verbose_name = 'fitment target'
        verbose_name_plural = 'fitment targets'
        constraints = [
            # Postgres and SQLite both treat a NULL parent as distinct, so a bare constraint over
            # (parent, type, key) would allow "Bajaj" filed twice at the top of the tree — which is
            # exactly the duplication this table exists to end. Roots get their own rule.
            models.UniqueConstraint(
                fields=['parent', 'target_type', 'name_key'], name='uniq_fitment_child_per_parent'),
            models.UniqueConstraint(
                fields=['target_type', 'name_key'], condition=Q(parent__isnull=True),
                name='uniq_fitment_root_per_type'),
        ]

    def save(self, *args, **kwargs):
        # Collapsed rather than kept as typed, which is the opposite of what ``MasterProduct.brand``
        # does and for a reason: nothing reads this column yet, the admin is its only writer, and a
        # name carrying stray spaces is shown in full wherever a curator picks a parent — so the
        # untidy spelling would be taught to everyone who touches the tree.
        self.name = ' '.join(str(self.name or '').split())
        self.name_key = fitment_key(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.parent.name} {self.name}'.strip() if self.parent_id else self.name


class Brand(CoreModel):
    """Who makes the product, filed once instead of typed onto every row.

    ``MasterProduct.brand`` is free text, so a mistyped maker is a new maker: the brand a curator
    sees suggested, the count standing on a shelf and any filter by maker all split across
    spellings of one company. This table holds each maker once and answers for it under one folded
    key. ``brand`` keeps its text — every reader of it, from tap-to-add to the importer, goes on
    working untouched — and ``brand_ref`` is the link that grows behind it.

    Rows land here through ``backfill_brands`` and the admin page, never as a side effect of
    filing a product: a maker nobody checked would put "N/A" and "Universal" on the shelf as
    companies, which is the repetition this table exists to end.
    """

    TYPE_CHOICES = (
        ('genuine', 'Genuine'),
        ('aftermarket', 'Aftermarket'),
        ('copy', 'Copy'),
        ('universal', 'Universal'),
        ('unbranded', 'Unbranded'),
    )

    # What a person reads and types; the spelling the backfill picked is the one most rows used.
    name = models.CharField(max_length=100)
    # ``catalog_brand_key(name)`` written down, the way ``identity_key`` is. Uniqueness is then a
    # database rule on an indexed column rather than a read-then-write two typists a second apart
    # both pass. Longer than ``name`` because the fold rewrites units, which can add a character.
    name_key = models.CharField(max_length=200, unique=True)
    # Whether the box carries the maker's own name. Defaulted, not guessed: a backfilled row knows
    # only how the maker is spelled, and an aftermarket part filed as genuine is a promise the
    # till cannot keep, so the correction is a curator's tap on this page.
    brand_type = models.CharField(max_length=12, choices=TYPE_CHOICES, default='genuine')
    # Who settled the kind, and when. A maker is vocabulary rather than a product row, and the audit
    # table links every entry to a row — so the trail for this decision lives on the maker itself,
    # the way a catalogue row carries who filed it and who published it. Stored as text for the same
    # reason: the answer has to outlive the account that gave it, and a lead asking "who called this
    # genuine?" months later still gets a name.
    type_set_by = models.CharField(max_length=128, blank=True, default='')
    type_set_by_email = models.CharField(max_length=255, blank=True, default='')
    type_set_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'brands'

    def save(self, *args, **kwargs):
        self.name_key = catalog_brand_key(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class MasterProduct(CoreModel):
    """Platform-wide catalogue row shared by every shop (Phase 1 tap-to-add).

    Carries identity only — name, brand, barcode, warranty — never price or
    stock: each shop keeps its own cost and margin on its own ``Product``.
    No ``legacy_id``: these rows have no Firestore history, so ``app_id()``
    falls back to the uuid and the legacy helpers still work on them.
    """

    name = models.CharField(max_length=255, db_index=True)
    brand = models.CharField(max_length=100, blank=True, db_index=True)
    # The maker as a link, sitting beside the text rather than replacing it. Nullable because a
    # row filed before this table existed — or whose spelling no Brand row answers for yet — is
    # still a product a merchant can add. ``backfill_brands`` sets it; nothing here infers it.
    brand_ref = models.ForeignKey(
        Brand, on_delete=models.SET_NULL, null=True, blank=True, related_name='master_products',
    )
    # ``catalog_identity(brand, name)`` written down instead of recomputed on every filing.
    # It is what lets the duplicate guard answer from an index rather than by walking the
    # whole table, and what the database refuses a second live row on. Kept fresh by
    # ``save()`` and backfilled by the migration that adds it.
    identity_key = models.CharField(max_length=400, blank=True, default='', db_index=True)
    # Free text, not a FK: the shop-side ``Category`` rows are per-shop, so a
    # global taxonomy FK would either force a new shared table or break that
    # isolation. The tap-to-add service resolves this name into the shop's own
    # category, the same way the AI intake apply step does.
    category_name = models.CharField(max_length=100, db_index=True)
    niche = models.CharField(max_length=50, default='electronics', db_index=True)
    section = models.ForeignKey(
        CatalogSection, on_delete=models.SET_NULL, null=True, blank=True, related_name='products',
    )
    # The shelf word this row was filed under, as a link instead of the copy in
    # ``category_name``. Text is what a rename leaves stranded: a lead retitles a word and
    # every row typed under the old one keeps the old spelling, so the same product ends up on
    # two pills in every merchant's shop. ``save()`` copies the word onto the three columns
    # today's readers already look at, so the link becomes the source without moving any of them.
    category = models.ForeignKey(
        CatalogCategory, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='master_products',
    )
    barcode = models.CharField(max_length=100, blank=True, db_index=True)
    # TextField, matching Product.image_url: the Firestore-era rows this mirrors
    # held base64 data URLs, which URLField would reject on write.
    image_url = models.TextField(blank=True, null=True)
    default_warranty = models.CharField(max_length=100, blank=True)
    # The same promise as a number, beside the text rather than replacing it. "12 months warranty" and
    # "1 year warranty" are one promise written two ways, and a sheet that carries only the prose is
    # how a filter by length of cover can never be built. Nullable: a grocery row has no warranty, and
    # ``0`` would be a claim about it.
    warranty_months = models.PositiveIntegerField(null=True, blank=True)
    requires_imei = models.BooleanField(default=False)
    attributes = models.JSONField(default=dict, blank=True, null=True)
    # The sizes and colours this one product comes in, filed here instead of as one row
    # each. An entry is ``{"value": "30L", "barcode": ""}``. The code belongs to the size
    # rather than the family because the same bucket in two sizes carries two codes and a
    # till has to find the row it scanned.
    # Empty on every row filed before variants existed, which is what keeps those rows
    # tapping in, counting and filtering exactly as they do today.
    size_options = models.JSONField(default=list, blank=True, null=True)
    colour_options = models.JSONField(default=list, blank=True, null=True)
    is_verified = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)

    # Review state. ``is_active`` stays the merchant-facing gate — the picker's
    # filter is not widened for a queue nobody has reviewed yet — so a row a
    # curator files is simply saved inactive and a lead's publish flips it on.
    # These columns say why a row is off, and who filed or turned it on.
    REVIEW_CHOICES = (
        ('pending', 'Pending review'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    )
    review_status = models.CharField(max_length=12, choices=REVIEW_CHOICES, default='approved')
    # Author and editor are stored as text, the way ``Announcement`` does it: the
    # audit trail has to outlive the account that typed the row.
    submitted_by = models.CharField(max_length=128, blank=True, default='')
    submitted_by_email = models.CharField(max_length=255, blank=True, default='')
    submitted_at = models.DateTimeField(null=True, blank=True)
    published_by = models.CharField(max_length=128, blank=True, default='')
    published_by_email = models.CharField(max_length=255, blank=True, default='')
    published_at = models.DateTimeField(null=True, blank=True)
    # Only a row typed by a signed-in person at the desk can earn anything. Rows
    # that arrived by spreadsheet, or that predate the review queue, stay False for
    # good: crediting a bulk upload would pay one name for thousands of rows nobody
    # typed. The default is what makes the money side safe — a credit exists only
    # when the filing door asks for it.
    credit_eligible = models.BooleanField(default=False)
    # How the row reached the desk: typed by hand, or read off a photo by the model.
    # It decides what the row is worth, because the platform pays OpenRouter for every
    # photo it reads. The desk's own word is not trusted — the cheaper rate is the one a
    # worker has a reason to deny — so this is set from the drafts the server handed out.
    filed_via_ai = models.BooleanField(default=False)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'master products'
        constraints = [
            # One product, one row — counting every row a merchant could be shown. A rejected
            # row sits outside the rule because the guard lets a curator re-file what a lead
            # turned down, and an empty key means nothing was typed, which is no product.
            models.UniqueConstraint(
                fields=['identity_key'],
                condition=~Q(review_status='rejected') & ~Q(identity_key=''),
                name='uniq_master_identity_while_not_rejected',
            ),
        ]

    def save(self, *args, **kwargs):
        # Derived on every write, so the column cannot fall behind the name it folds: the
        # guard, the audit scan and the database rule all read this one value.
        self.identity_key = catalog_identity(self.brand, self.name)
        # A row follows its word. These three columns are what tap-to-add, the picker's
        # filters and the shop's own ``Category`` row are built from, and they used to be
        # typed by hand — which is how one product came to hold two shelves. Written from the
        # link whenever there is one, so a lead's rename reaches the row on its next save and
        # an unlinked row keeps behaving exactly as it did before the link existed.
        if self.category_id:
            word = self.category
            self.category_name = word.name
            self.section_id = word.section_id
            self.niche = word.section.key
        super().save(*args, **kwargs)
        # A partial write means the columns these codes are read from were not touched, so the
        # index keeps the last full picture instead of a stale half of an object in memory.
        if kwargs.get('update_fields') is None:
            self.record_codes()
            self.sync_variants()

    def code_entries(self) -> list:
        """Every code printed on this row's boxes: ``[(code, scope, option_value)]``.

        The family barcode plus the code each size and colour carries, because a case of 24 and one
        bottle are different boxes. Built by the same function the filing doors and the backfill ask,
        so a row cannot claim a code at the desk that its own index then refuses.
        """
        return code_entries_for(self.barcode, self.size_options, self.colour_options)

    def record_codes(self):
        """Rebuild this row's claim on its codes, keeping another row's claim ahead of it.

        The table is an index rather than a second answer: ``barcode`` and the option lists stay
        what the desk writes and what every reader shows, and this is what the database can
        enforce about them. Codes this row no longer carries are dropped, so clearing a barcode
        releases it for the next typist instead of reserving it forever.
        """
        claims = {}
        for code, scope, option in self.code_entries():
            key = catalog_code_key(code)
            # A row carrying one code twice — the family box and a size filed with the same digits —
            # owns it once, and the family wins because it is read first.
            if key and key not in claims:
                claims[key] = (str(code).strip(), scope, option)
        with transaction.atomic():
            # A lead's rejection releases the codes that row held, exactly as the guard lets a
            # re-filing past a rejected row: without this, a curator who turns a filing down would
            # keep its box claimed forever and the honest second attempt would be refused.
            MasterProductCode.objects.filter(
                code_key__in=list(claims), master__review_status='rejected').delete()
            MasterProductCode.objects.filter(master=self).exclude(code_key__in=list(claims)).delete()
            # ``ignore_conflicts`` is the whole collision policy, so say what it costs: the row
            # keeps the code in its own columns and loses the claim here, which is why
            # ``audit_catalog_duplicates --coverage`` counts codes no claim answers for.
            MasterProductCode.objects.bulk_create(
                [MasterProductCode(master=self, code=code, code_key=key, scope=scope,
                                   option_value=option)
                 for key, (code, scope, option) in claims.items()],
                ignore_conflicts=True,
            )

    def variant_entries(self) -> list:
        """``[(type, value, value_key, barcode)]`` for every size and colour this row offers."""
        return variant_entries_for(self.size_options, self.colour_options)

    def sync_variants(self):
        """Mirror the option lists onto ``MasterProductVariant`` rows, staying a mirror.

        The desk form, the admin page and the spreadsheet all write the JSON, so this runs on every
        full save and no door has to remember it. Three rules are what keeps the copy honest while the
        JSON is still the source:

        * a value that comes back is *revived* rather than re-inserted, so a size a lead removed and
          restored keeps the row a shop's shelf may already be matched to;
        * a value that leaves goes inactive instead of vanishing, because a merchant stocked at ``20L``
          before the catalogue stopped offering it still sells at 20L;
        * nothing is invented from the product's name or its specs: only what the lists hold.
        """
        wanted = {(kind, key): (value, barcode)
                  for kind, value, key, barcode in self.variant_entries()}
        held = {(row.variant_type, row.value_key): row
                for row in MasterProductVariant.objects.filter(master_product=self)}
        with transaction.atomic():
            for (kind, key), (value, barcode) in wanted.items():
                row = held.get((kind, key))
                if row is None:
                    MasterProductVariant.objects.create(
                        master_product=self, variant_type=kind, value=value, barcode=barcode)
                    continue
                # The key cannot change — the pair it is matched on came from it — so only the
                # spelling a typist corrected and the code on the box are rewritten here.
                changed = []
                if row.value != value:
                    row.value = value
                    changed.append('value')
                if row.barcode != barcode:
                    row.barcode = barcode
                    changed.append('barcode')
                if not row.is_active:
                    row.is_active = True
                    changed.append('is_active')
                if changed:
                    row.save(update_fields=changed)
            for (kind, key), row in held.items():
                if (kind, key) not in wanted and row.is_active:
                    MasterProductVariant.objects.filter(pk=row.pk).update(is_active=False)

    def __str__(self):
        return f"{self.brand} {self.name}".strip()


class MasterProductVariant(CoreModel):
    """One size or colour a catalogue row offers, filed as a row instead of an entry in a list.

    ``size_options`` answers "what does this come in", which is all a picker has ever needed. It cannot
    answer the two questions the next slice asks — which shelf lines stand on ``30L``, and which variant
    owns the code a till just scanned — because a value inside a JSON list has no key, no index and no
    constraint on it. That is the same wall ``MasterProductCode`` hit from the other side: a size's
    barcode is only findable once it is a column somewhere the database can be asked about.

    Mirrored, not moved. Every door still writes the JSON and every reader still shows it, so a row here
    that disagrees with its own list is a bug in this table rather than a lost size. ``value_key`` is the
    fold the shelf match already runs on (``variant_key_part``), so "20L" and "20 lita" are one bucket
    here for the same reason they are one bucket on a shop's shelf.
    """

    TYPE_CHOICES = tuple((kind, kind.capitalize()) for kind in VARIANT_TYPES)

    # CASCADE, like the fits table: a variant of a product that is gone is nothing.
    master_product = models.ForeignKey(
        MasterProduct, on_delete=models.CASCADE, related_name='variants',
    )
    variant_type = models.CharField(max_length=12, choices=TYPE_CHOICES, default='size')
    # The typist's own spelling, kept exactly as ``size_options`` holds it — a shoe is "UK 43" and a
    # colour is "nyekundu", neither of which this module may canonicalise.
    value = models.CharField(max_length=VARIANT_VALUE_MAX)
    # ``variant_key_part(value)`` written down, so the rule below is an indexed database constraint
    # rather than a read-then-write two curators a second apart both pass.
    value_key = models.CharField(max_length=VARIANT_KEY_MAX, db_index=True)
    # The code printed on this bucket's own box, blank when the family barcode is the only one. It
    # duplicates what the JSON carries for exactly as long as the JSON is the source.
    barcode = models.CharField(max_length=VARIANT_BARCODE_MAX, blank=True, default='', db_index=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        # Plain ``Meta``, the way every model here declares its rules.
        ordering = ['master_product', 'variant_type', 'value']
        verbose_name = 'catalogue variant'
        verbose_name_plural = 'catalogue variants'
        constraints = [
            # One row per bucket on a product: "30L" and "30 litres" arrive at the same key, and a
            # table that held both would be the duplicate this feature exists to remove.
            models.UniqueConstraint(
                fields=['master_product', 'variant_type', 'value_key'],
                name='uniq_variant_per_row_type_and_key',
            ),
        ]

    def save(self, *args, **kwargs):
        # Collapsed and bounded the way the JSON entry was before it got here, and re-derived on every
        # write so the key cannot fall behind the word it folds.
        self.value = ' '.join(str(self.value or '').split())[:VARIANT_VALUE_MAX]
        self.value_key = variant_key_part(self.value)
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.master_product} — {self.variant_type} {self.value}'


class MasterProductCode(CoreModel):
    """One product code, with the single catalogue row that owns it.

    A manufacturer's code is globally unique on the box, so the catalogue may hold it once.
    Until now nothing could say that: the family barcode sat in a non-unique column guarded by
    a read-then-write check, and a size's code sat inside a JSON list, where no index, no
    constraint and no lookup could reach it. A code lives here once, pointed at the row and — for
    a size or a colour — at the option it belongs to, so a till's scan answers with the exact
    variant rather than the family.

    Derived data, rebuilt by ``MasterProduct.save()`` and backfilled by the migration that adds
    it. Nothing reads it to decide what a row is called, so deleting the table would cost the
    guard and the lookup while leaving every shelf standing.
    """

    SCOPE_CHOICES = (
        ('row', 'The product itself'),
        ('size', 'One size'),
        ('colour', 'One colour'),
    )
    master = models.ForeignKey(
        MasterProduct, on_delete=models.CASCADE, related_name='codes',
    )
    code = models.CharField(max_length=100)
    # ``catalog_code_key(code)`` — the spelling a scan arrives in, and what the rule below is
    # enforced on, so a code retyped with spaces or in another case cannot slip a second owner in.
    code_key = models.CharField(max_length=100, unique=True)
    scope = models.CharField(max_length=8, choices=SCOPE_CHOICES, default='row')
    option_value = models.CharField(max_length=100, blank=True, default='')

    class Meta:
        ordering = ['code']
        verbose_name_plural = 'catalogue codes'

    def __str__(self):
        return f'{self.code} → {self.master}'


class MasterProductCompatibility(CoreModel):
    """One catalogue row that fits one thing: this brake shoe is for that Boxer.

    The join the reverse question needs. A merchant asking "what do you have for a Hiace" can only
    be answered from a table that holds the pair, because the answer is currently spread across a
    size list, a product name and a free-text attribute — and a search for "Hiace" in the picker
    finds a row whose name says ``Brake Shoe``.

    Nothing is copied onto this row: it points at a product and at a target and carries the note a
    curator adds when the fit needs qualifying ("front only", "2019 up"). The master row keeps its
    own name and the target keeps its own spelling, so correcting either reaches every product
    that mentions it instead of needing each pair rewritten.

    ``is_verified`` is a curator's mark that this pair was checked, not a gate: filing a fit and
    confirming it are separate taps, because a list that only shows confirmed pairs reads as an
    empty catalogue to the first shop that asks.
    """

    master_product = models.ForeignKey(
        MasterProduct, on_delete=models.CASCADE, related_name='fitments',
    )
    # CASCADE both ways, which is the difference between this table and ``MasterProduct.brand_ref``:
    # a fit is nothing without both ends, so a retired product or a deleted target takes the claim
    # with it rather than leaving a row that points at nothing.
    fitment_target = models.ForeignKey(
        FitmentTarget, on_delete=models.CASCADE, related_name='compatible_products',
    )
    fit_note = models.TextField(blank=True)
    is_verified = models.BooleanField(default=False)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'product fit'
        verbose_name_plural = 'product fits'
        constraints = [
            # One row per pair: the same shoe filed against a bike twice would show the merchant
            # the same product twice in one answer.
            models.UniqueConstraint(fields=['master_product', 'fitment_target'],
                                    name='uniq_fit_product_target'),
        ]

    def __str__(self):
        return f'{self.master_product} fits {self.fitment_target}'


class CatalogEdit(CoreModel):
    """One attributed change to a catalogue row, with what it replaced.

    ``ActivityLog`` cannot serve here: that table is telemetry the browser posts,
    so a curator's typing would be as trustworthy as their own client. This is
    written only by the server, on the row's own write path, and it is what makes
    non-negotiable #4 (every change attributable) and the undo window real —
    ``restore/`` puts back the ``before`` snapshot rather than guessing.
    """

    ACTION_CHOICES = (
        ('created', 'Created'),
        ('edited', 'Edited'),
        ('published', 'Published'),
        ('rejected', 'Rejected'),
        ('retired', 'Switched off'),
        ('restored', 'Restored'),
        # Someone at a desk wants a word the catalogue does not carry yet: a size or colour a shop
        # stocked, or a maker and a fit a typist typed. It is an ask about the row rather than a change
        # to it: the rep's shelf and the typist's spelling are already written, and the vocabulary
        # stays the lead's to file.
        ('requested', 'Asked for a word the catalogue lacks'),
        # A fit was checked against the part rather than typed. The row itself does not change, so this
        # is the only way to see who decided a brake shoe really does go on a Hiace, and when — a claim
        # answers a customer's question the moment a shop stocks the row, and nothing gates on it.
        ('verified', 'Confirmed or turned down a fit'),
    )
    master_product = models.ForeignKey(
        MasterProduct, on_delete=models.CASCADE, related_name='edits',
    )
    editor = models.CharField(max_length=128, blank=True, default='')
    editor_email = models.CharField(max_length=255, blank=True, default='')
    action = models.CharField(max_length=12, choices=ACTION_CHOICES)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    # Where a shop's ask stands. These are columns rather than another edit because an ask is the
    # one entry in this table that expects an answer: ``before``/``after`` are what the rep said,
    # and overwriting them to record the lead's reply would erase the question a payout, a dispute
    # and a restore all read. A lead answering a size files it onto the row, which writes its own
    # ``edited`` edit beside this one, so both halves stay in the ledger and neither rewrites the other.
    ASK_CHOICES = (('open', 'Open'), ('answered', 'Answered'), ('refused', 'Refused'))
    status = models.CharField(max_length=10, choices=ASK_CHOICES, default='', blank=True)
    resolved_by = models.CharField(max_length=255, blank=True, default='')
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-created_at']
        verbose_name_plural = 'catalogue edits'

    def __str__(self):
        return f'{self.action} {self.master_product_id} by {self.editor_email or self.editor}'


class CatalogAiDraft(CoreModel):
    """One product the model read off a photo, kept so the payout can price it honestly.

    A hand-typed row and a row the camera read are not the same work: the second one
    spends the platform's OpenRouter credits. The only record of that spend is this call
    having happened, so it is written down here — one line per draft handed back — and
    the filing door looks for a match before it decides what a row is worth. A client's
    own claim can only ever move a row to the cheaper rate, never the other way.

    Rows are pruned by the same endpoint that writes them, once a filer reads a photo
    again after the window has passed.
    """

    filer = models.CharField(max_length=128, db_index=True)
    # The same folded brand+name the duplicate guard uses, so a row filed after the
    # model's answer was corrected still finds the draft it came from.
    identity = models.CharField(max_length=255, db_index=True)
    row_name = models.CharField(max_length=255, blank=True, default='')
    section = models.CharField(max_length=64, blank=True, default='')

    class Meta:
        ordering = ['-created_at']
        verbose_name_plural = 'catalogue AI drafts'

    def __str__(self):
        return f'ai draft {self.row_name or self.identity} for {self.filer}'


class CatalogCredit(CoreModel):
    """What the platform owes one person for one catalogue row it accepted.

    The rate is 10,000 TZS per 100 approved products, so a row typed by hand is worth 100
    and one the camera read is worth half that; a payout is released once a person has
    gathered a bundle, and whatever is left over waits for the next one instead of being
    thrown away.

    A credit is minted by the server at the moment a lead publishes — never by a
    client posting an amount, and never counted up afterwards. That order is the whole
    point: if the tally were recomputed at pay time, a later rate change, a re-publish
    or a withdrawn row would quietly rewrite money you already promised somebody. The
    value is stamped here instead, so a statement read in March still adds up the way
    it did in November.

    Like ``CatalogEdit``, the person is held as text rather than a link: what someone
    earned has to stay on the record after their account is gone.
    """

    STATUS_CHOICES = (
        ('open', 'Waiting for a payout'),
        ('paid', 'Paid'),
        ('void', 'Cancelled'),
    )

    # PROTECT, not CASCADE: a row that somebody is owed money for cannot be deleted
    # out from under them. The curation API already only switches rows off, so this
    # costs nothing in practice and stops an accidental hard delete erasing a debt.
    master_product = models.ForeignKey(
        MasterProduct, on_delete=models.PROTECT, related_name='credits',
    )
    earner = models.CharField(max_length=128, db_index=True)
    earner_email = models.CharField(max_length=255, blank=True, default='')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=8, default='TZS')
    status = models.CharField(max_length=8, choices=STATUS_CHOICES, default='open', db_index=True)
    # Copied from the row rather than read through it, so a credit still says who
    # accepted it and when after the row is edited or published a second time.
    filed_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.CharField(max_length=128, blank=True, default='')
    decided_by_email = models.CharField(max_length=255, blank=True, default='')
    decided_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    paid_by = models.CharField(max_length=128, blank=True, default='')
    paid_by_email = models.CharField(max_length=255, blank=True, default='')
    payment_reference = models.CharField(max_length=128, blank=True, default='')
    void_reason = models.CharField(max_length=255, blank=True, default='')
    voided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name_plural = 'catalogue credits'
        constraints = [
            # One row pays one person once, however many times it is published,
            # restored and switched off again.
            models.UniqueConstraint(
                fields=['master_product', 'earner'],
                name='unique_catalog_credit_per_row_and_person',
            ),
        ]

    def __str__(self):
        return f'{self.amount} {self.currency} to {self.earner_email or self.earner} for row {self.master_product_id}'


class Product(CoreModel):
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name='products')
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, blank=True)
    name = models.CharField(max_length=255)
    legacy_id = models.CharField(max_length=64, blank=True, null=True, unique=True, db_index=True)
    sku = models.CharField(max_length=100, blank=True)
    barcode = models.CharField(max_length=100, blank=True)
    description = models.TextField(blank=True)
    brand = models.CharField(max_length=100, blank=True)
    
    # Categorization & Hierarchy
    branch = models.ForeignKey(Branch, on_delete=models.SET_NULL, null=True, blank=True)
    marketplace_categories = models.JSONField(default=list, blank=True, null=True)
    marketplace_category_id = models.CharField(max_length=255, blank=True, null=True)
    merchant_category_id = models.CharField(max_length=255, blank=True, null=True)
    
    # Physical & Operational Specs
    condition = models.CharField(max_length=50, blank=True, null=True, choices=(
        ('new', 'New'), ('used', 'Used'), ('refurbished', 'Refurbished'), 
        ('rental', 'Rental'), ('digital', 'Digital'), ('service', 'Service')
    ))
    unit = models.CharField(max_length=100, blank=True, null=True)
    weight = models.CharField(max_length=100, blank=True, null=True)
    size = models.CharField(max_length=100, blank=True, null=True)
    color = models.CharField(max_length=100, blank=True, null=True)
    # ``variant_key_part(size)`` and the same for the colour, written on every save. The two
    # columns above keep the rep's spelling because a receipt should read the way the shop typed it;
    # these are what decides whether a tap restocks a shelf or builds a twin of it, and what a
    # database rule can be enforced on. Blank where the shop never named a variant, which is every
    # row a plain product has ever had.
    size_key = models.CharField(max_length=100, blank=True, default='', db_index=True)
    colour_key = models.CharField(max_length=100, blank=True, default='', db_index=True)
    store_location = models.CharField(max_length=100, blank=True, null=True)
    moq = models.IntegerField(default=1)
    expiry_date = models.DateField(blank=True, null=True)
    warranty = models.CharField(max_length=255, blank=True, null=True)
    status = models.CharField(max_length=50, default='active', choices=(
        ('active', 'Active'), ('inactive', 'Inactive'), ('discontinued', 'Discontinued')
    ))

    # Financials
    buying_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    selling_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    wholesale_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    prices = models.JSONField(default=list, blank=True, null=True)
    
    # Rich Media & Social Proof
    # TextField: Firestore held both Storage URLs and base64 data URLs here.
    image_url = models.TextField(blank=True, null=True)
    image_urls = models.JSONField(default=list, blank=True, null=True)
    rating = models.FloatField(default=0.0)
    review_count = models.IntegerField(default=0)
    
    # Channel Distribution Toggles
    publish_to_facebook = models.BooleanField(default=False)
    publish_to_directory = models.BooleanField(default=False)
    publish_to_delivery_app = models.BooleanField(default=False)
    # Round-robin key for the daily social poster (legacy Firestore lastPostedAt).
    last_posted_at = models.DateTimeField(blank=True, null=True)
    
    # Complex Nested Data
    attributes = models.JSONField(default=dict, blank=True, null=True)
    variants = models.JSONField(default=list, blank=True, null=True)
    tags = models.JSONField(default=list, blank=True, null=True)
    
    # Shared Master Catalog (Phase 1). Nullable, so every pre-catalog product is
    # untouched; only the tap-to-add service writes it, and the API serializer
    # keeps it read-only so a generic product PATCH cannot repoint a shop row.
    master_product = models.ForeignKey(
        MasterProduct, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='shop_products',
    )
    requires_imei = models.BooleanField(default=False)

    # B2B & Sourcing
    supplier = models.CharField(max_length=255, blank=True, null=True)
    source_product_id = models.CharField(max_length=255, blank=True, null=True)
    supplier_shop_id = models.CharField(max_length=255, blank=True, null=True)
    
    is_active = models.BooleanField(default=True)

    class Meta:
        # Plain ``Meta``, the way every model here declares its rules: inheriting ``CoreModel.Meta``
        # would copy ``abstract = True`` onto a real table.
        constraints = [
            # One shop, one shelf line per catalogue row and variant. The tap already aims at the
            # line it should restock, so what this refuses is the case a look-then-write can never
            # catch: two reps tapping one bucket a second apart, which leaves two rows of stock for
            # one product and a till counting the same five buckets twice. A retired line sits
            # outside the rule because re-tapping after a soft delete is meant to start a fresh one,
            # and a row with no catalogue link sits outside it too, because a merchant typing their
            # own product has nothing here to be a twin of.
            models.UniqueConstraint(
                fields=['shop', 'master_product', 'size_key', 'colour_key'],
                condition=Q(is_active=True) & ~Q(master_product__isnull=True),
                name='uniq_shelf_line_per_shop_row_and_variant',
            ),
        ]

    def save(self, *args, **kwargs):
        # Derived on every write, the way a master row keeps its own identity key fresh: the tap's
        # match and the uniqueness rule read these, so they cannot be allowed to fall behind the
        # spelling a rep typed.
        self.size_key = variant_key_part(self.size or '')
        self.colour_key = variant_key_part(self.color or '')
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

class Inventory(CoreModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='inventory')
    branch = models.ForeignKey(Branch, on_delete=models.CASCADE, related_name='inventory')
    quantity = models.IntegerField(default=0)
    allocated_qty = models.IntegerField(default=0)
    low_stock_threshold = models.IntegerField(default=5)
    location = models.CharField(max_length=255, blank=True, null=True)
    
    class Meta:
        unique_together = ('product', 'branch')

class InventoryMovement(CoreModel):
    MOVEMENT_TYPES = (
        ('in', 'Stock In'),
        ('out', 'Stock Out'),
        ('sale', 'Sale'),
        ('transfer', 'Transfer'),
        ('adjustment', 'Adjustment'),
    )
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    branch = models.ForeignKey(Branch, on_delete=models.CASCADE)
    movement_type = models.CharField(max_length=20, choices=MOVEMENT_TYPES)
    quantity_changed = models.IntegerField()
    previous_qty = models.IntegerField(default=0)
    new_qty = models.IntegerField(default=0)
    reason = models.CharField(max_length=255, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')

class InventorySerialItem(CoreModel):
    """One physical unit, tracked by IMEI or serial number, inside one shop.

    Shop-scoped rather than catalogue-scoped: the same ``MasterProduct`` has
    different devices in different shops, and stock itself is already keyed by
    (product, branch) in :class:`Inventory`. The POS checkout links a unit to its
    sale line (``sale_item``) when the cashier scans it; a voided sale puts the
    unit back on the shelf.
    """

    STATUS_CHOICES = (
        ('in_stock', 'In Stock'),
        ('sold', 'Sold'),
        ('reserved', 'Reserved'),
        ('returned', 'Returned'),
        ('damaged', 'Damaged'),
    )

    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name='serial_items')
    # PROTECT, not CASCADE: a sold unit is the warranty and theft record for a
    # device that left the shop months ago. Deleting the product row must not
    # take that history with it — the API soft-deletes products instead (see
    # ``ProductViewSet.perform_destroy``), and this constraint is what makes a
    # hard delete fail loudly rather than silently erase the audit trail.
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='serial_items')
    branch = models.ForeignKey(
        Branch, on_delete=models.SET_NULL, null=True, blank=True, related_name='serial_items'
    )
    imei_number = models.CharField(max_length=100, db_index=True)
    additional_imei_numbers = models.JSONField(default=list, blank=True)
    serial_number = models.CharField(max_length=100, blank=True, db_index=True)
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default='in_stock', db_index=True
    )
    #: Set only once a future checkout links the unit to a sale line; the
    #: product itself stays named because SaleItem already snapshots its name.
    sale_item = models.ForeignKey(
        'sales.SaleItem', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='serial_items',
    )
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            # A device that is on the shelf cannot be registered twice. Blank
            # IMEIs (serial-only items) are excluded or every one of them would
            # collide with the next.
            models.UniqueConstraint(
                fields=['shop', 'imei_number'],
                condition=Q(status='in_stock') & ~Q(imei_number=''),
                name='uniq_serial_imei_in_stock_per_shop',
            ),
        ]

    def __str__(self):
        return f"{self.imei_number or self.serial_number} ({self.get_status_display()})"


class StockTransfer(CoreModel):
    STATUS_CHOICES = (
        ('pending', 'Pending'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
    )
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name='stock_transfers')
    from_branch = models.ForeignKey(Branch, on_delete=models.CASCADE, related_name='transfers_out')
    to_branch = models.ForeignKey(Branch, on_delete=models.CASCADE, related_name='transfers_in')
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    quantity = models.IntegerField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    notes = models.TextField(blank=True, null=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    completed_at = models.DateTimeField(null=True, blank=True)
    
    def __str__(self):
        return f"Transfer {self.quantity} of {self.product.name} from {self.from_branch.name} to {self.to_branch.name}"


class B2BStockTransfer(CoreModel):
    """Wholesale→retail stock transfer between two DIFFERENT shops (spec Part 2).

    In-shop branch moves stay on :class:`StockTransfer`. Here the buyer's stock
    is quarantined in ``pending`` until they confirm; confirmation (complete) or
    cancellation (restock) is the only way out — handled with row locks in
    ``apps.products.b2b_services``.
    """
    STATUS_CHOICES = (
        ('pending', 'Pending'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
    )
    SOURCE_CHOICES = (
        ('manual', 'Manual dispatch'),
        ('sale', 'Point-of-sale delivery'),
    )
    from_shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name='b2b_transfers_out')
    to_shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name='b2b_transfers_in')
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default='manual', db_index=True)
    sale = models.ForeignKey(
        'sales.Sale', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='b2b_delivery_manifests',
        help_text='Set when the manifest was staged automatically from a POS sale; stock was already deducted by that sale.',
    )
    from_branch = models.ForeignKey(Branch, on_delete=models.PROTECT, related_name='b2b_transfers_out')
    to_branch = models.ForeignKey(
        Branch, on_delete=models.PROTECT, null=True, blank=True, related_name='b2b_transfers_in',
        help_text='Optional; the buyer defaults to their main (or first) branch.',
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True)
    reference = models.CharField(max_length=128, blank=True, default='')
    note = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='b2b_transfers_created')
    completed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='b2b_transfers_completed')
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(from_shop=models.F('to_shop')),
                name='b2b_transfer_shops_differ',
            ),
        ]

    def __str__(self):
        return f"B2B {self.get_status_display()}: {self.from_shop.name} -> {self.to_shop.name}"


class B2BStockTransferItem(CoreModel):
    """One line on a B2B transfer.

    Sender-side product is nullable so history survives a deleted catalogue row;
    ``product_name``/``sku``/``barcode``/``unit`` snapshot the sender's labels at
    dispatch time. Manual transfers are mapped by the buyer before completion;
    sale-sourced manifests may instead be accepted in one tap, which auto-matches
    these snapshots against the buyer's catalogue and creates missing products.
    """
    transfer = models.ForeignKey(B2BStockTransfer, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name='b2b_transfer_items_sent')
    product_name = models.CharField(max_length=255)
    sku = models.CharField(max_length=100, blank=True, default='')
    barcode = models.CharField(max_length=100, blank=True, default='')
    unit = models.CharField(max_length=100, blank=True, default='pcs')
    quantity = models.IntegerField()
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    mapped_product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='b2b_transfer_items_mapped',
        help_text='Buyer-side choice: the receiving product this line lands on at completion.',
    )
    received_product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name='b2b_transfer_items_received')

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f"{self.quantity} x {self.product_name}"
