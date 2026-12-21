"""One product code, one owner — including the codes no column could reach.

A manufacturer prints one code per box, so the catalogue may hold it once. Until this package the
only place a code lived was ``MasterProduct.barcode``, a non-unique column checked by a
read-then-write warning, while the code printed on a *size* or a *colour* sat inside a JSON option
list — outside every index, every constraint, and every lookup. Two rows could each file one box as
their own "30L", and the till that scanned it had no way to pick.

So the codes are an index now (``MasterProductCode``), rebuilt from the row on every full save, and
the doors ask it instead of the column. These tests cover the index and its folding, the guard that
reads it, the desk that refuses on it, the migration that seeded it, and the report that says out
loud how many boxes two rows still claim.
"""
import importlib
from io import StringIO

from django.apps import apps as global_apps
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from rest_framework.test import APIClient

from apps.products.catalog_fields import catalog_code_key, code_entries_for
from apps.products.models import (
    CatalogCategory, CatalogSection, MasterProduct, MasterProductCode,
)
from apps.products.services import catalog_barcode_clash, catalog_code_clashes, code_claim
from apps.products.tests.helpers import catalog
from apps.products.tests.test_catalog_curation_api import curator

codes_migration = importlib.import_module('apps.products.migrations.0033_masterproduct_codes')

FAMILY = '6181000000017'
SIZE = '6181000000024'
COLOUR = '6181000000031'


class IndexTests(TestCase):
    """What the row writes into the index, and when."""

    def test_a_filed_row_indexes_its_own_code_and_each_option_s(self):
        row = catalog('Ndoo', brand='Dawid', barcode=FAMILY,
                      size_options=[{'value': '30L', 'barcode': SIZE}],
                      colour_options=[{'value': 'nyekundu', 'barcode': COLOUR}])
        claims = {c.code: (c.scope, c.option_value) for c in row.codes.all()}
        self.assertEqual(claims, {FAMILY: ('row', ''), SIZE: ('size', '30L'),
                                  COLOUR: ('colour', 'nyekundu')})

    def test_a_code_typed_with_spacing_is_the_same_code(self):
        # The sheet exports "618-1000 0000-24" and the camera returns the digits, and a till cannot
        # be told it scanned a code the catalogue holds under a different spacing.
        catalog('Ndoo', brand='Dawid', size_options=[{'value': '30L', 'barcode': ' 618-1000 0000-24 '}])
        self.assertEqual(catalog_barcode_clash('6181000000024'), MasterProduct.objects.get())
        self.assertEqual(catalog_code_key('618-1000 0000-24'), catalog_code_key('6181000000024'))

    def test_clearing_a_code_releases_it_for_the_next_filing(self):
        row = catalog('Ndoo', brand='Dawid', barcode=FAMILY)
        row.barcode = ''
        row.save()
        self.assertFalse(MasterProductCode.objects.filter(code_key=catalog_code_key(FAMILY)).exists())

    def test_a_partial_save_leaves_the_index_to_the_last_full_picture(self):
        # ``update_fields`` says which columns were written. Rebuilding from an object whose code
        # columns were only ever edited in memory would claim a box the database does not hold.
        row = catalog('Ndoo', brand='Dawid')
        row.barcode = FAMILY
        row.save(update_fields=['name'])
        self.assertEqual(MasterProductCode.objects.count(), 0)

    def test_one_row_cannot_claim_the_same_box_twice(self):
        catalog('Ndoo', brand='Dawid', barcode=FAMILY,
                size_options=[{'value': '30L', 'barcode': FAMILY}])
        claims = MasterProductCode.objects.all()
        self.assertEqual(claims.count(), 1)
        self.assertEqual(claims.first().scope, 'row')

    def test_the_database_itself_refuses_a_second_owner(self):
        catalog('Ndoo', brand='Dawid', barcode=FAMILY)
        with transaction.atomic(), self.assertRaises(IntegrityError):
            MasterProductCode.objects.create(
                master=catalog('Keti', brand='Dawid', category='Chairs'), code=FAMILY,
                code_key=catalog_code_key(FAMILY))

    def test_deleting_the_row_takes_its_claims_with_it(self):
        row = catalog('Ndoo', brand='Dawid', barcode=FAMILY)
        row.delete()
        self.assertEqual(MasterProductCode.objects.count(), 0)


class GuardTests(TestCase):
    """The question every door asks: who holds this code."""

    def setUp(self):
        self.bucket = catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil',
                              size_options=[{'value': '30L', 'barcode': SIZE}])

    def test_a_code_hiding_in_an_option_list_now_clashes(self):
        # This is the whole package in one line: the digits were never in a column, so no guard
        # could see them, and a second typist filing the same box would have succeeded silently.
        self.assertEqual(catalog_barcode_clash(SIZE), self.bucket)

    def test_a_clash_says_which_option_the_code_was_printed_on(self):
        clashes = catalog_code_clashes(code_entries_for('', [{'value': '25L', 'barcode': SIZE}], []))
        self.assertEqual(len(clashes), 1)
        # The rival's own option is the part that turns "taken" into an instruction: the typist is
        # holding a 25L bucket and is told the catalogue already sells that box as 30L.
        code, scope, option, owner, held = clashes[0]
        self.assertEqual((code, scope, option, owner, held),
                         (SIZE, 'size', '25L', self.bucket, '30L'))

    def test_a_row_editing_its_own_code_is_not_a_clash_with_itself(self):
        self.assertIsNone(catalog_barcode_clash(SIZE, exclude=self.bucket))

    def test_a_rejected_row_holds_no_box_hostage(self):
        catalog('Kitovu', brand='Dawid', review_status='rejected', barcode=FAMILY)
        self.assertIsNone(catalog_barcode_clash(FAMILY))

    def test_a_re_filing_takes_the_code_off_the_row_that_was_turned_down(self):
        # Rejection releases a code the same way it releases a name, or the honest second attempt
        # would be refused by a row no merchant will ever be shown.
        dead = catalog('Kitovu', brand='Dawid', review_status='rejected', barcode=FAMILY)
        fresh = catalog('Kitovu', brand='Dawid', barcode=FAMILY)
        self.assertEqual(code_claim(FAMILY).master_id, fresh.pk)
        self.assertFalse(MasterProductCode.objects.filter(master=dead).exists())

    def test_a_scan_answers_with_the_option_it_was_printed_on(self):
        claim = code_claim('618 1000000024')
        self.assertEqual((claim.option_value, claim.scope), ('30L', 'size'))
        self.assertEqual(claim.master, self.bucket)

    def test_a_blank_code_belongs_to_nobody(self):
        self.assertIsNone(code_claim(''))
        self.assertIsNone(catalog_barcode_clash(None))
        self.assertEqual(catalog_code_clashes([('', 'row', '')]), [])


class DeskDoorTests(TestCase):
    """The typing form, where a code is most often typed twice by accident."""

    def setUp(self):
        self.food = CatalogSection.objects.get(key='food')
        self.oil = CatalogCategory.objects.get(section=self.food, name='Cooking Oil')
        self.lead = curator('code-lead', 'food', lead=True)
        self.client = APIClient()
        self.client.force_authenticate(self.lead)

    def payload(self, **extra):
        return {'name': 'Ndoo', 'brand': 'Dawid', 'category': str(self.oil.pk), **extra}

    def file(self, **extra):
        return self.client.post('/api/v1/catalog/master-products/', self.payload(**extra),
                                format='json')

    def test_the_desk_refuses_a_size_code_another_row_owns(self):
        first = self.file(sizeOptions=[{'value': '30L', 'barcode': SIZE}])
        self.assertEqual(first.status_code, 201, first.data)
        again = self.file(name='Ndoo Kuu', sizeOptions=[{'value': '20L', 'barcode': SIZE}])
        self.assertEqual(again.status_code, 400, again.data)
        self.assertIn('sizeOptions', again.data)
        self.assertIn('as "30L"', str(again.data))
        self.assertIn('Dawid Ndoo', str(again.data))
        self.assertEqual(MasterProduct.objects.count(), 1)
        self.assertEqual(MasterProductCode.objects.count(), 1)

    def test_the_desk_still_refuses_a_code_on_the_row_itself(self):
        self.assertEqual(self.file(barcode=FAMILY).status_code, 201)
        again = self.file(name='Ndoo Kuu', barcode=FAMILY)
        self.assertEqual(again.status_code, 400, again.data)
        self.assertIn('barcode', again.data)

    def test_editing_a_row_can_reuse_a_code_it_already_holds(self):
        created = self.file(sizeOptions=[{'value': '30L', 'barcode': SIZE}])
        edited = self.client.patch(f"/api/v1/catalog/master-products/{created.data['id']}/",
                                   {'sizeOptions': [{'value': '30L', 'barcode': SIZE},
                                                    {'value': '50L', 'barcode': COLOUR}]},
                                   format='json')
        self.assertEqual(edited.status_code, 200, edited.data)
        self.assertEqual(MasterProductCode.objects.count(), 2)

    def test_a_lead_re_filing_what_was_turned_down_gets_the_box_back(self):
        created = self.file(barcode=FAMILY)
        self.client.post(f"/api/v1/catalog/master-products/{created.data['id']}/reject/")
        again = self.file(name='Ndoo Bora', barcode=FAMILY)
        self.assertEqual(again.status_code, 201, again.data)
        self.assertEqual(str(code_claim(FAMILY).master_id), again.data['id'])

    def test_the_desk_finds_a_row_by_a_code_it_holds_on_a_size(self):
        # The lookup has to work before the refusal does: a lead who types the digits and is told
        # "nothing filed" files the duplicate they came to check for.
        self.file(sizeOptions=[{'value': '30L', 'barcode': SIZE}])
        found = self.client.get('/api/v1/catalog/master-products/', {'q': '618 1000 000024'})
        self.assertEqual([row['name'] for row in found.data['results']], ['Ndoo'])


class BackfillTests(TestCase):
    """The migration that seeded the index from data no query could reach before."""

    def setUp(self):
        self.rows = [
            catalog('Ndoo', brand='Dawid', barcode=FAMILY,
                    size_options=[{'value': '30L', 'barcode': SIZE}]),
            catalog('Keti', brand='Buy', category='Chairs', colour_options=[
                {'value': 'nyekundu', 'barcode': COLOUR}]),
        ]

    def claims(self):
        return sorted((c.code_key, str(c.master_id)) for c in MasterProductCode.objects.all())

    def rebuild(self):
        MasterProductCode.objects.all().delete()
        codes_migration.backfill_codes(global_apps, None)

    def test_the_backfill_sees_the_codes_hiding_in_the_option_lists(self):
        MasterProductCode.objects.all().delete()
        self.assertEqual(MasterProductCode.objects.count(), 0)
        self.rebuild()
        self.assertEqual(self.claims(), sorted(
            (catalog_code_key(code), str(row.pk))
            for row in self.rows for code, _s, _o in row.code_entries() if code.strip()))

    def test_it_can_run_twice_without_inventing_claims(self):
        before = self.claims()
        self.rebuild()
        self.assertEqual(self.claims(), before)

    def test_a_box_two_rows_share_goes_to_the_one_a_merchant_can_reach(self):
        # Dev data held exactly this before the rule: a switched-off bucket and a live phone case
        # filed with one code. The retired row cannot be sold by scan, so the claim is worthless
        # on it.
        shared = '6181000000048'
        retired = catalog('Bara', brand='Dawid', is_active=False, barcode=shared)
        live = catalog('Kesi', brand='Oraimo', category='Phone Cases', barcode=shared)
        self.assertTrue(live.is_active)
        MasterProductCode.objects.all().delete()
        self.rebuild()
        self.assertEqual(code_claim(shared).master_id, live.pk)
        self.assertEqual(MasterProductCode.objects.filter(master=retired).count(), 0)

    def test_the_reverse_empties_the_index_and_re_applying_fills_it(self):
        before = self.claims()
        codes_migration.drop_codes(global_apps, None)
        self.assertEqual(MasterProductCode.objects.count(), 0)
        self.rebuild()
        self.assertEqual(self.claims(), before)


class AuditCodeLinesTests(TestCase):
    """The report a deploy is judged on, which has to read zero rather than say nothing."""

    def run_scan(self, *args):
        buffer = StringIO()
        call_command('audit_catalog_duplicates', *args, stdout=buffer)
        return buffer.getvalue()

    def test_a_shared_box_is_named_with_the_option_it_was_printed_on(self):
        catalog('Ndoo', brand='Dawid', size_options=[{'value': '30L', 'barcode': SIZE}])
        catalog('Kesi', brand='Oraimo', category='Phone Cases',
                colour_options=[{'value': 'iPhone 16', 'barcode': SIZE}])
        output = self.run_scan()
        self.assertIn('Same product code: 1 clash(es)', output)
        self.assertIn(SIZE, output)
        self.assertIn('on "30L"', output)
        self.assertIn('on "iPhone 16"', output)

    def test_the_claim_line_counts_the_row_that_lost_the_box(self):
        catalog('Ndoo', brand='Dawid', size_options=[{'value': '30L', 'barcode': SIZE}])
        catalog('Kesi', brand='Oraimo', category='Phone Cases',
                colour_options=[{'value': 'iPhone 16', 'barcode': SIZE}])
        self.assertIn('Codes the index gives to another row: 1', self.run_scan('--coverage'))

    def test_a_clean_table_reads_zero_not_silence(self):
        catalog('Ndoo', brand='Dawid', barcode=FAMILY)
        output = self.run_scan('--coverage')
        self.assertIn('Same product code: 0 clash(es)', output)
        self.assertIn('Codes the index gives to another row: 0', output)
        self.assertIn('1 codes counted across those rows, on 1 distinct boxes', output)
