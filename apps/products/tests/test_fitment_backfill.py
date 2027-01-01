"""Filing the fitment claims a lead approved, without touching a value nobody approved.

Prompt 7 read the catalogue and wrote the judgements down; the lead approved them on 2027-01-01 with
four corrections, and :mod:`apps.products.fitment_backfill` is that approval in code. These tests are the
promise the commands make about it:

* the seed files the approved branches, in the approved verticals, twice over without duplicating;
* the backfill writes nothing until told to, then claims with the audit's own note, unverified, and takes
  the moved word out of ``size_options`` and out of the variant mirror with it;
* a confirmed size, a refused value, a chip naming two branches, a chip naming more than the approved
  model and a handset row naming itself all stay exactly as filed — said out loud, never written;
* the ledger records the row the way the desk's own edits are recorded, so an undo has something to read;
* ``backfill_variants`` refuses while an approved model word is still a size, and runs once it is not;
* after the move, a shop still finds the part by the word that was taken out of its size list — through
  the claim rather than the JSON — and never through another shop's shelf.

The arithmetic is pinned on purpose. A backfill that reports a different number of moves against the same
rows has either been widened or is reading a table nobody approved it against, and a failing test is
cheaper than a merchant's picker finding out.
"""
from decimal import Decimal
from io import StringIO

from django.core.management import CommandError, call_command
from django.test import TestCase
from rest_framework.test import APIClient

from apps.products.fitment_backfill import (
    AUDIT_DAY, APPROVED_TREE, DEVICES, MOVES, REFUSALS, VEHICLES, tree_paths, unmatched_moves,
)
from apps.products.models import (
    CatalogEdit, CatalogSection, FitmentTarget, Inventory, MasterProduct, MasterProductCompatibility,
    MasterProductVariant, Product,
)
from apps.products.selectors import fitment_path
from apps.products.tests.helpers import catalog, make_shop
from apps.products.tests.test_catalog_curation_api import person

PICKER = '/api/v1/master-products/'
SHELVES = '/api/v1/products/'

#: Every branch the seed is approved to file, as the desk prints it.
BRANCHES = tree_paths()


def sizes(*values):
    return [{'value': value, 'barcode': ''} for value in values]


def held(row):
    """The size list as it stands in the database, not as the test left it in memory."""
    row.refresh_from_db()
    return [entry['value'] for entry in (row.size_options or [])]


def fits(row):
    """Every branch this row is claimed on, as the desk and the ledger print them."""
    return sorted(fitment_path(fit.fitment_target) for fit in row.fitments.all())


def run(*args):
    out = StringIO()
    call_command(*args, stdout=out)
    return out.getvalue()


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


class ApprovedMappingTests(TestCase):
    """The table itself, checked before any command is trusted with it.

    A mapping is only safe while its parts agree: every move must point at a branch the seed files, and no
    value may be approved and refused in the same lane. Neither holds by construction — both are one edit
    away from breaking, and the symptom of either would be a claim nobody signed for.
    """

    def test_every_move_names_a_branch_the_tree_files(self):
        self.assertEqual(unmatched_moves(), [])

    def test_no_value_is_approved_and_refused_at_once(self):
        approved = {(rule.lane, rule.value.lower()) for rule in MOVES}
        refused = {(rule.lane, rule.value.lower()) for rule in REFUSALS}
        self.assertEqual(approved & refused, set())

    def test_the_tree_is_the_branches_the_lead_listed(self):
        for path in ('Toyota > Hiace', 'Toyota > Hiace > 2L', 'Toyota > Prado', 'Toyota > Vitz',
                     'Toyota > Ipsum', 'Toyota > Noah', 'Mitsubishi Fuso > Canter', 'Bajaj > Boxer',
                     'Suzuki > Ax100', 'Mazda', 'Nissan', 'Samsung > Galaxy A15', 'Samsung > Galaxy A25',
                     'Samsung > Galaxy A54', 'Tecno > Spark 20', 'Infinix > Hot 40', 'Apple > iPhone 11',
                     'Apple > iPhone 12', 'Apple > iPhone 13', 'Apple > iPhone 15'):
            self.assertIn(path, BRANCHES)
        self.assertEqual(len(APPROVED_TREE), 29)
        # Corrected away or still pending: a make the lead did not settle gets no branch at all.
        self.assertEqual([path for path in BRANCHES if any(
            word in path for word in ('Isuzu', 'TVS', 'Fieldviz', 'Super Series', 'Super Custom'))], [])

    def test_an_apple_branch_exists_for_a_person_and_claims_nothing(self):
        # Tree-only was one of the corrections. The branch is filed so a measured glass can be claimed at
        # the desk; the mapping has no Apple move to file it from a typist's word.
        self.assertIn('Apple > iPhone 15', BRANCHES)
        self.assertEqual([rule.path for rule in MOVES if rule.path.startswith('Apple')], [])
        self.assertIn('electronics', {rule.lane for rule in REFUSALS if rule.value.startswith('iPhone')})


class SeedFitmentTargetsTests(TestCase):
    def test_a_dry_run_files_nothing(self):
        report = run('seed_fitment_targets')
        self.assertIn(f'{len(APPROVED_TREE)} approved branch(es): {len(APPROVED_TREE)} to file', report)
        self.assertIn('DRY RUN — nothing written', report)
        self.assertEqual(FitmentTarget.objects.count(), 0)
        self.assertIn('DRY RUN', run('seed_fitment_targets', '--dry-run'))
        self.assertEqual(FitmentTarget.objects.count(), 0)

    def test_apply_files_each_branch_in_the_vertical_the_lead_approved(self):
        run('seed_fitment_targets', '--apply')
        vehicles = CatalogSection.objects.get(key=VEHICLES)
        devices = CatalogSection.objects.get(key=DEVICES)
        self.assertEqual(FitmentTarget.objects.count(), len(APPROVED_TREE))
        for path, lane in (('Toyota > Hiace', vehicles), ('Toyota > Hiace > 2L', vehicles),
                           ('Mitsubishi Fuso > Canter', vehicles), ('Bajaj > Boxer', vehicles),
                           ('Suzuki > Ax100', vehicles), ('Samsung > Galaxy A15', devices),
                           ('Infinix > Hot 40', devices), ('Apple > iPhone 15', devices)):
            target = FitmentTarget.objects.get(name=path.split(' > ')[-1])
            self.assertEqual(target.section, lane, path)
        # The corrections, spelled as parentage rather than as a comment: Canter is a Fuso, not an Isuzu.
        self.assertEqual(FitmentTarget.objects.get(name='Hiace').parent.name, 'Toyota')
        self.assertEqual(FitmentTarget.objects.get(name='2L').parent.name, 'Hiace')
        self.assertEqual(FitmentTarget.objects.get(name='Canter').parent.name, 'Mitsubishi Fuso')
        self.assertEqual(FitmentTarget.objects.get(name='Boxer').parent.name, 'Bajaj')
        self.assertEqual(FitmentTarget.objects.get(name='Ax100').parent.name, 'Suzuki')
        self.assertEqual(FitmentTarget.objects.filter(parent__isnull=True).count(), 10)

    def test_running_the_seed_twice_creates_no_duplicate_branch(self):
        run('seed_fitment_targets', '--apply')
        first = sorted(FitmentTarget.objects.values_list('pk', 'name_key', 'parent_id'))
        report = run('seed_fitment_targets', '--apply')
        self.assertIn(f'0 to file, {len(APPROVED_TREE)} already there', report)
        self.assertEqual(sorted(FitmentTarget.objects.values_list('pk', 'name_key', 'parent_id')), first)

    def test_a_make_a_curator_filed_first_is_kept_and_not_filed_twice(self):
        # Production has had the desk live for weeks. A make they typed, typed the wrong kind or all, is
        # theirs: a seed that re-typed it would move the ground under every shelf that has been tapping it.
        vehicles = CatalogSection.objects.get(key=VEHICLES)
        held_toyota = FitmentTarget.objects.create(
            section=vehicles, target_type='other', name='Toyota')
        run('seed_fitment_targets', '--apply')
        held_toyota.refresh_from_db()
        self.assertEqual((held_toyota.target_type, held_toyota.name), ('other', 'Toyota'))
        self.assertEqual(FitmentTarget.objects.filter(name='Toyota').count(), 1)
        self.assertEqual(FitmentTarget.objects.get(name='Hiace').parent_id, held_toyota.pk)
        self.assertIn('filed  Toyota  (filed as other, not make)', run('seed_fitment_targets'))

    def test_the_seed_claims_nothing_on_its_own(self):
        run('seed_fitment_targets', '--apply')
        self.assertEqual(MasterProductCompatibility.objects.count(), 0)


class BackfillFitmentTests(TestCase):
    """Nine rows shaped like the ones the audit found, one verdict per filed value."""

    def setUp(self):
        self.vehicles = CatalogSection.objects.get(key=VEHICLES)
        self.devices = CatalogSection.objects.get(key=DEVICES)
        self.radiator = catalog('Radiator', brand='Fram', niche=VEHICLES, section=self.vehicles,
                                size_options=sizes('Hiace', 'Noah', '30L', 'XL', 'Fieldviz'))
        self.brake = catalog('Brake Shoe Set', brand='Ferodo', niche=VEHICLES, section=self.vehicles,
                             size_options=sizes('Hiace/Prado', 'Super Custom', '2KD'))
        self.shoe = catalog('Motorcycle Brake Shoe', brand='Bajaj', niche=VEHICLES, section=self.vehicles,
                            size_options=sizes('Boxer', 'Ax100', 'Super Series'))
        self.belt = catalog('Fan Belt', brand='Gates', niche=VEHICLES, section=self.vehicles,
                            size_options=sizes('A-32', 'Mazda'))
        self.engine = catalog('Salvage Engine 2L', brand='Local', niche=VEHICLES, section=self.vehicles,
                              size_options=sizes('2L', '2KD'))
        # An attribute is the third place a sheet states a fit. No audited row used one — that was the
        # finding — so this is the door being ready rather than a path it walks today.
        self.fuel = catalog('Fuel Filter', brand='Bosch', niche=VEHICLES, section=self.vehicles,
                            attributes={'fitment': 'Prado'})
        self.glass = catalog('Clear Tempered Glass (Samsung A15/A25/A54)', brand='Generic',
                             niche=DEVICES, section=self.devices)
        self.cover = catalog('Kesi ya Silikoni', brand='Tecno', niche=DEVICES, section=self.devices,
                             size_options=sizes('Hot 40 Pro', 'iPhone 15', 'Tecno'))
        self.handset = catalog('Galaxy A15', brand='Samsung', niche=DEVICES, section=self.devices,
                               size_options=sizes('A15'))

    def seed(self):
        run('seed_fitment_targets', '--apply')

    def test_a_dry_run_reports_and_writes_nothing(self):
        self.seed()
        before = list(MasterProduct.objects.order_by('pk').values_list(
            'pk', 'name', 'size_options', 'attributes', 'identity_key', 'updated_at'))
        report = run('backfill_fitment')
        self.assertIn('Moves — 9 value(s) on 5 row(s)', report)
        self.assertIn('Radiator · size_options · Hiace  → Toyota > Hiace', report)
        self.assertIn('Fuel Filter · attributes.fitment · Prado  → Toyota > Prado', report)
        self.assertIn('DRY RUN — nothing written', report)
        self.assertEqual(MasterProductCompatibility.objects.count(), 0)
        self.assertEqual(CatalogEdit.objects.count(), 0)
        self.assertEqual(list(MasterProduct.objects.order_by('pk').values_list(
            'pk', 'name', 'size_options', 'attributes', 'identity_key', 'updated_at')), before)

    def test_apply_claims_unverified_with_the_audit_note_and_prunes_the_size(self):
        self.seed()
        report = run('backfill_fitment', '--apply')
        # Five of the nine came out of a size list; the three handset chips live in a name and the ninth in
        # an attribute, and neither of those columns is pruned by a claim.
        self.assertIn('9 claim(s) filed unverified, 5 size entry(ies) pruned, 5 row(s) recorded', report)
        fitted = MasterProductCompatibility.objects.get(
            master_product=self.radiator, fitment_target__name='Hiace')
        self.assertFalse(fitted.is_verified)
        self.assertEqual(fitted.fit_note, f'backfill audit {AUDIT_DAY}, source size_options')
        self.assertEqual(held(self.radiator), ['30L', 'XL', 'Fieldviz'])
        self.assertEqual(fits(self.shoe), ['Bajaj > Boxer', 'Suzuki > Ax100'])
        self.assertEqual(fits(self.glass), ['Samsung > Galaxy A15', 'Samsung > Galaxy A25',
                                            'Samsung > Galaxy A54'])
        self.assertEqual(fits(self.belt), ['Mazda'])
        self.assertEqual(fits(self.fuel), ['Toyota > Prado'])

    def test_a_pruned_size_retires_its_variant_row_instead_of_stranding_it(self):
        self.seed()
        run('backfill_fitment', '--apply')
        self.assertFalse(MasterProductVariant.objects.get(
            master_product=self.radiator, value_key='hiace').is_active)
        self.assertTrue(MasterProductVariant.objects.get(
            master_product=self.radiator, value_key='30litre').is_active)

    def test_a_second_apply_claims_and_records_nothing_new(self):
        self.seed()
        run('backfill_fitment', '--apply')
        claims = list(MasterProductCompatibility.objects.values_list('master_product_id',
                                                                   'fitment_target_id', 'fit_note'))
        edits = CatalogEdit.objects.count()
        report = run('backfill_fitment', '--apply')
        self.assertIn('Moves — 0 value(s) on 0 row(s)', report)
        self.assertIn('Nothing to file', report)
        self.assertEqual(list(MasterProductCompatibility.objects.values_list(
            'master_product_id', 'fitment_target_id', 'fit_note')), claims)
        self.assertEqual(CatalogEdit.objects.count(), edits)
        self.assertEqual(held(self.radiator), ['30L', 'XL', 'Fieldviz'])

    def test_a_value_the_lead_confirmed_as_a_size_is_never_touched(self):
        self.seed()
        run('backfill_fitment', '--apply')
        self.assertEqual(held(self.radiator), ['30L', 'XL', 'Fieldviz'])
        self.assertEqual(held(self.brake), ['Hiace/Prado', 'Super Custom', '2KD'])
        self.assertEqual(held(self.engine), ['2L', '2KD'])
        self.assertEqual(held(self.belt), ['A-32'])
        report = run('backfill_fitment')
        self.assertIn('Kept — 6 value(s) the lead confirmed are sizes', report)
        self.assertIn('Fan Belt · size_options · A-32  a belt section code', report)
        self.assertIn('Salvage Engine 2L · size_options · 2L  two litres or a Toyota engine', report)

    def test_a_refused_value_stays_in_the_list_and_names_its_reason(self):
        self.seed()
        report = run('backfill_fitment')
        for line in ('Radiator · size_options · Fieldviz  the parent make is undecided',
                     'Brake Shoe Set · size_options · Super Custom  a grade or a model of its own',
                     'Motorcycle Brake Shoe · size_options · Super Series  a range (Super 100, Super MX)',
                     'Kesi ya Silikoni · size_options · iPhone 15  the Apple branch is tree-only',
                     'Kesi ya Silikoni · size_options · Tecno  a maker with no model'):
            self.assertIn(line, report)
        run('backfill_fitment', '--apply')
        self.assertEqual(held(self.cover), ['Hot 40 Pro', 'iPhone 15', 'Tecno'])
        self.assertEqual(MasterProductCompatibility.objects.filter(
            fitment_target__name__in=['iPhone 15', 'iPhone 11', 'iPhone 12', 'iPhone 13', 'Tecno',
                                      'Infinix']).count(), 0)
        self.assertIn('Skipped — 8 value(s) named in the audit and not approved to move', report)

    def test_a_chip_naming_two_branches_is_skipped_whole(self):
        self.seed()
        report = run('backfill_fitment')
        self.assertIn('Brake Shoe Set · size_options · Hiace/Prado  one chip names "Toyota > Hiace" and '
                      '"Toyota > Prado"', report)
        run('backfill_fitment', '--apply')
        self.assertIn('Hiace/Prado', held(self.brake))
        self.assertEqual(fits(self.brake), [])

    def test_a_chip_naming_more_than_the_approved_model_is_left_to_a_person(self):
        # ``Hot 40 Pro`` is a different handset than ``Hot 40``: a case for one is not a case for the
        # other, so the approved branch is named and the chip is not claimed for it.
        self.seed()
        report = run('backfill_fitment')
        self.assertIn('Kesi ya Silikoni · size_options · Hot 40 Pro  "Infinix > Hot 40" is approved and '
                      'this says more (pro)', report)
        run('backfill_fitment', '--apply')
        self.assertIn('Hot 40 Pro', held(self.cover))
        self.assertEqual(fits(self.cover), [])

    def test_a_name_is_claimed_against_without_being_rewritten(self):
        self.seed()
        name = self.glass.name
        identity = self.glass.identity_key
        run('backfill_fitment', '--apply')
        self.glass.refresh_from_db()
        # A name is what the duplicate guard folds and what a merchant recognises. Pruning the brackets
        # would fold this row onto every other glass and delete the words a customer types.
        self.assertEqual(self.glass.name, name)
        self.assertEqual(self.glass.identity_key, identity)
        self.assertEqual(MasterProductCompatibility.objects.filter(
            master_product=self.glass).values_list('fit_note', flat=True).distinct().get(),
            f'backfill audit {AUDIT_DAY}, source name')

    def test_a_row_that_is_the_product_itself_claims_nothing(self):
        # The catalogue sells the handsets too. ``Galaxy A15`` with a size ``A15`` is the phone, not a case
        # for it, and only a person can tell the two rows apart.
        self.seed()
        report = run('backfill_fitment')
        self.assertIn('Galaxy A15 · size_options · A15  the row is itself this product', report)
        run('backfill_fitment', '--apply')
        self.assertEqual(fits(self.handset), [])
        self.assertEqual(held(self.handset), ['A15'])

    def test_nothing_is_claimed_until_the_branches_are_filed(self):
        report = run('backfill_fitment')
        self.assertIn('Moves — 0 value(s) on 0 row(s)', report)
        self.assertIn('9 of the skips need the tree filed first', report)
        self.assertIn('run seed_fitment_targets --apply first', report)
        run('backfill_fitment', '--apply')
        self.assertEqual(MasterProductCompatibility.objects.count(), 0)
        self.assertEqual(CatalogEdit.objects.count(), 0)
        self.assertEqual(held(self.radiator), ['Hiace', 'Noah', '30L', 'XL', 'Fieldviz'])

    def test_a_row_in_another_vertical_cannot_claim_a_branch(self):
        # The lane is the whole reason ``Spark`` is a Tecno handset and a Chevrolet: a table read across
        # lanes would answer a vehicle search with a phone case.
        self.seed()
        self.belt.section = self.devices
        self.belt.niche = DEVICES
        self.belt.save()
        report = run('backfill_fitment')
        self.assertNotIn('Fan Belt · size_options · Mazda  →', report)
        run('backfill_fitment', '--apply')
        self.assertEqual(held(self.belt), ['A-32', 'Mazda'])

    def test_a_switched_off_branch_is_not_claimed(self):
        self.seed()
        FitmentTarget.objects.filter(name='Hiace').update(is_active=False)
        report = run('backfill_fitment')
        self.assertIn('Radiator · size_options · Hiace  "Toyota > Hiace" is switched off', report)
        run('backfill_fitment', '--apply')
        self.assertIn('Hiace', held(self.radiator))
        self.assertEqual(fits(self.radiator), ['Toyota > Noah'])

    def test_every_moved_row_is_written_to_the_catalogue_trail(self):
        self.seed()
        run('backfill_fitment', '--apply')
        edit = CatalogEdit.objects.get(master_product=self.radiator, action='edited')
        self.assertEqual(edit.editor_email, f'backfill_fitment {AUDIT_DAY}')
        self.assertEqual([entry['value'] for entry in edit.before['size_options']],
                         ['Hiace', 'Noah', '30L', 'XL', 'Fieldviz'])
        self.assertEqual([entry['value'] for entry in edit.after['size_options']],
                         ['30L', 'XL', 'Fieldviz'])
        self.assertEqual(edit.before['fitments'], [])
        self.assertEqual(set(edit.after['fitments']), {'Toyota > Hiace', 'Toyota > Noah'})
        self.assertEqual(CatalogEdit.objects.filter(action='edited').count(), 5)
        self.assertEqual(CatalogEdit.objects.exclude(action='edited').count(), 0)


class BackfillOrderTests(TestCase):
    """``backfill_variants`` runs after the fitments, or not at all."""

    def setUp(self):
        self.vehicles = CatalogSection.objects.get(key=VEHICLES)
        self.shoe = catalog('Motorcycle Brake Shoe', brand='Bajaj', niche=VEHICLES,
                            section=self.vehicles, size_options=sizes('Boxer', '30L'))
        MasterProductVariant.objects.all().delete()

    def test_apply_refuses_while_an_approved_model_word_is_still_a_size(self):
        run('seed_fitment_targets', '--apply')
        MasterProductVariant.objects.all().delete()
        with self.assertRaises(CommandError) as raised:
            run('backfill_variants', '--apply')
        self.assertIn('refused: 1 size(s) are fitment claims the mapping approved', str(raised.exception))
        self.assertIn('backfill_fitment --apply', str(raised.exception))
        self.assertEqual(MasterProductVariant.objects.count(), 0)

    def test_a_dry_run_reports_the_same_order_without_refusing(self):
        report = run('backfill_variants')
        self.assertIn('1 size(s) on 1 row(s) are fitment claims the mapping approved', report)
        self.assertIn('DRY RUN', report)

    def test_the_variant_walk_runs_once_the_fitment_move_has_been_applied(self):
        # The commands in the order the audit says they belong: branches, claims, then the mirror.
        run('seed_fitment_targets', '--apply')
        run('backfill_fitment', '--apply')
        run('backfill_variants', '--apply')
        self.assertEqual(held(self.shoe), ['30L'])
        self.assertEqual([row.value for row in MasterProductVariant.objects.filter(
            master_product=self.shoe, is_active=True)], ['30L'])


class ReadsAfterApplyTests(TestCase):
    """The point of a claim is that a shop can ask for it once the word has left the size list."""

    def setUp(self):
        self.vehicles = CatalogSection.objects.get(key=VEHICLES)
        self.shoe = catalog('Motorcycle Brake Shoe', brand='Bajaj', niche=VEHICLES,
                            section=self.vehicles, size_options=sizes('Boxer', 'Ax100'))
        run('seed_fitment_targets', '--apply')
        run('backfill_fitment', '--apply')
        self.boxer = FitmentTarget.objects.get(name='Boxer')
        self.merchant = person('backfill-reads-browser')
        self.shop, self.branch, self.owner = make_shop('Duka la Mzungu')
        self.rival_shop, self.rival_branch, self.rival_owner = make_shop('Benki Duka')
        self.line = self.shelve(self.shop, self.branch, '12000')
        self.rival = self.shelve(self.rival_shop, self.rival_branch, '99000')

    def shelve(self, shop, branch, price):
        product = Product.objects.create(
            shop=shop, name='Bajaj Brake Shoe', master_product=self.shoe,
            selling_price=Decimal(price), publish_to_directory=True)
        Inventory.objects.create(product=product, branch=branch, quantity=4)
        return product

    def rows(self, user, shop, **params):
        response = client_for(user).get(SHELVES, {'shopId': str(shop.id), **params})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['results']

    def test_typing_the_word_that_was_pruned_finds_the_shelf(self):
        self.assertEqual([row['name'] for row in self.rows(self.owner, self.shop, search='Boxer')],
                         ['Bajaj Brake Shoe'])
        self.assertEqual(str(self.rows(self.owner, self.shop, search='Boxer')[0]['sellingPrice']),
                         '12000.00')
        self.assertEqual([row['name'] for row in self.rows(self.rival_owner, self.rival_shop,
                                                           search='Ax100')], ['Bajaj Brake Shoe'])

    def test_the_till_reads_the_fits_off_the_shelf_row_itself(self):
        rows = self.rows(self.owner, self.shop, fits=str(self.boxer.pk))
        self.assertEqual([row['id'] for row in rows], [str(self.line.id)])
        # Both claims travel, not just the one that was tapped: the till filters without another round trip.
        self.assertEqual([fit['full_path'] for fit in rows[0]['fitments']],
                         ['Bajaj > Boxer', 'Suzuki > Ax100'])

    def test_the_picker_answers_the_branch_the_backfill_claimed(self):
        response = client_for(self.merchant).get(PICKER, {'niche': VEHICLES, 'fits': str(self.boxer.pk)})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([row['name'] for row in response.data['results']], ['Motorcycle Brake Shoe'])

    def test_a_claim_on_a_shared_row_never_reaches_another_shop_s_shelf(self):
        """Both shops carry the one catalogue row, so the claim is shared and the stock is not."""
        self.assertEqual([row['id'] for row in self.rows(self.owner, self.shop,
                                                        fits=str(self.boxer.pk))], [str(self.line.id)])
        self.assertEqual([row['id'] for row in self.rows(self.rival_owner, self.rival_shop,
                                                        fits=str(self.boxer.pk))], [str(self.rival.id)])
        stranger = client_for(self.rival_owner).get(SHELVES, {
            'shopId': str(self.shop.id), 'fits': str(self.boxer.pk)})
        self.assertEqual(stranger.status_code, 200)
        self.assertEqual(stranger.data['results'], [], 'another tenant\'s shelf leaked through a claim')
