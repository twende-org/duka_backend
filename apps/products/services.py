from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import IntegrityError, transaction
from django.core.exceptions import ValidationError
from django.utils import timezone
from .models import Inventory, InventoryMovement, MasterProduct, Product, Branch, Category, InventorySerialItem
from .catalog_fields import fold_measures, name_anchor, product_columns_from_specs


def catalog_identity(brand, name) -> str:
    """Brand and name folded to one spelling: "TECNO  spark 20" meets "Tecno Spark 20".

    The duplicate scan, the curator form and the spreadsheet importer all answer
    the same question — "is this row already in the catalogue?" — so they share one
    rule. Two spellings of it is how a row passes one gate and fails the next.

    Two things beyond case and spacing make a row a duplicate rather than a product: the size
    written more than one way ("Ndoo 20L", "Ndoo lita 20") and the words written in a different
    order. Both are folded away here, and only here, so the guard cannot decide one way on the
    typing form and another way on the importer.
    """
    return ' '.join(sorted(fold_measures(f'{brand or ""} {name or ""}').split()))


def catalog_name_clash(name, brand, exclude=None):
    """An existing row that is this same product under another spelling.

    Rejected rows do not clash — a lead who turned one down may file it again —
    while pending rows do, so two typists cannot queue one product twice.
    """
    folded = catalog_identity(brand, name)
    if not folded:
        return None
    # The scan is narrowed by one shared word rather than by the whole name: an exact-name
    # lookup would miss "Ndoo 20 Litres" against a stored "Ndoo 20L", which is the drift this
    # guard exists to catch. The folded comparison below is what decides, so the wider net
    # costs a scan over a short table on the filing path and never a wrong answer.
    tidy = ' '.join(str(name).split())
    anchor = name_anchor(tidy)
    rows = (
        MasterProduct.objects.filter(name__icontains=anchor) if anchor
        else MasterProduct.objects.filter(name__iexact=tidy)
    )
    rows = rows.exclude(review_status='rejected')
    if exclude is not None and getattr(exclude, 'pk', None) is not None:
        rows = rows.exclude(pk=exclude.pk)
    return next((row for row in rows if catalog_identity(row.brand, row.name) == folded), None)


def catalog_barcode_clash(barcode, exclude=None):
    """The other row already carrying this code, if any. Blank codes never clash."""
    code = str(barcode or '').strip()
    if not code:
        return None
    rows = MasterProduct.objects.filter(barcode=code).exclude(review_status='rejected')
    if exclude is not None and getattr(exclude, 'pk', None) is not None:
        rows = rows.exclude(pk=exclude.pk)
    return rows.first()


def catalog_clash_payload(row, reason: str, *, typed_name=None):
    """How a collision is reported to the desk: what it hits, and where that row stands.

    The photo reader and the typing form answer the same question, so they send the same
    shape back. A second builder is how one door ends up promising a warning the other
    never gives.
    """
    if row is None:
        return None
    payload = {
        'reason': reason,
        'rowId': str(row.pk),
        'rowName': str(row).strip(),
        'reviewStatus': row.review_status,
    }
    if typed_name is not None:
        # Someone who wrote "Ndoo 20 Litres" has to be told the catalogue's own spelling; someone
        # who typed it identically is holding a real duplicate and needs that row in front of them.
        payload['sameSpelling'] = (
            ' '.join(str(typed_name).split()).lower()
            == ' '.join(str(row.name).split()).lower()
        )
    return payload


#: What one catalogue change is recorded as, and what ``restore`` puts back.
CATALOG_SNAPSHOT_FIELDS = (
    'name', 'brand', 'category_name', 'niche', 'section', 'barcode', 'image_url',
    'default_warranty', 'requires_imei', 'attributes', 'is_active', 'review_status',
)


def catalog_snapshot(row) -> dict:
    """The row's curatable state, for the audit trail and for an undo."""
    snap = {}
    for field in CATALOG_SNAPSHOT_FIELDS:
        value = getattr(row, field, None)
        snap[field] = str(value.pk) if field == 'section' and value is not None else value
    return snap


def log_catalog_edit(row, user, action, before, after):
    """One attributed row in the catalogue's own trail — written by the server only.

    ``ActivityLog`` is browser-posted telemetry, so it could not carry this: the
    person doing the typing would be the one reporting it. The editor is stored as
    id plus email because the trail has to outlive the account, and a lead asking
    "who filed this?" months later still gets an answer.
    """
    from .models import CatalogEdit

    return CatalogEdit.objects.create(
        master_product=row,
        editor=str(getattr(user, 'pk', '') or ''),
        editor_email=getattr(user, 'email', '') or getattr(user, 'username', '') or '',
        action=action,
        before=before or {},
        after=after or {},
    )


# What the platform pays its typists: 10,000 TZS for every 100 products a lead accepts,
# so one accepted row typed by hand is worth 100. A row the model read off a photo pays
# half — 5,000 a bundle, 50 a row — because the platform bought the OpenRouter call that
# produced it. Every number reads from settings so a rate can move without a migration.
# The amount a credit carries never changes after it is minted: an old statement has to
# keep adding up the way it did the day it was written.
CATALOG_PAYOUT_BUNDLE_ROWS = max(1, int(getattr(settings, 'CATALOG_PAYOUT_BUNDLE_ROWS', 100)))
CATALOG_PAYOUT_BUNDLE_TZS = Decimal(str(getattr(settings, 'CATALOG_PAYOUT_BUNDLE_TZS', '10000')))
CATALOG_AI_PAYOUT_BUNDLE_TZS = Decimal(str(getattr(settings, 'CATALOG_AI_PAYOUT_BUNDLE_TZS', '5000')))
CATALOG_PAYOUT_CURRENCY = getattr(settings, 'CATALOG_PAYOUT_CURRENCY', 'TZS')
CATALOG_AI_MATCH_HOURS = max(1, int(getattr(settings, 'CATALOG_AI_MATCH_HOURS', 24)))
CATALOG_CREDIT_VALUE = (
    CATALOG_PAYOUT_BUNDLE_TZS / Decimal(CATALOG_PAYOUT_BUNDLE_ROWS)
).quantize(Decimal('0.01'))
CATALOG_AI_CREDIT_VALUE = (
    CATALOG_AI_PAYOUT_BUNDLE_TZS / Decimal(CATALOG_PAYOUT_BUNDLE_ROWS)
).quantize(Decimal('0.01'))


def credit_value_for(row):
    """What one accepted row is worth: half for a row the model read, full for typing.

    Read off the row, never off the caller, and stamped onto the credit when the money is
    minted — so a rate changed next month cannot rewrite what a past row was promised.
    """
    return CATALOG_AI_CREDIT_VALUE if getattr(row, 'filed_via_ai', False) else CATALOG_CREDIT_VALUE


def bundle_split(count):
    """How many whole bundles accepted rows make, and how many are left waiting."""
    whole = int(count) // CATALOG_PAYOUT_BUNDLE_ROWS
    return whole, int(count) - whole * CATALOG_PAYOUT_BUNDLE_ROWS


def record_ai_drafts(user, drafts, section=''):
    """Write down what the model just read, so the filing door can price it later.

    The photo endpoint is otherwise read-only, and a rate that depends on whether the
    camera was used needs the platform's own memory of the call rather than the client's
    account of it. Old lines for the same filer are cleared here, which is what keeps the
    table from growing on every shelf photo forever.
    """
    from .models import CatalogAiDraft

    filer = str(getattr(user, 'pk', '') or '')
    if not filer or not drafts:
        return 0
    stale = timezone.now() - timedelta(hours=CATALOG_AI_MATCH_HOURS)
    CatalogAiDraft.objects.filter(filer=filer, created_at__lt=stale).delete()
    CatalogAiDraft.objects.bulk_create([
        CatalogAiDraft(
            filer=filer,
            identity=catalog_identity(draft.get('brand'), draft.get('name')),
            row_name=str(draft.get('name') or '')[:255],
            section=(draft.get('sectionKey') or section or '')[:64],
        )
        for draft in drafts
    ])
    return len(drafts)


def came_from_ai(user, brand, name, declared=False):
    """Whether this row is one the model read rather than one somebody typed.

    The platform's own record decides, matched on the folded brand+name the duplicate
    guard uses, so a typist who corrects the model's spelling still gets the photo rate
    and cannot dodge it by retyping. Declaring it from the desk is honoured too — that
    claim can only move a row to the cheaper rate, never to the dearer one.
    """
    from .models import CatalogAiDraft

    filer = str(getattr(user, 'pk', '') or '')
    if not filer:
        return False
    recent = CatalogAiDraft.objects.filter(
        filer=filer, created_at__gte=timezone.now() - timedelta(hours=CATALOG_AI_MATCH_HOURS),
    )
    if declared:
        return recent.exists()
    return recent.filter(identity=catalog_identity(brand, name)).exists()


def grant_catalog_credit(row, lead):
    """Record what is owed for one row a lead has just accepted.

    Only the publish door calls this and the sum is worked out here, never accepted
    from a client. Four cases owe nothing, each one a way a piecework scheme leaks
    money if it is left to luck:

    * the row did not come off the typing desk — a spreadsheet upload of two thousand
      rows would otherwise pay one name for every one of them;
    * nobody's name is on it, which is true of every row filed before the queue existed;
    * the approver is the filer: a lead is already blocked from that, a superuser is not;
    * the row was accepted before, so a second publish is not a second payday.

    The amount follows the row: typing pays full, a row the camera read pays half,
    because the platform bought the model call.
    """
    from .models import CatalogCredit

    if not row.credit_eligible or not row.submitted_by:
        return None
    if row.submitted_by == str(getattr(lead, 'pk', '')):
        return None

    credit, created = CatalogCredit.objects.get_or_create(
        master_product=row,
        earner=row.submitted_by,
        defaults={
            'earner_email': row.submitted_by_email,
            'amount': credit_value_for(row),
            'currency': CATALOG_PAYOUT_CURRENCY,
            'filed_at': row.submitted_at,
            'decided_by': str(getattr(lead, 'pk', '') or ''),
            'decided_by_email': getattr(lead, 'email', '') or getattr(lead, 'username', '') or '',
            'decided_at': row.published_at or timezone.now(),
        },
    )
    if created:
        return credit
    if credit.status == 'void':
        # A lead who turns a row down and then accepts it after all owes the same money
        # they cancelled — one row is still one payday, but a late approval must not be
        # an unpaid one. Paid credits are never touched from here.
        credit.status = 'open'
        credit.void_reason = ''
        credit.voided_at = None
        credit.decided_by = str(getattr(lead, 'pk', '') or '')
        credit.decided_by_email = getattr(lead, 'email', '') or getattr(lead, 'username', '') or ''
        credit.decided_at = row.published_at or timezone.now()
        credit.save(update_fields=[
            'status', 'void_reason', 'voided_at', 'decided_by', 'decided_by_email',
            'decided_at', 'updated_at',
        ])
        return credit
    return None


def payout_rate():
    """The rate as it stands today, for whoever is being told about their money.

    Returned with every board so a statement is never read against a rate the reader
    has to guess at. It describes today's rule only — the rows themselves carry the
    amount they were minted at.
    """
    return {
        'bundleRows': CATALOG_PAYOUT_BUNDLE_ROWS,
        'bundleAmount': float(CATALOG_PAYOUT_BUNDLE_TZS),
        'rowValue': float(CATALOG_CREDIT_VALUE),
        'aiBundleAmount': float(CATALOG_AI_PAYOUT_BUNDLE_TZS),
        'aiRowValue': float(CATALOG_AI_CREDIT_VALUE),
        'currency': CATALOG_PAYOUT_CURRENCY,
    }


def typed_work(earners, days=0):
    """How much each person has typed at the desk, whatever became of it.

    Rows that arrived by spreadsheet are left out: they earned nobody anything and
    counting them would show a typist a pile of "work" that can never turn into money.
    """
    from django.db.models import Case, Count, When

    out = {}
    refs = [str(ref) for ref in earners if ref]
    if not refs:
        return out
    typed = MasterProduct.objects.filter(submitted_by__in=refs, credit_eligible=True)
    if days > 0:
        typed = typed.filter(submitted_at__gte=timezone.now() - timedelta(days=days))
    for stat in typed.values('submitted_by').annotate(
        filed=Count('pk'),
        accepted=Count(Case(When(review_status='approved', then=1))),
        waiting=Count(Case(When(review_status='pending', then=1))),
        turned_down=Count(Case(When(review_status='rejected', then=1))),
        from_ai=Count(Case(When(filed_via_ai=True, then=1))),
    ):
        out[stat['submitted_by']] = stat
    return out


def payout_board(credits, days=0, row_limit=2000):
    """Turn a credit queryset into the payout board: one line per person, plus the rows.

    One function fills both boards the platform shows — the owner's, over the whole
    team, and a typist's, over their own rows alone — because the number a typist sees
    on their desk has to be the number the owner pays, to the row. Callers filter the
    queryset; nothing here decides who is allowed to ask.

    The totals are summed by the database over every row a person has, so the money
    cannot be quietly cut short by a page size. Only the statement underneath is
    limited, and to the newest rows, which are the ones anyone reads first.

    The filed counts come from the catalogue rows themselves rather than the credits,
    so the gap between "what I typed" and "what I am owed" is visible instead of
    implied: a typist shown 61 filed and 51 owed can see the ten still sitting with a lead.
    """
    from django.db.models import Count, Max, Q, Sum

    people = {}
    for stat in credits.values('earner').annotate(
        email=Max('earner_email'),
        open_count=Count('pk', filter=Q(status='open')),
        paid_count=Count('pk', filter=Q(status='paid')),
        void_count=Count('pk', filter=Q(status='void')),
        open_ai=Count('pk', filter=Q(status='open', master_product__filed_via_ai=True)),
        open_sum=Sum('amount', filter=Q(status='open')),
        paid_sum=Sum('amount', filter=Q(status='paid')),
        void_sum=Sum('amount', filter=Q(status='void')),
    ):
        people[str(stat['earner'])] = {
            'earner': stat['earner'],
            'earnerEmail': stat['email'] or '',
            'open': stat['open_count'],
            'paid': stat['paid_count'],
            'void': stat['void_count'],
            # Unpaid rows split by how they were made, because the two kinds are worth
            # different money and a total that mixes them invites an argument.
            'openAi': stat['open_ai'],
            'openManual': stat['open_count'] - stat['open_ai'],
            'openAmount': float(stat['open_sum'] or 0),
            'paidAmount': float(stat['paid_sum'] or 0),
            'voidAmount': float(stat['void_sum'] or 0),
        }

    filed_work = typed_work(list(people.keys()), days=days)

    lines = []
    for ref, tally in people.items():
        whole, remainder = bundle_split(tally['open'])
        work = filed_work.get(ref, {})
        lines.append({
            **tally,
            'filed': work.get('filed', 0),
            'filedAi': work.get('from_ai', 0),
            'accepted': work.get('accepted', 0),
            'waitingReview': work.get('waiting', 0),
            'turnedDown': work.get('turned_down', 0),
            'bundlesReady': whole,
            'waitingRows': remainder,
            'nextBundleIn': CATALOG_PAYOUT_BUNDLE_ROWS - remainder,
        })
    lines.sort(key=lambda line: (-line['openAmount'], line['earnerEmail'] or line['earner']))

    rows = [{
        'id': str(credit.pk),
        'earner': credit.earner,
        'earnerEmail': credit.earner_email,
        'amount': float(credit.amount),
        'currency': credit.currency,
        'status': credit.status,
        'masterProductId': str(credit.master_product_id),
        'rowName': str(credit.master_product),
        'viaAi': bool(getattr(credit.master_product, 'filed_via_ai', False)),
        'filedAt': credit.filed_at,
        'decidedAt': credit.decided_at,
        'decidedByEmail': credit.decided_by_email,
        'paidAt': credit.paid_at,
        'paymentReference': credit.payment_reference,
        'voidReason': credit.void_reason,
        'createdAt': credit.created_at,
    } for credit in credits.select_related('master_product').order_by('-created_at')[:row_limit]]

    return {'people': lines, 'credits': rows}


def void_catalog_credits(row, user, reason):
    """Cancel whatever is still unpaid when a lead withdraws their approval.

    Paid money is left alone and settled by hand: clawing it back with a silent
    database edit is how a statement stops matching the till. Rows that were merely
    switched off do not reach here, because switching a shelf is housekeeping and not
    a verdict on somebody's typing.
    """
    from .models import CatalogCredit

    return CatalogCredit.objects.filter(master_product=row, status='open').update(
        status='void',
        void_reason=reason,
        voided_at=timezone.now(),
        updated_at=timezone.now(),
        decided_by=str(getattr(user, 'pk', '') or ''),
        decided_by_email=getattr(user, 'email', '') or getattr(user, 'username', '') or '',
    )


def _import_decimal(value):
    """Coerce an Excel cell ('1,500', 1500, '1500.00') into a Decimal, or None."""
    if value is None or value == '':
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value).strip().replace(',', ''))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"'{value}' is not a valid number.")


def _import_quantity(value):
    """Coerce an Excel stock cell into a non-negative whole number, or None."""
    if value is None or value == '':
        return None
    try:
        quantity = Decimal(str(value).strip().replace(',', ''))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"'{value}' is not a valid quantity.")
    if quantity != quantity.to_integral_value():
        raise ValidationError(f"Quantity '{value}' must be a whole number.")
    quantity = int(quantity)
    if quantity < 0:
        raise ValidationError("Quantity cannot be negative.")
    return quantity

def adjust_inventory(product, branch, movement_type, quantity_change, user=None, reason=""):
    """
    Atomically adjusts the inventory quantity and creates a movement ledger record.
    
    :param product: Product instance
    :param branch: Branch instance
    :param movement_type: string ('in', 'out', 'sale', 'transfer', 'adjustment')
    :param quantity_change: int (delta, e.g., 5 for 'in', -2 for 'out')
    :param user: User instance making the change
    :param reason: string reason for the change
    """
    with transaction.atomic():
        # Lock the inventory row to prevent race conditions
        inventory, created = Inventory.objects.select_for_update().get_or_create(
            product=product,
            branch=branch,
            defaults={'quantity': 0, 'allocated_qty': 0}
        )
        
        previous_qty = inventory.quantity
        new_qty = previous_qty + quantity_change
        
        if new_qty < 0:
            raise ValidationError(f"Insufficient stock for product {product.name}. Current: {previous_qty}, Requested: {-quantity_change}")
            
        inventory.quantity = new_qty
        inventory.save(update_fields=['quantity', 'updated_at'])
        
        # Create immutable ledger record
        movement = InventoryMovement.objects.create(
            product=product,
            branch=branch,
            movement_type=movement_type,
            quantity_changed=quantity_change,
            previous_qty=previous_qty,
            new_qty=new_qty,
            reason=reason,
            user=user
        )
        
        return inventory, movement

def process_stock_transfer(transfer, user=None):
    """
    Atomically processes a stock transfer by moving inventory from the source branch
    to the destination branch. Marks the transfer as completed.
    
    :param transfer: StockTransfer instance in 'pending' status
    :param user: User instance processing the transfer
    """
    from django.utils import timezone
    
    if transfer.status != 'pending':
        raise ValidationError(f"Cannot process transfer {transfer.id} with status {transfer.status}.")
        
    with transaction.atomic():
        # Deduct from source branch
        adjust_inventory(
            product=transfer.product,
            branch=transfer.from_branch,
            movement_type='transfer',
            quantity_change=-transfer.quantity,
            user=user,
            reason=f"Stock transfer {transfer.id} to {transfer.to_branch.name}"
        )
        
        # Add to destination branch
        adjust_inventory(
            product=transfer.product,
            branch=transfer.to_branch,
            movement_type='transfer',
            quantity_change=transfer.quantity,
            user=user,
            reason=f"Stock transfer {transfer.id} from {transfer.from_branch.name}"
        )
        
        transfer.status = 'completed'
        transfer.completed_at = timezone.now()
        transfer.save(update_fields=['status', 'completed_at', 'updated_at'])
        
        return transfer


def bulk_import_products(shop, rows, user=None, branch=None):
    """
    Apply an Excel-import batch of product rows to the live tables.

    Each row matches an existing product of the shop — barcode first, then a
    case-insensitive name match, mirroring the intake apply — and refreshes the
    fields the row carries (empty cells leave existing values untouched);
    unmatched rows become new products. A numeric ``quantity`` is treated as
    the counted stock and enters through :func:`adjust_inventory`, so every
    change lands in the movement ledger (reason ``Excel import``).

    Rows are processed independently (one transaction each): a bad row is
    reported and skipped without rolling back the rest.

    :param shop: Shop instance the import belongs to
    :param rows: list of dicts with optional name/barcode/sku/category/unit/
                 buyingPrice/sellingPrice/quantity keys (camelCase Excel headers)
    :param user: User performing the import
    :param branch: Branch to stock; defaults to the shop's main (or first) branch
    :returns: (summary dict, per-row result list)
    """
    if branch is None:
        branch = (
            Branch.objects.filter(shop=shop, is_main=True).first()
            or Branch.objects.filter(shop=shop).order_by('created_at').first()
        )
    if branch is None:
        raise ValidationError('This shop has no branch to stock; create one first.')

    from apps.core.legacy import app_id

    results = []
    created = updated = errors = stock_changes = 0

    for index, row in enumerate(rows, start=1):
        name = str(row.get('name') or '').strip()
        result = {'row': index, 'name': name, 'status': 'error'}
        if not name:
            result['message'] = 'Name is required.'
            results.append(result)
            errors += 1
            continue

        try:
            with transaction.atomic():
                buying_price = _import_decimal(row.get('buyingPrice'))
                selling_price = _import_decimal(row.get('sellingPrice'))
                quantity = _import_quantity(row.get('quantity'))
                barcode = str(row.get('barcode') or '').strip()
                sku = str(row.get('sku') or '').strip()
                unit = str(row.get('unit') or '').strip()
                category_name = str(row.get('category') or '').strip()

                product = None
                # Matching skips soft-deleted rows, as a Firestore import did:
                # a deleted barcode re-imports as a fresh product, it does not
                # silently restock a row the merchant removed from the shelves.
                if barcode:
                    product = Product.objects.filter(shop=shop, barcode=barcode, is_active=True).first()
                if product is None:
                    product = Product.objects.filter(shop=shop, name__iexact=name, is_active=True).first()

                category = None
                if category_name:
                    category, _ = Category.objects.get_or_create(
                        shop=shop, name__iexact=category_name[:255],
                        defaults={'name': category_name[:255]})

                if product is None:
                    product = Product.objects.create(
                        shop=shop,
                        branch=branch,
                        category=category,
                        name=name[:255],
                        unit=unit or 'pcs',
                        barcode=barcode,
                        sku=sku,
                        buying_price=buying_price if buying_price is not None else Decimal('0'),
                        selling_price=selling_price if selling_price is not None else Decimal('0'),
                    )
                    result['status'] = 'created'
                    created += 1
                else:
                    changed = []
                    if buying_price is not None:
                        product.buying_price = buying_price
                        changed.append('buying_price')
                    if selling_price is not None:
                        product.selling_price = selling_price
                        changed.append('selling_price')
                    if unit:
                        product.unit = unit
                        changed.append('unit')
                    if barcode:
                        product.barcode = barcode
                        changed.append('barcode')
                    if sku:
                        product.sku = sku
                        changed.append('sku')
                    if category and product.category_id is None:
                        product.category = category
                        changed.append('category')
                    if changed:
                        product.save(update_fields=changed + ['updated_at'])
                    result['status'] = 'updated'
                    updated += 1

                if quantity is not None:
                    inventory = Inventory.objects.filter(product=product, branch=branch).first()
                    current = inventory.quantity if inventory else 0
                    delta = quantity - current
                    if delta != 0:
                        adjust_inventory(
                            product,
                            branch,
                            'in' if delta > 0 else 'adjustment',
                            delta,
                            user=user,
                            reason='Excel import',
                        )
                        stock_changes += 1

                result['productId'] = app_id(product)
                results.append(result)
        except (ValidationError, IntegrityError) as exc:
            result['message'] = '; '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
            results.append(result)
            errors += 1

    summary = {
        'total': len(rows),
        'created': created,
        'updated': updated,
        'errors': errors,
        'stockChanges': stock_changes,
    }
    return summary, results


# ---------------------------------------------------------------------------
# Shared master catalogue (Phase 1: tap-to-add) and per-unit IMEI tracking
# ---------------------------------------------------------------------------

TAP_TO_ADD_REASON = 'Tap-to-Add Catalog Onboarding'
SERIAL_REGISTRATION_REASON = 'Serial/IMEI registration'


def _catalog_branch(shop, branch=None):
    """Branch catalogue stock lands on: the caller's, else main, else the oldest.

    Same rule ``bulk_import_products`` and the intake apply already use, so a
    Firestore-imported shop with no branch rows behaves identically here. A
    branch is checked against the shop before anything is written: ``branchId``
    arrives from the client, and stocking another shop's branch would be a
    cross-tenant write the app-level scoping elsewhere would never catch.
    """
    if branch is not None:
        if branch.shop_id != shop.id:
            raise ValidationError('This branch does not belong to that shop.')
        return branch
    return (
        Branch.objects.filter(shop=shop, is_main=True).first()
        or Branch.objects.filter(shop=shop).order_by('created_at').first()
    )


def clean_imeis(raw):
    """Trim and de-duplicate one item's IMEI list, keeping input order.

    Also used by the POS checkout, where the cashier's scan list arrives the same
    way and must collapse the same way before it is counted against a line.
    """
    seen = []
    for value in raw or []:
        imei = str(value or '').strip()
        if imei and imei not in seen:
            seen.append(imei)
    return seen


def unit_imeis(unit):
    """Every IMEI on one physical device, with the primary first."""
    return clean_imeis([unit.imei_number, *(unit.additional_imei_numbers or [])])


def _clean_serial_entry(entry):
    imei = str(entry.get('imei_number') or '').strip()
    serial = str(entry.get('serial_number') or '').strip()
    extras = clean_imeis(entry.get('additional_imei_numbers'))
    if not imei and extras:
        imei, extras = extras[0], extras[1:]
    if not imei and not serial:
        raise ValidationError('Each unit needs an IMEI number or a serial number.')
    return {
        'imei_number': imei[:100],
        'additional_imei_numbers': [code[:100] for code in extras if code != imei],
        'serial_number': serial[:100],
        'notes': str(entry.get('notes') or ''),
    }


def _reject_taken_imeis(shop, imeis):
    """Raise when any IMEI is already sitting on this shop's shelf.

    One query for the whole batch: the DB constraint would also catch these, but
    it reports the last row written, not the numbers the merchant should fix.
    """
    if not imeis:
        return
    wanted = set(imeis)
    taken = sorted({
        code
        for unit in InventorySerialItem.objects.filter(shop=shop, status='in_stock').only(
            'imei_number', 'additional_imei_numbers'
        )
        for code in unit_imeis(unit)
        if code in wanted
    })
    if taken:
        raise ValidationError(
            f"Already in stock in this shop: {', '.join(taken)}."
        )


def bulk_tap_to_add_products(shop, user, branch, items_payload):
    """Add catalogue rows to one shop in a single tap (spec Phase 1).

    Each payload item names a :class:`MasterProduct` and this shop's own price
    and opening stock for it. The catalogue row supplies identity only —
    name, brand, barcode, warranty, image, ``requires_imei`` and its spec
    ``attributes`` — and ``category_name`` resolves into (or creates) the shop's
    own per-shop :class:`Category`, exactly as the intake apply step does.

    Idempotent on ``(shop, master_product)``: a second tap on the same catalogue
    row refreshes the prices it was sent and stocks the existing product, rather
    than creating a duplicate. Name, brand and barcode are never re-copied after
    the first add — the merchant owns that row from then on.

    Stock enters through :func:`adjust_inventory`, so every unit is in the
    movement ledger. When a line carries IMEIs they are the authoritative count:
    ``quantity`` defaults to how many were scanned, and sending both must agree,
    otherwise ``Inventory`` and the serial rows would disagree from day one.

    Whole batch is one transaction: a bad line rolls back every other line, so
    the merchant sees a clean 400 instead of half a catalogue.

    :param shop: Shop receiving the products
    :param user: User performing the add (stamped on the ledger)
    :param branch: Branch to stock; defaults to the shop's main (or first) branch
    :param items_payload: list of validated dicts with ``master_product`` and
        optional ``buying_price`` / ``selling_price`` / ``wholesale_price`` /
        ``quantity`` / ``publish_to_directory`` / ``imei_numbers``
    :returns: the touched :class:`Product` instances, in payload order
    """
    branch = _catalog_branch(shop, branch)
    if branch is None:
        raise ValidationError('This shop has no branch to stock; create one first.')
    if not items_payload:
        raise ValidationError('Select at least one catalog product to add.')

    # --- pre-flight: validate the whole batch before writing any of it ---
    picked = []
    seen_masters = set()
    all_imeis = []
    for index, item in enumerate(items_payload, start=1):
        master = item['master_product']
        if master.pk in seen_masters:
            raise ValidationError(f'Item {index}: "{master.name}" was selected more than once.')
        seen_masters.add(master.pk)
        if not master.is_active:
            raise ValidationError(f'Item {index}: "{master.name}" is no longer available in the catalog.')

        if item.get('serial_items') is not None:
            serial_items = [_clean_serial_entry(entry) for entry in item['serial_items']]
        else:
            serial_items = [
                {'imei_number': imei[:100], 'additional_imei_numbers': [],
                 'serial_number': '', 'notes': ''}
                for imei in clean_imeis(item.get('imei_numbers'))
            ]
        item['serial_items'] = serial_items
        imeis = [code for entry in serial_items for code in clean_imeis([
            entry['imei_number'], *entry['additional_imei_numbers']
        ])]
        quantity = int(item.get('quantity') or 0)
        if quantity < 0:
            raise ValidationError(f'Item {index}: quantity cannot be negative.')
        if serial_items and not quantity:
            quantity = len(serial_items)
        elif serial_items and quantity != len(serial_items):
            raise ValidationError(
                f'Item {index}: quantity {quantity} does not match the {len(serial_items)} devices sent. '
                f'One device is one unit of stock, even when it has two IMEIs.'
            )
        item['quantity'] = quantity
        all_imeis.extend(imeis)
        picked.append((index, master, item))

    seen_imeis = set()
    duplicates = set()
    for imei in all_imeis:
        if imei in seen_imeis:
            duplicates.add(imei)
        seen_imeis.add(imei)
    if duplicates:
        raise ValidationError(
            f'The same IMEI cannot be added twice in one batch: {", ".join(sorted(duplicates))}.'
        )

    # --- write ---
    products = []
    with transaction.atomic():
        type(shop).objects.select_for_update().get(pk=shop.pk)
        _reject_taken_imeis(shop, all_imeis)
        for _index, master, item in picked:
            quantity = item['quantity']
            serial_items = item['serial_items']
            category = None
            if master.category_name.strip():
                category, _ = Category.objects.get_or_create(
                    shop=shop, name__iexact=master.category_name.strip()[:255],
                    defaults={'name': master.category_name.strip()[:255]})

            # The idempotency match only revives a product the merchant still
            # carries; after a soft delete a second tap starts a fresh row,
            # exactly as tapping after a Firestore delete did.
            product = Product.objects.filter(shop=shop, master_product=master, is_active=True).first()
            if product is None:
                # A shelf nobody gave a unit to is still counted in pieces. The
                # fallback belongs inside this dict rather than as its own keyword
                # argument below: the spread is what carries a typist's "Kipimo: Kilo"
                # onto the shelf, and a literal next to it raises TypeError for every
                # row in the app that answers the question.
                shelf_columns = product_columns_from_specs(master.attributes)
                shelf_columns.setdefault('unit', 'pcs')
                product = Product.objects.create(
                    shop=shop,
                    master_product=master,
                    category=category,
                    branch=branch,
                    name=master.name[:255],
                    brand=master.brand[:100],
                    barcode=master.barcode[:100],
                    warranty=master.default_warranty[:255],
                    image_url=master.image_url,
                    requires_imei=master.requires_imei,
                    # Specs ride over so the shelf shows what the picker promised, and
                    # the ones the shop keeps its own columns for (a shoe's size, a
                    # fabric's colour, a crate's unit) land in those columns too —
                    # otherwise the POS sells a "Bata ya Kamba" with no size on it and
                    # a crate of tomatoes by the piece.
                    attributes=dict(master.attributes or {}),
                    **shelf_columns,
                    buying_price=item.get('buying_price') or Decimal('0'),
                    selling_price=item.get('selling_price') or Decimal('0'),
                    wholesale_price=item.get('wholesale_price') or Decimal('0'),
                    publish_to_directory=bool(item.get('publish_to_directory') or False),
                )
            else:
                # Refresh only what the tap actually carried: blank prices are
                # "leave the merchant's margin alone", not "zero it".
                changed = []
                for key, field in (
                    ('buying_price', 'buying_price'),
                    ('selling_price', 'selling_price'),
                    ('wholesale_price', 'wholesale_price'),
                ):
                    value = item.get(key)
                    if value is not None:
                        setattr(product, field, value)
                        changed.append(field)
                if item.get('publish_to_directory') is not None:
                    product.publish_to_directory = bool(item['publish_to_directory'])
                    changed.append('publish_to_directory')
                if category and product.category_id is None:
                    product.category = category
                    changed.append('category')
                # A row stocked before its details reached these columns is still
                # missing them, and the merchant is not going to delete and re-add it.
                # Only a column this shop never filled is written: a value the merchant
                # typed themselves outranks the catalogue's, as it does for the specs.
                for column, answer in product_columns_from_specs(master.attributes).items():
                    if getattr(product, column, None) in (None, ''):
                        setattr(product, column, answer)
                        changed.append(column)
                if changed:
                    product.save(update_fields=changed + ['updated_at'])

            if quantity:
                adjust_inventory(
                    product, branch, 'in', quantity, user=user,
                    reason=TAP_TO_ADD_REASON,
                )
            if serial_items:
                InventorySerialItem.objects.bulk_create([
                    InventorySerialItem(
                        shop=shop, product=product, branch=branch,
                        imei_number=entry['imei_number'],
                        additional_imei_numbers=entry['additional_imei_numbers'],
                        serial_number=entry['serial_number'], notes=entry['notes'],
                        status='in_stock',
                    )
                    for entry in serial_items
                ])
            products.append(product)

    return products


def register_serial_items(shop, product, branch, user, serial_list, add_to_stock=True):
    """Record IMEI/serial units against an existing shop product.

    The Phase 1 companion to :func:`bulk_tap_to_add_products` for devices that
    arrive after the product row exists (a wholesaler delivery, a trade-in).
    Every accepted unit is ``in_stock`` and — unless ``add_to_stock`` is false —
    raises ``Inventory`` by the same count through :func:`adjust_inventory`, so
    the shelf count and the unit count cannot drift apart.

    Already-shelved IMEIs for this shop are rejected by number, and duplicates
    inside the payload are rejected before anything is written.

    :param serial_list: list of dicts with ``imei_number`` and optional
        ``serial_number`` / ``notes``
    :returns: the created :class:`InventorySerialItem` rows
    """
    if product.shop_id != shop.id:
        raise ValidationError('This product does not belong to that shop.')
    if not serial_list:
        raise ValidationError('No serial numbers were provided.')

    branch = _catalog_branch(shop, branch)
    if branch is None:
        raise ValidationError('This shop has no branch to stock; create one first.')

    entries = []
    seen = set()
    for raw_entry in serial_list:
        entry = _clean_serial_entry(raw_entry)
        for imei in clean_imeis([entry['imei_number'], *entry['additional_imei_numbers']]):
            if imei in seen:
                raise ValidationError(f'IMEI {imei} was sent more than once.')
            seen.add(imei)
        entries.append(entry)

    with transaction.atomic():
        type(shop).objects.select_for_update().get(pk=shop.pk)
        _reject_taken_imeis(shop, sorted(seen))
        created = InventorySerialItem.objects.bulk_create([
            InventorySerialItem(
                shop=shop, product=product, branch=branch,
                imei_number=e['imei_number'],
                additional_imei_numbers=e['additional_imei_numbers'],
                serial_number=e['serial_number'],
                notes=e['notes'], status='in_stock',
            )
            for e in entries
        ])
        if add_to_stock:
            adjust_inventory(
                product, branch, 'in', len(created), user=user,
                reason=SERIAL_REGISTRATION_REASON,
            )
    return created
