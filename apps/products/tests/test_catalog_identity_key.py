"""The row's own identity column, and the database rule that now stands behind the guard.

``catalog_name_clash`` has always refused a second row for one product, but it refused it in
Python: ask the question, scan the names, then write. Two typists a second apart both get a
clean answer, both write, and the catalogue ends up holding "Spark 20" twice — which every
shop then sees as two shelves. So the folding now lives on the row as ``identity_key``, the
guard reads it from an index, and the table itself refuses whoever loses the race.

These tests own the ways that can go wrong: the column drifting from the name it folds, the
rule reaching a row no merchant would ever be shown, the desk crashing instead of refusing when
it fires, and a row renamed without releasing the spelling it was corrected out of.
"""
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.products.catalog_fields import catalog_identity
from apps.products.models import MasterProduct
from apps.products.services import catalog_name_clash, identity_conflict_note
from apps.products.tests.helpers import catalog

from .test_catalog_curation_api import CurationApiTests


class IdentityColumnTests(TestCase):
    def test_a_filed_row_carries_the_same_folding_the_guard_computes(self):
        row = catalog('  SPARK   20 ', brand=' tecno ')
        self.assertEqual(row.identity_key, catalog_identity('tecno', 'spark 20'))

    def test_a_rename_moves_the_key_with_the_name(self):
        # The stored form is what the rule reads, so a row corrected out of a bad spelling has
        # to release it. A key that only ever grows is a constraint nobody can file past.
        row = catalog('  SPARK   20 ')
        row.name = 'Spark 30'
        row.save()
        self.assertEqual(row.identity_key, catalog_identity('Tecno', 'Spark 30'))
        self.assertEqual(catalog_name_clash('SPARK  20', 'Tecno'), None)

    def test_two_spellings_of_one_product_leave_one_row(self):
        catalog('Ndoo 20 Litres', brand='', category='')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                catalog('ndoo 20L', brand='', category='')

    def test_a_row_with_nothing_typed_does_not_hold_the_blank_key(self):
        # A name and brand both empty fold to an empty key, which happens on a half-built row.
        # Two of them must coexist, or this is a NOT NULL constraint wearing a different hat.
        catalog('', brand='')
        catalog('  ', brand='   ')
        self.assertEqual(MasterProduct.objects.filter(identity_key='').count(), 2)

    def test_a_product_a_lead_turned_down_can_be_filed_again(self):
        # The promise the constraint must not break: a rejected row is not what merchants are
        # shown, so it cannot hold a product hostage against the re-filing the guard allows.
        catalog('Spark 20', review_status='rejected')
        again = catalog('Spark 20', review_status='pending')
        self.assertEqual(again.review_status, 'pending')


class IndexedGuardTests(TestCase):
    def test_the_guard_answers_from_the_stored_key_instead_of_a_name_scan(self):
        kept = catalog('Sunco cooking oil 5L', brand='Sunco')
        # Word order and the measure's spelling both differ; the folded identity does not. One
        # query is the whole point of the column, so it is asserted rather than assumed.
        with self.assertNumQueries(1):
            self.assertEqual(catalog_name_clash('5L sunco Cooking oil', 'SUNCO'), kept)

    def test_the_note_names_the_row_that_was_filed_first(self):
        catalog('Ndoo 5L', brand='Kende')
        # Two words, not a row: the create the database refused never became one, and the
        # person still holding the form is holding a name and a brand.
        note = identity_conflict_note('  NDOO   5 litres ', 'kende')
        self.assertIn('"Kende Ndoo 5L"', note)
        self.assertIn('approved', note)

    def test_no_note_is_invented_when_nothing_holds_the_product(self):
        self.assertIsNone(identity_conflict_note('Nothing like it', 'Nobody'))


class DeskRaceTests(CurationApiTests):
    """Two typists, one product, one row — and the loser reads a refusal, not a crash."""

    def test_the_desk_names_the_row_instead_of_failing(self):
        catalog('Sunco 5L', brand='Sunco', niche='food', category='Cooking Oil',
                section=self.food, review_status='approved')
        # The guard's read and the write are separate statements, so a row can land between them.
        # Making the guard see nothing is the only honest way to stage that in a test.
        with patch('api.v1.serializers.products.catalog_name_clash', return_value=None):
            response = self.create(self.as_typist, name='SUNCO 5 litres')
        self.assertEqual(response.status_code, 400, getattr(response, 'content', b'')[:400])
        self.assertIn('Sunco 5L', str(response.content))
        self.assertEqual(MasterProduct.objects.filter(brand='Sunco').count(), 1)
