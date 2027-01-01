"""One maker, one row — and the free-text column that still says what the box read.

``Brand`` is the first table that answers for a maker instead of every product typing its own guess,
so these tests own the two ways a normalisation like this goes wrong. The quiet one: the folded key
drifting from the name it is supposed to stand for, which leaves a maker filed twice and the desk
pointing at neither. The loud one: ``backfill_brands`` deciding a spelling it was only asked to
report — a command that rewrites ``brand`` would move the text every reader of the catalogue looks
at, from tap-to-add to the importer, on the day nobody was watching it.

The fold is pinned too, including the pair it deliberately does not join: "TP-Link" and "TP Link"
stay two makers here, because the mark's punctuation is the manufacturer's choice and a command that
guessed it would merge companies that differ by nothing else.
"""
import io

from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.products.catalog_fields import catalog_brand_key
from apps.products.models import Brand, MasterProduct
from apps.products.tests.helpers import catalog


def run_backfill(apply_writes=False):
    out = io.StringIO()
    call_command('backfill_brands', *(('--apply',) if apply_writes else ()), stdout=out)
    return out.getvalue()


class BrandKeyTests(TestCase):
    def test_a_brand_carries_the_same_folding_the_guard_uses(self):
        row = Brand.objects.create(name='  GS   Bata ')
        self.assertEqual(row.name_key, catalog_brand_key('GS Bata'))

    def test_a_maker_spelled_two_ways_is_refused_by_the_database(self):
        Brand.objects.create(name='Bosch')
        # Case, spacing and word order all describe one company, so the second row cannot exist.
        # Asserted against the table rather than a form check, because this is the rule that holds
        # when two curators save at once.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Brand.objects.create(name=' bosch ')

    def test_a_rename_moves_the_key_with_the_name(self):
        # A key that only ever grows would leave the old spelling blocking the maker it was
        # corrected out of, which is a uniqueness rule nobody can file past.
        row = Brand.objects.create(name='Bata GS')
        row.name = 'Bosch'
        row.save()
        self.assertEqual(row.name_key, catalog_brand_key('Bosch'))
        self.assertEqual(Brand.objects.filter(name_key='bosch').count(), 1)

    def test_a_maker_whose_name_hyphen_a_typist_dropped_is_still_two_makers(self):
        Brand.objects.create(name='TP-Link')
        other = Brand.objects.create(name='TP Link')
        self.assertNotEqual(other.name_key, 'tp-link')
        self.assertEqual(Brand.objects.count(), 2)

    def test_a_product_row_survives_its_maker_being_deleted(self):
        # ``SET_NULL`` is the whole reason the link is safe to add before the text goes anywhere:
        # correcting the maker list cannot take a product a thousand shops tap out of the catalogue.
        row = catalog('Spark 20', brand='Tecno')
        row.brand_ref = Brand.objects.create(name='Tecno')
        row.save()
        row.brand_ref.delete()
        row.refresh_from_db()
        self.assertIsNone(row.brand_ref)
        self.assertEqual(row.brand, 'Tecno')


class BackfillBrandsTests(TestCase):
    def test_the_dry_run_reads_the_catalogue_and_writes_nothing(self):
        catalog('Spark 20', brand='Tecno')
        catalog('Spark 40', brand='tecno ')
        catalog('Galaxy A15', brand='Samsung')
        before = sorted(MasterProduct.objects.values_list('pk', 'brand', 'brand_ref_id'))
        output = run_backfill()
        self.assertIn('DRY RUN — nothing written', output)
        self.assertEqual(Brand.objects.count(), 0)
        self.assertEqual(before, sorted(MasterProduct.objects.values_list('pk', 'brand', 'brand_ref_id')))

    def test_the_dry_run_names_the_maker_and_the_spellings_behind_it(self):
        catalog('Spark 20', brand='Tecno')
        catalog('Spark 40', brand='TECNO')
        output = run_backfill()
        # Two spellings, one maker — the number a curator needs before deciding whether to apply,
        # and the line that says which text folded together rather than leaving it to be guessed.
        self.assertIn('1 maker(s), 1 of them spelled more than one way', output)
        self.assertIn("Tecno: 'TECNO' x1, 'Tecno' x1", output)

    def test_apply_files_one_maker_for_every_spelling_that_folds_to_it(self):
        rows = [catalog('Spark 20', brand='Tecno'), catalog('Spark 40', brand=' tecno  '),
                catalog('Spark 30', brand='TECNO')]
        run_backfill(apply_writes=True)
        maker = Brand.objects.get(name_key='tecno')
        # The most-typed spelling wins the name, and the row stored with stray spaces still reaches
        # the maker — the link is written against the column's own value, not the tidied one.
        self.assertEqual(maker.name, 'Tecno')
        self.assertEqual([MasterProduct.objects.get(pk=row.pk).brand_ref_id for row in rows],
                         [maker.pk] * 3)

    def test_apply_leaves_the_brand_text_on_every_row_exactly_as_it_was(self):
        catalog('Spark 20', brand='Tecno')
        catalog('Spark 40', brand=' tecno  ')
        catalog('Galaxy A15', brand='Samsung')
        typed = sorted(MasterProduct.objects.values_list('pk', 'brand'))
        identity = sorted(MasterProduct.objects.values_list('pk', 'identity_key'))
        run_backfill(apply_writes=True)
        self.assertEqual(typed, sorted(MasterProduct.objects.values_list('pk', 'brand')))
        # ``identity_key`` is folded from the same text, so a link that rewrote anything would show
        # up here first: the duplicate guard would silently start answering for a different product.
        self.assertEqual(identity, sorted(MasterProduct.objects.values_list('pk', 'identity_key')))

    def test_a_row_with_no_maker_typed_is_left_alone(self):
        row = catalog('Loose cable', brand='')
        output = run_backfill(apply_writes=True)
        self.assertIn('1 row(s) carry no brand text', output)
        self.assertEqual(Brand.objects.count(), 0)
        row.refresh_from_db()
        self.assertIsNone(row.brand_ref)

    def test_running_it_a_second_time_files_nothing_and_relinks_nothing(self):
        catalog('Spark 20', brand='Tecno')
        run_backfill(apply_writes=True)
        maker = Brand.objects.get(name_key='tecno')
        output = run_backfill(apply_writes=True)
        self.assertEqual(Brand.objects.count(), 1)
        self.assertIn('every maker in the catalogue is already filed', output)
        self.assertIn('Filed 0 Brand row(s) and linked 0 product(s)', output)
        # The link is the state, not the run: a re-run must not create a second row for one maker
        # or leave the product pointing anywhere else.
        self.assertEqual(MasterProduct.objects.get(brand='Tecno').brand_ref_id, maker.pk)

    def test_a_maker_already_filed_is_linked_without_being_renamed(self):
        # A curator files the maker first, in their own spelling. The backfill links to that row
        # rather than filing a second one for the text the typists used, and rather than overwriting
        # the name the curator chose with the spelling that happens to be most common.
        catalog('Spark 20', brand='tecno')
        catalog('Spark 40', brand='Tecno')
        made = Brand.objects.create(name='TECNO')
        run_backfill(apply_writes=True)
        made.refresh_from_db()
        self.assertEqual(Brand.objects.count(), 1)
        self.assertEqual(made.name, 'TECNO')
        self.assertEqual(made.master_products.count(), 2)

    def test_a_maker_named_differently_is_not_assumed_to_be_the_same_one(self):
        # "Tecno Mobile" folds to a different key, so the rows stay unlinked: guessing that a longer
        # company name is the same maker as a short one is a curator's decision on the Brands page.
        catalog('Spark 20', brand='Tecno')
        made = Brand.objects.create(name='Tecno Mobile')
        run_backfill(apply_writes=True)
        self.assertEqual(Brand.objects.count(), 2)
        self.assertEqual(made.master_products.count(), 0)
        self.assertEqual(MasterProduct.objects.get(brand='Tecno').brand_ref.name, 'Tecno')
