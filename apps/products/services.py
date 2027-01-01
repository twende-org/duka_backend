from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import IntegrityError, transaction
from django.core.exceptions import ValidationError
from django.utils import timezone
from .models import (
    Inventory, InventoryMovement, MasterProduct, MasterProductCode, Product, Branch, Category,
    InventorySerialItem,
)
from .catalog_fields import (
    COLOUR_WORDS, ask_fold, catalog_brand_key, catalog_code_key, catalog_identity, fitment_key,
    fold_measures, measure_like, name_anchor, offers_variant, option_shape,
    product_columns_from_specs, variant_advice, variant_choice, variant_key_part, variant_label,
    variant_lists,
)


def catalog_name_clash(name, brand, exclude=None):
    """An existing row that is this same product under another spelling.

    Rejected rows do not clash — a lead who turned one down may file it again —
    while pending rows do, so two typists cannot queue one product twice.

    It asks for the stored ``identity_key``, which is this same folding written down on the
    row, so an index answers the question instead of walking every row on the desk's behalf.
    That is what keeps the guard as quick at fifty thousand rows as it is at two hundred,
    and it is the same column the database now refuses a collision on. The row filed
    earliest wins the answer, because that is the one shops may already be carrying.
    """
    folded = catalog_identity(brand, name)
    if not folded:
        return None
    rows = MasterProduct.objects.filter(identity_key=folded).exclude(review_status='rejected')
    if exclude is not None and getattr(exclude, 'pk', None) is not None:
        rows = rows.exclude(pk=exclude.pk)
    return rows.order_by('created_at').first()


def identity_conflict_note(name, brand, exclude=None):
    """The row that holds this product, in the words the desk uses to send somebody back.

    Every filing door asks :func:`catalog_name_clash` before it writes, so arriving here means
    the collision appeared between the question and the write — two people filing one product
    a second apart, which is the race the row's own ``identity_key`` constraint exists to stop.
    The database has refused the second row; the person typing it still has to be told which
    row they hit, rather than being shown that something went wrong.

    It takes the two words rather than the row: a create that the database refused never became
    an instance, and the person who typed it is the one still holding a name and a brand.
    """
    clash = catalog_name_clash(name, brand, exclude=exclude)
    if clash is None:
        return None
    return (f'"{str(clash).strip()}" was filed as this same product while this row was saving '
            f'(it is {clash.review_status}). Edit that row instead of adding a second one.')


def catalog_family_clash(name, brand, exclude=None):
    """An existing row that this filing is a size or colour of, and what is left over.

    Identity is brand + name, so a size written into the name is what a typist reaches for to
    get past the duplicate guard: "Ndoo 20L" and "Ndoo 30L" file as two products, a lead
    approves one of them, and every shop that opens the picker sees one bucket split in two.
    The sizes belong on the row, so a filing that adds one to a row that already lists its own
    is sent back to that row's list instead.

    Only a row carrying an option list is a family. The 222 rows that came out of the old
    import list nothing, so filing next to one behaves exactly as it did before this existed.
    """
    words = set(fold_measures(f'{brand or ""} {name or ""}').split())
    if not words:
        return None
    tidy = ' '.join(str(name).split())
    anchor = name_anchor(tidy)
    rows = MasterProduct.objects.filter(name__icontains=anchor) if anchor else (
        MasterProduct.objects.filter(name__iexact=tidy))
    rows = rows.exclude(review_status='rejected').order_by('created_at')
    if exclude is not None and getattr(exclude, 'pk', None) is not None:
        rows = rows.exclude(pk=exclude.pk)
    for row in rows:
        sizes, colours = variant_lists(row)
        if not (sizes or colours):
            continue
        listed = [option['value'] for option in (*sizes, *colours)]
        folded_listed = {fold_measures(value).lower() for value in listed}
        # The shapes the row's own sizes take, so "UK43" is recognised as the next fitting
        # beside a row listing UK42 — a shoe size has no unit for :func:`measure_like` to see.
        shapes = {shape for shape in (option_shape(value) for value in listed) if shape}
        held = set(fold_measures(f'{row.brand or ""} {row.name or ""}').split())
        extra = sorted(words - held)
        if held - words or not extra:
            continue
        # Every leftover word has to be a size or a colour, or this is simply a different
        # product that shares the row's name: "kadi mtandao" is a network card, not a size of
        # the "kadi" already on the shelf.
        if not all(measure_like(word) or word in COLOUR_WORDS or word in folded_listed
                   or option_shape(word) in shapes for word in extra):
            continue
        # Said back the way it was typed. The fold turns "50L", "lita 50" and "50 litres" into
        # one token, and the message has to name the word the typist is looking at on their own
        # screen — or it reads as though the catalogue invented a size nobody filed.
        held_raw = {word.casefold() for word in f'{row.brand or ""} {row.name or ""}'.split()}
        typed = ' '.join(word for word in f'{brand or ""} {name or ""}'.split()
                         if word.casefold() not in held_raw)
        return row, listed, (typed or ' '.join(extra))
    return None


def catalog_variant_clash(name, brand, exclude=None) -> str:
    """The sentence that turns a size-of-an-existing-product filing away, or '' if it stands alone.

    One builder because the typing form, the admin form, the spreadsheet and the photo reader
    all refuse the same thing. A second spelling of the guard is how a row passes one door and
    fails the next.
    """
    found = catalog_family_clash(name, brand, exclude=exclude)
    if found is None:
        return ''
    row, listed, typed = found
    advice = variant_advice(row, [typed], named=True)
    if advice:
        return advice
    # Nothing left over is new: the filing is a size the row already offers, written into a
    # second name. That is the duplicate the guard was always meant to catch, said plainly.
    return (f'"{str(row).strip()}" is already in the catalogue as {row.review_status} and comes in '
            f'{", ".join(listed)}, so "{typed}" is the same product twice. Edit that row instead of '
            'filing a second one.')


def _offered_list(row, typed: str) -> list:
    """The one list a filing would join: sizes for "40L", colours for "nyekundu".

    A row that offers both answers two questions, and the desk line "It comes in 20L, 30L,
    nyekundu" beside a typist holding a size invites them to add a colour to Saizi. The guard
    already knows which kind the leftover word is, so the payload says the same thing back.
    """
    sizes, colours = variant_lists(row)
    size_values = [option['value'] for option in sizes]
    colour_values = [option['value'] for option in colours]
    needle = ' '.join(str(typed).split()).lower()
    folded = fold_measures(needle).lower()

    def held_by(values):
        return any(fold_measures(value).lower() == folded for value in values)

    if size_values and (held_by(size_values) or measure_like(needle)):
        return size_values
    if colour_values and (needle in COLOUR_WORDS or held_by(colour_values)):
        return colour_values
    if size_values and not colour_values:
        return size_values
    if colour_values and not size_values:
        return colour_values
    return [*size_values, *colour_values]


def catalog_variant_payload(name, brand, exclude=None):
    """The desk's warning that a filing is a size of a row the catalogue already holds.

    The same shape as :func:`catalog_clash_payload`, carrying the row's own list and the words
    this filing adds, so the merge can be offered while the form is still on screen instead of
    arriving as a refusal after the typing.
    """
    found = catalog_family_clash(name, brand, exclude=exclude)
    if found is None:
        return None
    row, listed, typed = found
    offered = _offered_list(row, typed) or listed
    message = variant_advice(row, [typed], named=True) or (
        f'"{str(row).strip()}" is already in the catalogue and comes in {", ".join(offered)}, so '
        f'"{typed}" is the same product twice. Edit that row instead of filing a second one.')
    payload = catalog_clash_payload(row, 'name', typed_name=name)
    payload.pop('sameSpelling', None)
    payload['stockedIn'] = offered
    payload['offering'] = [typed]
    payload['message'] = message
    return payload


def code_claim(code):
    """The whole claim on a product code: which row owns it, and which option it was printed on.

    One folded lookup instead of a scan of every row: the till's camera returns "618-9104-150021-3"
    and the sheet returned "61891041500213", and both have to land on the same box.
    """
    key = catalog_code_key(code)
    if not key:
        return None
    return MasterProductCode.objects.filter(code_key=key).select_related('master').first()


def _live_claim(code, exclude=None):
    """The claim on ``code`` that a filing has to stand aside for, or ``None``.

    A rejected row does not clash, exactly as the name guard treats it, so a lead who turned a
    filing down can re-file it with the same box. One builder because every door has to answer this
    the same way: the typing form, the desk, the spreadsheet, the photo reader.
    """
    claim = code_claim(code)
    if claim is None or claim.master.review_status == 'rejected':
        return None
    if exclude is not None and getattr(exclude, 'pk', None) is not None \
            and claim.master_id == exclude.pk:
        return None
    return claim


def catalog_barcode_clash(barcode, exclude=None):
    """The other row already carrying this code, if any. Blank codes never clash.

    It asks the code table rather than the ``barcode`` column, and that is the difference that
    matters: a size's or a colour's code used to live inside JSON, where no index and no constraint
    could reach it, so two rows could each file one box as their "30L". Reading the table puts every
    code a row prints — family, size or colour — under the same one rule, at the same speed.
    """
    claim = _live_claim(barcode, exclude=exclude)
    return claim.master if claim is not None else None


def catalog_code_clashes(entries, exclude=None):
    """``[(code, scope, option_value, owner, owner_option)]`` for each code standing on another row.

    The filing doors used to ask about one column — ``barcode`` — and so were blind to the codes a
    row keeps in its size and colour lists, which are the ones printed on the boxes a shop actually
    sells. Every door that files a row asks this instead, so one rule answers the typing form, the
    desk, the spreadsheet and the photo reader rather than four versions of it.

    The owner's own option comes back alongside the filing's because "that code is taken" is a
    dead end, while "that code is the 30L of a row you already have" is an instruction.
    """
    clashes = []
    for code, scope, option in entries:
        claim = _live_claim(code, exclude=exclude)
        if claim is not None:
            clashes.append((str(code).strip(), scope, option, claim.master, claim.option_value))
    return clashes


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


#: What one catalogue change is recorded as, and what an undo is measured against. The option
#: lists belong in there because a size list is the one edit a lead makes that a shop cannot
#: rebuild from its own shelf: the trail has to show which sizes a row offered before the edit.
#: ``warranty_months`` rides beside ``default_warranty`` for the same reason the two columns sit
#: together on the row: a promise shortened from 12 months to 6 is a change a payout dispute reads.
CATALOG_SNAPSHOT_FIELDS = (
    'name', 'brand', 'category_name', 'niche', 'section', 'barcode', 'image_url',
    'default_warranty', 'warranty_months', 'requires_imei', 'attributes', 'size_options',
    'colour_options',
    'is_active', 'review_status',
)


def catalog_snapshot(row) -> dict:
    """The row's curatable state, for the audit trail and for an undo.

    The fits ride along as their whole branch labels rather than as ids, because this dict is what a
    lead reads over a shoulder at a payout dispute: "Toyota > Hiace" says what was claimed, and an id
    says nothing anybody could judge. The claim itself stays in its own table, which is where a
    rename of the make or the model reaches it — so a label here is a record of what was said on the
    day, not a live pointer, and it is deliberately not replayed by ``restore/`` the way the scalar
    columns are.
    """
    snap = {}
    for field in CATALOG_SNAPSHOT_FIELDS:
        value = getattr(row, field, None)
        snap[field] = str(value.pk) if field == 'section' and value is not None else value
    from .selectors import fitment_path

    snap['fitments'] = [
        fitment_path(fit.fitment_target)
        for fit in row.fitments.select_related(
            'fitment_target__parent__parent__parent').order_by(
                'fitment_target__sort_order', 'fitment_target__name')
    ]
    return snap


def log_catalog_edit(row, user, action, before, after, status=None):
    """One attributed row in the catalogue's own trail — written by the server only.

    ``ActivityLog`` is browser-posted telemetry, so it could not carry this: the
    person doing the typing would be the one reporting it. The editor is stored as
    id plus email because the trail has to outlive the account, and a lead asking
    "who filed this?" months later still gets an answer.

    ``status`` rides along only for a shop's ask, which is the one entry here that expects a
    reply; a curator's edit is not a question and stays blank so it cannot crowd the queue. It
    derives from the action rather than trusting the caller, because an ask filed with no state is
    invisible to the desk that answers asks: the shop would shout every week and never be answered,
    which is the failure the column exists to close.
    """
    from .models import CatalogEdit

    if status is None:
        status = 'open' if action == 'requested' else ''

    return CatalogEdit.objects.create(
        master_product=row,
        editor=str(getattr(user, 'pk', '') or ''),
        editor_email=getattr(user, 'email', '') or getattr(user, 'username', '') or '',
        action=action,
        before=before or {},
        after=after or {},
        status=status,
    )


def link_maker_for(row):
    """Link a row's brand text to the maker it folds onto, and return what it linked to.

    This is the one place a ``brand_ref`` grows from typing, and it is a *match* rather than a guess:
    ``name_key`` is unique, so text that folds onto a filed maker names that maker and nothing else.
    Text that folds onto nothing stays unlinked — a row whose brand is "Maua" is not evidence that a
    company called Maua exists, and inventing the row would put an unjudged maker in front of every
    shop in the vertical.

    Nor does an unlinked text raise an ask on its own. Most of the catalogue was typed before the
    table existed, so a save that shouted about every unfiled maker would fill the desk with the whole
    backfill instead of the one word a curator actually wants filed. The ask comes from the picker's
    "request a new maker" action, which reaches :func:`request_vocabulary` through the view.

    The filed spelling wins on the row when it is linked. That is the normalisation the table exists
    for — "bosch  " and "BOSCH" reaching one filter — and it costs nothing in identity, because
    :func:`catalog_identity` folds both to the same key anyway. The old text is what the audit entry
    shows as ``before``, so a curator can see a spelling being adopted rather than a row being
    rewritten.

    :returns: the :class:`Brand` this row now points at, or ``None`` when its text names no filed one
    """
    from .models import Brand

    text = ' '.join(str(row.brand or '').split())
    if not text:
        return None
    maker = Brand.objects.filter(name_key=catalog_brand_key(text), is_active=True).first()
    if maker is None:
        # Unlinked, and the row keeps the spelling it was typed with until a lead files the maker.
        return None
    if row.brand != maker.name or row.brand_ref_id != maker.pk:
        row.brand = maker.name[:100]
        row.brand_ref = maker
        # ``identity_key`` rides along because the derived column is written by ``save()`` and a
        # partial write that leaves it behind would point a duplicate guard at the old spelling.
        row.save(update_fields=['brand', 'brand_ref', 'identity_key', 'updated_at'])
    return maker


def set_row_fitments(row, targets, notes=None):
    """Make the fits this row claims exactly ``targets``, and say what moved.

    Reconciled rather than appended, because every door that files a fit sends the whole list it is
    showing: a tap that *adds* a Hiace and a form that still lists the Hiace are one save, and an
    append would leave a row claiming the same van twice. The claim rows that stay put keep their
    ``fit_note`` and their curator's ``is_verified`` mark — a fit confirmed last month is not made
    unconfirmed again by someone editing the product's name.

    No audit line is written here. The row's own ``created``/``edited`` entry carries ``fitments`` in
    both halves (see :func:`catalog_snapshot`), which is what keeps a fit change attributable without
    turning one save into two writes against a curator's daily ceiling.

    :param targets: live :class:`FitmentTarget` rows the row is said to fit, in the order picked
    :param notes: optional ``{target_pk: fit_note}`` to stamp on the pairs written by this call
    :returns: ``{'added': [label], 'removed': [label]}`` of branch labels, for the desk's reply
    """
    from .models import MasterProductCompatibility
    from .selectors import fitment_path

    wanted = list({target.pk: target for target in targets}.values())
    held = {fit.fitment_target_id: fit for fit in row.fitments.all()}
    wanted_ids = {target.pk for target in wanted}

    removed = [fitment_path(fit.fitment_target)
               for fit_id, fit in held.items() if fit_id not in wanted_ids]
    for fit_id, fit in held.items():
        if fit_id not in wanted_ids:
            fit.delete()

    added = []
    for target in wanted:
        existing = held.get(target.pk)
        if existing is None:
            MasterProductCompatibility.objects.create(
                master_product=row, fitment_target=target,
                fit_note=str((notes or {}).get(str(target.pk), '') or '').strip()[:500],
            )
            added.append(fitment_path(target))
    return {'added': added, 'removed': removed}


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


def _carried_variant(shop, master, size: str, colour: str):
    """The shelf row this tap should restock, if the shop already carries that variant.

    One catalogue row used to mean one shelf row, which is what a row with no sizes still
    means today — that behaviour has to survive untouched for the 222 electronics rows and for a
    picker built before variants existed. Once a rep chooses a size the match widens to the
    variant: 20L and 30L sit side by side, and re-tapping 30L stocks the 30L already there.

    Spellings are compared folded, because "20 Litres" on the merchant's shelf and the "20L"
    they tap are one bucket, and answering that tap with a twin is how a product ends up priced
    twice. A row carrying no size at all is *left alone* rather than relabelled: it may well hold
    the other size, and moving a shelf's stock under it is not what a tap for a new size promises.

    A tap naming only a size matches any row of that family carrying it, whatever colour it
    holds, because the merchant's question is "do I already stock a 30L here".
    """
    rows = Product.objects.filter(
        shop=shop, master_product=master, is_active=True).order_by('created_at')
    if not (size or colour):
        return rows.first()

    # Read off the folded columns rather than by folding every shelf in Python. The rule is the one
    # this function has always had — a tap naming only a size matches a shelf of that size whatever
    # colour it holds, and a blank half asks nothing of the shelf — but it is a query now, so a
    # warehouse tapping a hundred-row order does not walk its own shelves once per line.
    match = {}
    if size:
        match['size_key'] = variant_key_part(size)
    if colour:
        match['colour_key'] = variant_key_part(colour)
    return rows.filter(**match).first()


def shelf_twin_note(shop, master, size: str = '', colour: str = '', exclude=None):
    """The line this shop already holds for that bucket, in words the person can act on.

    The database refuses a twin; it cannot say which bucket, or whose line is in the way, and a rep
    shown ``UNIQUE constraint failed: products_product.shop_id, ...`` learns nothing from it. By the
    time the refusal arrives the twin is a real row, so name it — that is the difference between
    somebody tapping the line again and somebody giving up and phoning support. Both doors that can
    hit the rule come here, so neither can invent its own spelling of the same sentence.
    """
    rows = Product.objects.filter(shop=shop, master_product=master, is_active=True)
    if exclude is not None:
        rows = rows.exclude(pk=exclude.pk)
    if size:
        rows = rows.filter(size_key=variant_key_part(size))
    if colour:
        rows = rows.filter(colour_key=variant_key_part(colour))
    twin = rows.order_by('created_at').first()
    if twin is None:
        # A raw write that left its own keys stale is the one way the rule fires with no visible
        # twin, and silence there would be a worse message than a vague one.
        return (f'This shop already carries a line for {master.name} in that size or colour. '
                'Find it and restock it rather than adding a second one.')
    chip = ' / '.join(value for value in (size, colour) if value)
    return (f'"{twin.name}" is already one line on this shelf'
            + (f' ({chip})' if chip else '')
            + '. Restock that line instead of adding a second one, or retire it first if this '
              'really is a different product.')


def _report_shop_variant(shop, row, user, request):
    """Tell the lead this shop stocks a size or colour the catalogue never filed.

    The escape hatch stays one-way: the shelf gets its row immediately, and the catalogue hears
    about it without the rep writing a message anyone has to find. ``CatalogEdit`` is already the
    trail a lead reads, so the ask lands there against the family row. One line per shop and
    value, because restocking the same 60L every week would otherwise shout at the lead again.

    Matched on the folded value rather than the typed one, because one size can be typed three ways:
    a rep restocking "lita 20" under an ask filed for "20L" is asking again, not asking anew, and a
    queue holding both reads as two sizes to file. ``variant_key_part`` is the same fold the shelf's
    own key columns use, so the ask, the shelf and the duplicate guard cannot disagree about what one
    size is.

    :returns: the ask row this tap stands on, or ``None`` when an open ask already said it — a second
        shout for a question a lead has not answered yet. A resolved ask comes back with its status so
        the door can tell the rep what happened to it instead of filing the same question again.
    """
    from .models import CatalogEdit

    asked = CatalogEdit.objects.filter(
        master_product=row, action='requested',
        after__shop=str(shop.pk), after__kind=request['kind'],
        after__key=variant_key_part(request['value']),
    ).order_by('-created_at').first()
    if asked is not None:
        # An open ask needs no second copy; an answered or refused one needs no new ask either, but it
        # does need to come back, because the rep who taps the chip again is the only person who can
        # be told the platform already answered.
        return asked if asked.status in ASK_DECISIONS else None
    return log_catalog_edit(row, user, action='requested', before={}, after={
        'shop': str(shop.pk), 'shop_name': shop.name,
        'kind': request['kind'], 'value': request['value'],
        'key': variant_key_part(request['value']),
    })


#: What a desk line is asking for lives with the fold it is grouped on: see
#: ``catalog_fields.ASK_FOLDS`` — one rule for the writer, the dedupe and the desk's grouping.


def request_vocabulary(kind, value, row, user):
    """Ask a lead to file a maker or a fit this row names, without filing it.

    A typist who comes to "Boxer BM150" has to write it *somewhere*, and until now the somewhere was
    the size box — which is how a model name became a bucket size in every shop that tapped the row
    in. This is the other place for it: the words land on the desk as a question, and the row keeps
    its typing as text until a lead files the word and links it.

    Nothing here creates a ``Brand`` or a ``FitmentTarget``. Those two tables are a lead's to write,
    because a filed maker is a promise a merchant repeats to a customer, and the whole point of asking
    is that the person typing is not the person deciding.

    One line per row and folded value, in any state: a curator who edits the same row a dozen times
    asks once, and an ask a lead already answered needs no fresh copy — the answer is what the row is
    filed against next time.

    :returns: the ask written by this call, or ``None`` when the row already carries one
    """
    from .models import CatalogEdit

    value = ' '.join(str(value or '').split())
    if not value:
        return None
    key = ask_fold(kind, value)
    if CatalogEdit.objects.filter(
            master_product=row, action='requested',
            after__kind=kind, after__key=key).exists():
        return None
    return log_catalog_edit(row, user, action='requested', before={}, after={
        'kind': kind, 'value': value, 'key': key,
    })


#: What has to exist somewhere in the catalogue before each kind of desk line can be marked answered,
#: written as the sentence a lead reads. Naming the door matters: a lead told only "nothing offers this
#: yet" goes back to the product form to file a maker that is not filed there, and the ask stays open.
ASK_FILING_DOORS = {
    'size': 'File the size on the row first, then close the ask.',
    'colour': 'File the colour on the row first, then close the ask.',
    'brand': 'File the maker under catalogue brands first, then close the ask.',
    'fitment': 'File what it fits under catalogue fitments first, then close the ask.',
}


def ask_is_filed(ask) -> bool:
    """Whether the thing this desk line asked for is now in the catalogue.

    The check is per kind rather than one rule, because "is it filed" means different tables: a size
    lives on the row that offered it, a maker in ``Brand``, a fit in ``FitmentTarget``. Marking a
    question answered while the answer does not exist is the failure this door was built to refuse —
    every shop that asked is then told something untrue and finds out at the till.

    An ask that never named a value has nothing to check and stays closable, or it could never leave
    the queue at all.
    """
    from django.db.models import Q

    from .models import Brand, FitmentTarget

    payload = ask.after if isinstance(ask.after, dict) else {}
    kind = str(payload.get('kind') or 'size')
    value = str(payload.get('value') or '').strip()
    if not value:
        return True
    if kind in ('size', 'colour'):
        return offers_variant(ask.master_product, value)
    if kind == 'brand':
        return Brand.objects.filter(
            name_key=catalog_brand_key(value), is_active=True).exists()
    if kind == 'fitment':
        # The row's own vertical, plus a fit filed with no vertical at all: a lane-less target is
        # nobody's, which is what makes it the answer to every lane's question about a universal part.
        filed = FitmentTarget.objects.filter(name_key=fitment_key(value), is_active=True)
        section_id = ask.master_product.section_id
        if section_id:
            filed = filed.filter(Q(section_id=section_id) | Q(section__isnull=True))
        return filed.exists()
    return True


#: The two ways a shop's question leaves the desk's queue. There is no third: "we'll see" is what
#: the open state already means, and a state that means nothing is how asks rot.
ASK_DECISIONS = ('answered', 'refused')


def ask_reply(ask, request=None):
    """What a rep stocking an unfiled chip is owed: did anyone hear, and what did they say?

    The lead's own words come back rather than a paraphrase, because the note is the reason the
    platform will not file that size — and a rep who is told only "no" restocks it again next week
    and wonders why nobody answers. A deduped ask (``ask`` is None, because the shop's question is
    already on a desk) reads the same as a fresh one: "asked last month, still waiting" and "asked
    just now" are the same answer to the shop, and a fifth state to tell them apart would be a claim
    the ledger cannot support. The tapped request names the chip in that case.
    """
    payload = ask.after if ask is not None and isinstance(ask.after, dict) else (request or {})
    state = (ask.status or 'open') if ask is not None else 'open'
    reply = {
        'kind': payload.get('kind') or (request or {}).get('kind') or 'size',
        'value': payload.get('value') or (request or {}).get('value') or '',
        'state': state,
    }
    if ask is not None and state in ASK_DECISIONS:
        reply.update({'note': ask.resolution_note, 'resolvedBy': ask.resolved_by,
                      'resolvedAt': ask.resolved_at})
    return reply


def resolve_catalog_asks(ask_ids, decision, user, note=''):
    """Answer or refuse a desk line, leaving the shop's question in its own words.

    The state columns exist so an ask can leave the queue. Before them the only way a request stopped
    appearing was a curator happening to read the ledger, and a question nobody marks answered is a
    question every shop asks again next month. Answering is not an edit of the row: the size the lead
    filed is its own ``edited`` entry, written through the row's own door, and this closes the
    question beside it. Rewriting the ask into the answer would destroy the only record of what shops
    actually asked for and in whose spelling — which is the evidence the next filing decision reads.

    A refusal has to carry a reason. A silent no is the failure this whole step exists to close: the
    rep keeps stocking the size, keeps asking, and cannot learn the platform never will.

    :param ask_ids: the ``askIds`` of one desk line, as ``catalog_asks()`` served it
    :returns: ``(closed, skipped)`` — the asks this call resolved, and the ids it left alone because
        somebody answered them first or they are not asks at all
    """
    from .models import CatalogEdit

    if decision not in ASK_DECISIONS:
        raise ValidationError({'decision': 'Say "answered" or "refused".'})
    note = (note or '').strip()
    if decision == 'refused' and not note:
        raise ValidationError({'note': 'A refusal has to say why, or the shop keeps asking.'})
    wanted = [str(pk) for pk in ask_ids if str(pk)]
    if not wanted:
        raise ValidationError({'askIds': 'Name the ask line to close.'})

    asks = list(CatalogEdit.objects.select_related('master_product').filter(
        pk__in=wanted, action='requested'))
    skipped = [pk for pk in wanted if pk not in {str(ask.pk) for ask in asks}]
    if decision == 'answered':
        # Marking a question answered while the catalogue still has no such word tells every shop that
        # asked a thing that is not true, and they find out at the till. So the filing is the answer and
        # this door only records it. An ask that never named a value has nothing to check and stays
        # closable, or it could never leave the queue at all.
        #
        # Each kind is checked the way it is actually filed and refused with the sentence naming that
        # door: a maker lives on the brands page, not on the row, so telling a lead to "file the size on
        # the row first" about a brand they cannot find only sends them hunting for the wrong page.
        unfilled = [ask for ask in asks
                    if ask.status == 'open' and (ask.after or {}).get('value')
                    and not ask_is_filed(ask)]
        if unfilled:
            raise ValidationError({'detail': 'Nothing in the catalogue files these yet: ' + ' '.join(
                sorted({
                    f'"{(ask.after or {}).get("value")}" on {ask.master_product} — '
                    + ASK_FILING_DOORS.get(
                        (ask.after or {}).get('kind') or 'size', ASK_FILING_DOORS['size'])
                    for ask in unfilled
                }))})
    who = getattr(user, 'email', '') or getattr(user, 'username', '') or ''
    stamp = timezone.now()
    closed = []
    for ask in asks:
        if ask.status != 'open':
            # The desk loaded a minute ago and another lead closed the line since. Overwriting their
            # answer with a second one would erase who decided what, so this call says it skipped it.
            skipped.append(str(ask.pk))
            continue
        ask.status = decision
        ask.resolved_by = who
        ask.resolved_at = stamp
        ask.resolution_note = note
        ask.save(update_fields=['status', 'resolved_by', 'resolved_at', 'resolution_note'])
        closed.append(ask)
    return closed, skipped


def bulk_tap_to_add_products(shop, user, branch, items_payload):
    """Add catalogue rows to one shop in a single tap (spec Phase 1).

    Each payload item names a :class:`MasterProduct` and this shop's own price
    and opening stock for it. The catalogue row supplies identity only —
    name, brand, barcode, warranty, image, ``requires_imei`` and its spec
    ``attributes`` — and ``category_name`` resolves into (or creates) the shop's
    own per-shop :class:`Category`, exactly as the intake apply step does.

    Idempotent on ``(shop, master_product, chosen variant)``: a second tap on the same size
    refreshes the prices it was sent and stocks the product that size already sits on, rather
    than creating a duplicate, while 20L and 30L of one family row stand side by side as the two
    shelves this shop actually owns. A tap naming a size the row never offered is still the
    shop's own — it lands on the shelf and is reported to the lead, who decides whether every
    shop gets to choose it too. Name, brand and barcode are never re-copied after the first add
    — the merchant owns that row from then on.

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
        ``quantity`` / ``publish_to_directory`` / ``imei_numbers`` / ``variant``
        (``{'size': '30L', 'colour': ''}`` — the chip the rep tapped)
    :returns: the touched :class:`Product` instances, in payload order, each carrying
        ``tap_outcome`` (``added``/``restocked``) and ``tap_requested`` (the sizes this shop
        stocks that the catalogue has never filed, each with the state that ask is in) so the
        door can say what a tap did and what became of the question it raised
    """
    branch = _catalog_branch(shop, branch)
    if branch is None:
        raise ValidationError('This shop has no branch to stock; create one first.')
    if not items_payload:
        raise ValidationError('Select at least one catalog product to add.')

    # --- pre-flight: validate the whole batch before writing any of it ---
    picked = []
    seen_rows = set()
    all_imeis = []
    for index, item in enumerate(items_payload, start=1):
        master = item['master_product']
        # Resolved before anything is written, not at the shelf: a size the phone spelled
        # " lita 20 " is the row's "20L", and a batch that holds both is one line selected
        # twice, not two sizes to stock.
        chosen = item['variant'] = variant_choice(master, item.get('variant'))
        label = variant_label(master.name, chosen)
        key = (master.pk, fold_measures(chosen['size']['value']).lower(),
               fold_measures(chosen['colour']['value']).lower())
        if key in seen_rows:
            raise ValidationError(f'Item {index}: "{label}" was selected more than once.')
        seen_rows.add(key)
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
            chosen = item['variant']
            size = chosen['size']['value']
            colour = chosen['colour']['value']
            product = _carried_variant(shop, master, size, colour)
            shelf_barcode = chosen['size']['barcode'] or chosen['colour']['barcode']
            added = product is None
            if product is None:
                # A shelf nobody gave a unit to is still counted in pieces. The
                # fallback belongs inside this dict rather than as its own keyword
                # argument below: the spread is what carries a typist's "Kipimo: Kilo"
                # onto the shelf, and a literal next to it raises TypeError for every
                # row in the app that answers the question.
                shelf_columns = product_columns_from_specs(master.attributes)
                shelf_columns.setdefault('unit', 'pcs')
                # The chip the rep tapped outranks the typist's details: a shelf stocked
                # with 30L says 30L, so the till, the receipt and the picker all agree on
                # which bucket this row is.
                if size:
                    shelf_columns['size'] = size
                if colour:
                    shelf_columns['color'] = colour
                try:
                    # Its own savepoint, because the batch is one transaction and an aborted
                    # transaction answers no further queries: the sentence below has to read the
                    # twin the database just pointed at, and the batch still has to roll back whole.
                    with transaction.atomic():
                        product = Product.objects.create(
                            shop=shop,
                            master_product=master,
                            category=category,
                            branch=branch,
                            name=variant_label(master.name, chosen),
                            brand=master.brand[:100],
                            # The code printed on a 30L bucket is the 30L's, so a till scanning it
                            # finds the shelf it scanned instead of the family it belongs to.
                            barcode=(shelf_barcode or master.barcode)[:100],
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
                            publish_to_directory=bool(
                                item.get('publish_to_directory') or False),
                        )
                except IntegrityError:
                    # The shelf rule caught a twin this tap could not see: it locks the shop, but a
                    # merchant editing the same bucket on the product form does not. Say which line
                    # is in the way, and let the batch roll back whole as every other refusal here
                    # does — a rep told one line failed must not find thirty stocked.
                    raise ValidationError(shelf_twin_note(shop, master, size, colour))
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
                for column, answer in (('size', size), ('color', colour),
                                       ('barcode', shelf_barcode)):
                    if answer and getattr(product, column, None) in (None, ''):
                        setattr(product, column, str(answer)[:100])
                        changed.append(column)
                for column, answer in product_columns_from_specs(master.attributes).items():
                    if getattr(product, column, None) in (None, ''):
                        setattr(product, column, answer)
                        changed.append(column)
                if changed:
                    product.save(update_fields=changed + ['updated_at'])
            product.tap_outcome = 'added' if added else 'restocked'
            # Reported inside the same transaction: a batch that rolls back must not
            # leave a lead holding a size nobody ended up stocking.
            product.tap_requested = [
                # The reply carries the ask's state, so a size the platform refused comes back to the
                # one person who can still act on it: the rep standing at this shelf.
                ask_reply(_report_shop_variant(shop, master, user, request), request)
                for request in chosen['unlisted']
            ]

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
