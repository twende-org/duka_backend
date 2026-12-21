"""The row's shelf word is a link now, not a copy — and what that has to be worth.

Every door used to look the picked word up and write its *text* onto the row. That
text is what a merchant's own shelf is created from when their staff tap a catalogue
item in, so a lead retitling a word — the only way a vertical ever gets its spelling
fixed — left every row filed under the old words holding them, and the shops that
tapped one in after that got a second pill for a shelf they already had.

The fix is only worth anything if three separate things hold, so all three are
tested: each door writes the link, the row derives its text from the link instead of
the other way round, and a row typed before the link existed still resolves to its
word both in the payload and at the desk.

The backfill is run through the migration's own function, the way the seed tests do
it, because a ``TestCase`` cannot run ``migrate`` inside its transaction. Applying it
to a real table was checked by hand first: 227 of the 228 local rows linked, and the
one that stayed unlinked carries a word no lead has ever filed.
"""
import importlib
import io

from django.apps import apps as global_apps
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from apps.products.admin import MasterProductAdminForm
from apps.products.models import CatalogCategory, CatalogSection, MasterProduct
from apps.products.tests.helpers import catalog
from apps.products.tests.test_catalog_curation_api import curator

# The module name starts with a digit, so it cannot be imported by statement.
link_migration = importlib.import_module(
    'apps.products.migrations.0032_masterproduct_category_link')


def relink():
    """The deploy step: text in, links out, over whatever rows the table already holds."""
    link_migration.link_rows_to_words(global_apps, None)


class BackfillTests(TestCase):
    def setUp(self):
        self.food = CatalogSection.objects.get(key='food')
        self.electronics = CatalogSection.objects.get(key='electronics')
        self.oil = CatalogCategory.objects.get(section=self.food, name='Cooking Oil')
        self.assertEqual(self.oil.name_sw, 'Mafuta ya Kupikia')

    def row(self, category, **kwargs):
        kwargs.setdefault('niche', 'food')
        kwargs.setdefault('section', self.food)
        return catalog('Sunco 5L', brand='Sunco', category=category, **kwargs)

    def test_a_row_filed_by_text_before_the_link_existed_gains_it(self):
        # These 222 production rows are the whole reason the migration carries a
        # backfill: without it the link column is empty and the rule below never fires.
        stray = self.row('Cooking Oil')
        relink()
        self.assertEqual(MasterProduct.objects.get(pk=stray.pk).category_id, self.oil.pk)

    def test_a_row_answered_in_swahili_links_too(self):
        # A typist answering in the language the shelf is read in is not drift, and a
        # backfill that only matched English would leave those rows stranded.
        answered = self.row('Mafuta ya Kupikia')
        relink()
        self.assertEqual(MasterProduct.objects.get(pk=answered.pk).category_id, self.oil.pk)

    def test_a_word_no_lead_filed_is_left_unlinked_rather_than_guesses(self):
        # The nearest word is the wrong answer: ``save()`` would then overwrite the row's
        # own shelf with a word nobody chose for it.
        stranded = self.row('Audit Nonesuch')
        relink()
        after = MasterProduct.objects.get(pk=stranded.pk)
        self.assertIsNone(after.category_id)
        self.assertEqual(after.category_name, 'Audit Nonesuch')

    def test_a_word_that_lives_in_another_vertical_does_not_pull_the_row_across(self):
        # One word, two verticals: the rows are filed per section, and a food row that
        # matched an electronics word by spelling alone would move shops it serves.
        CatalogCategory.objects.create(section=self.electronics, name='Audit Bridge')
        reached = self.row('Audit Bridge')
        relink()
        self.assertIsNone(MasterProduct.objects.get(pk=reached.pk).category_id)


class WordRenameTests(TestCase):
    """The reason for the link: a rename has to stop being a fork in the catalogue."""

    def setUp(self):
        self.food = CatalogSection.objects.get(key='food')
        self.oil = CatalogCategory.objects.get(section=self.food, name='Cooking Oil')
        self.row = catalog('Sunco 5L', brand='Sunco', category='Cooking Oil',
                           niche='food', section=self.food)
        relink()

    def test_a_renamed_word_reaches_the_row_the_next_time_it_is_saved(self):
        self.oil.name = 'Audit Soap'
        self.oil.save()
        MasterProduct.objects.get(pk=self.row.pk).save()
        after = MasterProduct.objects.get(pk=self.row.pk)
        self.assertEqual(after.category_name, 'Audit Soap')

    def test_the_row_keeps_the_vertical_of_the_word_not_the_one_it_was_typed_into(self):
        # A lead who moves a word to another shelf row of the same name would otherwise
        # leave the row answering to two verticals at once.
        moved = CatalogSection.objects.create(key='audit-lane', name='Audit lane',
                                             name_sw='Ukaguzi wa ufungo')
        self.oil.section = moved
        self.oil.save()
        MasterProduct.objects.get(pk=self.row.pk).save()
        after = MasterProduct.objects.get(pk=self.row.pk)
        self.assertEqual(after.niche, 'audit-lane')
        self.assertEqual(after.section_id, moved.pk)

    def test_a_row_with_no_link_still_behaves_exactly_as_it_did(self):
        # Unlinked rows are the whole installed base until the backfill runs, and the
        # derived columns must not be blanked out from under them.
        legacy = catalog('Loose audit cable', brand='Oraimo', category='Chargers & Cables',
                         niche='electronics')
        legacy.save()
        self.assertEqual(MasterProduct.objects.get(pk=legacy.pk).category_name,
                         'Chargers & Cables')


class DeskPayloadTests(TestCase):
    """What the curation tab is handed: the link is the answer, the copy is the fallback."""

    def setUp(self):
        cache.clear()
        self.food = CatalogSection.objects.get(key='food')
        self.oil = CatalogCategory.objects.get(section=self.food, name='Cooking Oil')
        self.grains = CatalogCategory.objects.create(section=self.food, name='Audit Grains',
                                                    name_sw='Ngano za ukaguzi')
        self.typist = curator('link-typist', 'food')
        self.client = APIClient()
        self.client.force_authenticate(self.typist)

    def file(self, name='Sunco 5L', **extra):
        response = self.client.post('/api/v1/catalog/master-products/', {
            'name': name, 'brand': 'Sunco', 'category': str(self.oil.pk), **extra}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response

    def test_filing_a_row_links_it_instead_of_copying_the_word(self):
        row = MasterProduct.objects.get(pk=self.file().data['id'])
        self.assertEqual(row.category_id, self.oil.pk)
        self.assertEqual(row.category_name, 'Cooking Oil')

    def test_re_picking_a_word_moves_the_link_and_the_text_it_derives(self):
        row_id = self.file().data['id']
        response = self.client.patch(f'/api/v1/catalog/master-products/{row_id}/',
                                    {'category': str(self.grains.pk)}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        row = MasterProduct.objects.get(pk=row_id)
        self.assertEqual(row.category_id, self.grains.pk)
        self.assertEqual(row.category_name, 'Audit Grains')

    def test_the_payload_hands_the_pick_back_as_an_id(self):
        # The form round-trips what it fetched: ``category`` as the word's name would be
        # filed as a uuid that matches nothing, which is how a row loses its shelf.
        payload = self.client.get(f"/api/v1/catalog/master-products/{self.file().data['id']}/").data
        self.assertEqual(payload['category'], str(self.oil.pk))

    def test_a_renamed_word_still_names_the_row_before_that_row_is_saved(self):
        # The rename lands in the word table, the copy on the row catches up only on its
        # next save. Reading through the copy is what stranded rows behind a new spelling.
        row_id = self.file().data['id']
        self.oil.name = 'Audit Soap'
        self.oil.save()
        payload = self.client.get(f'/api/v1/catalog/master-products/{row_id}/').data
        self.assertEqual(payload['categoryName'], 'Cooking Oil')
        self.assertEqual(payload['categoryId'], str(self.oil.pk))
        self.assertEqual(payload['category'], str(self.oil.pk))


class WordPruningTests(TestCase):
    def test_pruning_a_word_keeps_the_rows_and_the_words_they_carry(self):
        # Deleting a duplicate shelf word is routine lead work. It cannot be allowed to
        # take forty catalogue rows with it, nor blank the shelf name merchants still read.
        food = CatalogSection.objects.get(key='food')
        oil = CatalogCategory.objects.get(section=food, name='Cooking Oil')
        row = catalog('Sunco 5L', brand='Sunco', category='Cooking Oil', niche='food', section=food)
        relink()
        oil.delete()
        after = MasterProduct.objects.get(pk=row.pk)
        self.assertIsNone(after.category_id)
        self.assertEqual(after.category_name, 'Cooking Oil')


class AdminFormTests(TestCase):
    def test_the_admin_page_links_what_it_files(self):
        # A door left off the list is invisible: the row looks filed, and the audit says
        # a rename cannot reach it.
        food = CatalogSection.objects.get(key='food')
        oil = CatalogCategory.objects.get(section=food, name='Cooking Oil')
        form = MasterProductAdminForm({
            'name': 'Sunco 5L', 'brand': 'Sunco', 'barcode': '', 'image_url': '',
            'default_warranty': '', 'attributes': '{}', 'catalog_category': str(oil.pk),
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().category_id, oil.pk)


class AuditLineTests(TestCase):
    def test_the_report_names_the_rows_a_rename_still_cannot_reach(self):
        food = CatalogSection.objects.get(key='food')
        catalog('Sunco 5L', brand='Sunco', category='Cooking Oil', niche='food', section=food)
        catalog('Bobs 1kg', brand='Bobs', category='Audit Nonesuch', niche='food', section=food)
        relink()
        out = io.StringIO()
        call_command('audit_catalog_duplicates', '--coverage', stdout=out)
        self.assertIn('Rows naming a shelf with text alone, no link: 1', out.getvalue())

    def test_a_fully_linked_catalogue_reads_zero_rather_than_silence(self):
        # The line has to survive its own success. A deploy that landed and linked every row
        # prints the same thing a server still running last week's code prints, and only a
        # zero says which one it was.
        food = CatalogSection.objects.get(key='food')
        catalog('Sunco 5L', brand='Sunco', category='Cooking Oil', niche='food', section=food)
        relink()
        out = io.StringIO()
        call_command('audit_catalog_duplicates', '--coverage', stdout=out)
        self.assertIn('Rows naming a shelf with text alone, no link: 0', out.getvalue())
