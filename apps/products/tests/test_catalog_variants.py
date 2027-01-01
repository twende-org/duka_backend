"""One row per product, with its sizes and colours as answers (slice 3).

Before this, the way to file a bucket that comes in three sizes was three rows, because
the desk said so: *"name each row after its size, like 'Ndoo 20L', or the next size files as
a duplicate"*. That made a typist's typing create a shelf. A lead approving "Ndoo 20L"
approved a product the shop does not sell, "Ndoo 20 Litres" filed beside it as a fourth row,
and every merchant's picker showed one bucket split four ways.

Now the sizes live on the row, so the tests here hold four things: the lists are shaped the
same way at every door that can write them, a filing that is really a second size is sent
back to the row instead of accepted as a new product, a value that is already on offer stays
a plain duplicate, and a row nobody gave an option list to behaves exactly as it did before
this existed — which is the whole catalogue as it stands today.
"""
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from apps.products.catalog_ai import offered_words, shape_drafts
from apps.products.catalog_fields import (
    VARIANT_MAX, clean_variant_options, offers_variant, variant_advice, variant_lists,
)
from apps.products.models import CatalogCategory, CatalogEdit, CatalogSection, MasterProduct
from apps.products.services import catalog_snapshot, catalog_variant_clash
from apps.products.tests.helpers import catalog, filed_makers
from apps.users.models import User

SHEET_HEADER = ('name,brand,category,section,barcode,image_url,warranty,requires_imei,'
                'sizes,colours')


def person(username, **flags):
    return User.objects.create_user(username=username, email=f'{username}@example.com', **flags)


def curator(username, *sections, lead=False):
    user = person(username, is_catalog_curator=True, is_catalog_lead=lead)
    user.catalog_sections.set(CatalogSection.objects.filter(key__in=list(sections)))
    return user


class OptionListShapeTests(TestCase):
    """The one cleaner every door runs its answer through."""

    def values(self, raw):
        return [option['value'] for option in clean_variant_options(raw)]

    def test_a_comma_run_is_the_same_answer_as_a_list_of_chips(self):
        self.assertEqual(self.values('20L, 30L · 50L'), ['20L', '30L', '50L'])
        self.assertEqual(self.values(['20L', '30L', '50L']), ['20L', '30L', '50L'])

    def test_two_spellings_of_one_size_are_stored_once(self):
        # The fold is what the duplicate guard compares on, so it is what the list dedupes on
        # too: 20L and 20 litres are one size, and storing both would put two chips on the
        # picker for the one thing a shop stocks.
        self.assertEqual(self.values(['20L', '20 litres', 'lita 20', '30L']), ['20L', '30L'])

    def test_a_value_keeps_the_spelling_the_typist_used(self):
        # A shoe size is not a measure this module can canonicalise, and a colour is a word a
        # till prints on a label. Folding is for comparing, never for rewriting.
        self.assertEqual(self.values(['UK 43', 'nyekundu', 'Kids 30']), ['UK 43', 'nyekundu', 'Kids 30'])
        self.assertEqual(self.values(['42/43']), ['42/43'])

    def test_a_barcode_belongs_to_the_size_not_to_the_family(self):
        # The same bucket in two sizes carries two codes, and a till scanning one has to find
        # the row it scanned rather than the family it belongs to.
        stored = clean_variant_options([
            {'value': '20L', 'barcode': '6181000000017'},
            {'value': '30L', 'barcode': ''},
        ])
        self.assertEqual([option['barcode'] for option in stored], ['6181000000017', ''])

    def test_a_list_is_bounded_and_never_carries_junk(self):
        self.assertEqual(len(clean_variant_options([f'{n}L' for n in range(1, 40)])), VARIANT_MAX)
        self.assertEqual(clean_variant_options([None, {}, '   ', 0, []]), [])
        self.assertEqual(self.values({'a': '20L', 'b': '30L'}), ['20L', '30L'])
        self.assertEqual(self.values(''), [])
        self.assertEqual(self.values(None), [])
        self.assertEqual(len(self.values(['x' * 120])[0]), 40)


class AdviceTests(TestCase):
    """What a typist is told instead of being told to name a row after its size."""

    def test_a_row_that_lists_sizes_points_at_its_own_list(self):
        row = catalog('Ndoo', brand='Dawid', size_options=[{'value': '20L', 'barcode': ''}])
        message = variant_advice(row, ['50L'], named=True)
        self.assertIn('"Dawid Ndoo" is already in the catalogue', message)
        self.assertIn('It comes in 20L', message)
        self.assertIn('Saizi / Rangi', message)

    def test_a_size_the_row_already_offers_gets_no_advice(self):
        row = catalog('Ndoo', brand='Dawid', size_options=[{'value': '20 litres', 'barcode': ''}])
        self.assertEqual(variant_advice(row, ['20L']), '')
        self.assertTrue(offers_variant(row, '20L'))

    def test_a_rows_own_answer_counts_as_a_size_it_offers(self):
        # Filed before variants existed, with the size in the details: the row does offer 20L,
        # so telling the typist to add it to a list would send them editing a row that says it.
        row = catalog('Ndoo', brand='Dawid', attributes={'size': '20L'})
        self.assertTrue(offers_variant(row, 'lita 20'))
        self.assertFalse(offers_variant(row, '30L'))

    def test_a_row_with_nothing_to_offer_says_so_without_inventing_a_list(self):
        row = catalog('Ndoo', brand='Dawid')
        self.assertEqual(variant_lists(row), ([], []))
        self.assertIn('not a different product', variant_advice(row, ['50L']))


class GuardTests(TestCase):
    """The family guard: a second size written into a name is not a second product."""

    def test_a_new_size_written_into_the_name_is_refused(self):
        catalog('Ndoo', brand='Dawid', size_options=[{'value': '20L', 'barcode': ''}])
        self.assertIn('It comes in 20L', catalog_variant_clash('Ndoo 50L', 'Dawid'))

    def test_a_row_with_no_option_list_is_left_alone(self):
        # 222 electronics rows carry no lists, and every merchant's picker has to look exactly
        # the way it looks today until a lead publishes one.
        catalog('Ndoo', brand='Dawid')
        self.assertEqual(catalog_variant_clash('Ndoo 50L', 'Dawid'), '')

    def test_a_word_that_is_not_a_size_still_gets_its_own_row(self):
        catalog('Kadi', brand='Kadi', size_options=[{'value': '128GB', 'barcode': ''}])
        self.assertEqual(catalog_variant_clash('Kadi mtandao', 'Kadi'), '')

    def test_a_model_number_is_not_read_as_a_size(self):
        # "Tecno Spark 20" is another phone. A bare number carries no unit, so the guard has no
        # evidence it is a variant and says nothing.
        catalog('Spark', brand='Tecno', colour_options=[{'value': 'bluu', 'barcode': ''}])
        self.assertEqual(catalog_variant_clash('Spark 20', 'Tecno'), '')

    def test_a_colour_the_row_lists_is_a_variant_too(self):
        catalog('Ndege', brand='Dawid', colour_options=[{'value': 'nyekundu', 'barcode': ''}])
        self.assertIn('It comes in nyekundu', catalog_variant_clash('Ndege buluu', 'Dawid'))

    def test_the_editing_row_is_never_its_own_family(self):
        row = catalog('Ndoo', brand='Dawid', size_options=[{'value': '20L', 'barcode': ''}])
        self.assertEqual(catalog_variant_clash('Ndoo 50L', 'Dawid', exclude=row), '')


class CuratorDoorTests(TestCase):
    """The typing form, which is where most of the catalogue gets built."""

    def setUp(self):
        self.food = CatalogSection.objects.get(key='food')
        self.oil = CatalogCategory.objects.get(section=self.food, name='Cooking Oil')
        self.typist = curator('variant-typist', 'food')
        self.lead = curator('variant-lead', 'food', lead=True)
        self.client = APIClient()
        self.client.force_authenticate(self.lead)

    def payload(self, **extra):
        return {'name': 'Ndoo', 'brand': 'Dawid', 'category': str(self.oil.pk), **extra}

    def test_a_filed_row_keeps_the_sizes_it_offered(self):
        response = self.client.post('/api/v1/catalog/master-products/', self.payload(
            sizeOptions=['20L', '20 litres', '50L'],
            colourOptions=[{'value': 'nyekundu', 'barcode': '6181000000024'}],
        ), format='json')
        self.assertEqual(response.status_code, 201, response.data)
        row = MasterProduct.objects.get(pk=response.data['id'])
        self.assertEqual([option['value'] for option in row.size_options], ['20L', '50L'])
        self.assertEqual(row.colour_options[0]['barcode'], '6181000000024')
        self.assertEqual([option['value'] for option in response.data['sizeOptions']], ['20L', '50L'])

    def test_a_lead_can_add_a_size_to_a_row_without_filing_a_second_one(self):
        created = self.client.post('/api/v1/catalog/master-products/', self.payload(
            sizeOptions=['20L']), format='json')
        url = f"/api/v1/catalog/master-products/{created.data['id']}/"
        edited = self.client.patch(url, {'sizeOptions': ['20L', '50L']}, format='json')
        self.assertEqual(edited.status_code, 200, edited.data)
        row = MasterProduct.objects.get(pk=created.data['id'])
        self.assertEqual([option['value'] for option in row.size_options], ['20L', '50L'])
        # An attributed change, the way every other edit to a shared row is: the trail has to
        # show which sizes the row offered before the list moved.
        edit = row.edits.filter(action='edited').first()
        self.assertEqual([o['value'] for o in edit.before['size_options']], ['20L'])
        self.assertEqual([o['value'] for o in edit.after['size_options']], ['20L', '50L'])

    def test_clearing_the_list_goes_back_to_one_plain_row(self):
        created = self.client.post('/api/v1/catalog/master-products/', self.payload(
            sizeOptions=['20L']), format='json')
        url = f"/api/v1/catalog/master-products/{created.data['id']}/"
        self.client.patch(url, {'sizeOptions': None}, format='json')
        self.assertEqual(MasterProduct.objects.get(pk=created.data['id']).size_options, [])
        self.assertEqual(catalog_variant_clash('Ndoo 50L', 'Dawid'), '')

    def test_a_row_filed_before_variants_reads_as_having_no_options(self):
        # ``NULL`` is what the migration leaves on 10,879 old rows, and every reader has to
        # treat it the same as an empty list rather than crashing on a picker.
        row = catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil')
        MasterProduct.objects.filter(pk=row.pk).update(size_options=None, colour_options=None)
        row.refresh_from_db()
        self.assertIsNone(row.size_options)
        self.assertEqual(variant_lists(row), ([], []))
        self.assertEqual(catalog_variant_clash('Ndoo 50L', 'Dawid'), '')

    def test_the_snapshot_carries_the_lists_a_lead_can_undo_against(self):
        row = catalog('Ndoo', brand='Dawid', size_options=[{'value': '20L', 'barcode': ''}])
        self.assertEqual(catalog_snapshot(row)['size_options'], [{'value': '20L', 'barcode': ''}])
        self.assertIn('colour_options', catalog_snapshot(row))

    def probe(self, name, brand='Dawid'):
        return self.client.get('/api/v1/catalog/master-products/clash/',
                               {'name': name, 'brand': brand}).data['name']

    def test_the_clash_probe_answers_while_the_form_is_still_open(self):
        catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil',
                size_options=[{'value': '20L', 'barcode': ''}])
        clash = self.probe('Ndoo 50L')
        self.assertEqual(clash['stockedIn'], ['20L'])
        self.assertEqual(clash['offering'], ['50L'])
        self.assertIn('Saizi / Rangi', clash['message'])

    def test_a_size_filing_is_answered_with_sizes_not_the_row_whole(self):
        # The desk renders this list beside the words "it already comes in", so a colour in it
        # reads as a size the typist failed to file — and they add "nyekundu" to Saizi.
        catalog('Keti ya plastiki', brand='Dawid', niche='food', category='Cooking Oil',
                size_options=[{'value': '20L', 'barcode': ''}, {'value': '30L', 'barcode': ''}],
                colour_options=[{'value': 'nyekundu', 'barcode': ''},
                                {'value': 'bluu', 'barcode': ''}])
        self.assertEqual(self.probe('Keti ya plastiki 40L')['stockedIn'], ['20L', '30L'])
        self.assertEqual(self.probe('Keti ya plastiki kijani')['stockedIn'], ['nyekundu', 'bluu'])


class SpreadsheetDoorTests(TestCase):
    """The sheet a price list gets transcribed into, column for column."""

    def setUp(self):
        self.typist = curator('variant-sheet', 'food')
        # Both makers this class types are filed first: the sheet door refuses a brand nobody listed, and
        # this class is about the size columns rather than about that rule.
        filed_makers('Dawid', 'Sunco')
        self.tmp = TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def sheet(self, *lines):
        path = Path(self.tmp.name) / 'ndoo.csv'
        path.write_text('\r\n'.join([SHEET_HEADER, *lines]) + '\r\n', encoding='utf-8')
        return str(path)

    def run_command(self, path, **kwargs):
        out = StringIO()
        kwargs.setdefault('as_user', 'variant-sheet@example.com')
        call_command('import_catalog', path, stdout=out, **kwargs)
        return out.getvalue()

    def test_sizes_come_in_as_one_row_not_one_row_each(self):
        line = 'Ndoo,Dawid,Cooking Oil,food,,,,"","20L · 30L · 50L",'
        report = self.run_command(self.sheet(line), apply=True)
        self.assertIn('1 to file, 0 refused', report)
        row = MasterProduct.objects.get(name='Ndoo', brand='Dawid')
        self.assertEqual([option['value'] for option in row.size_options], ['20L', '30L', '50L'])

    def test_a_sheet_row_that_is_a_size_of_a_family_is_reported(self):
        catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil',
                size_options=[{'value': '20L', 'barcode': ''}])
        report = self.run_command(self.sheet('Ndoo 50L,Dawid,Cooking Oil,food,,,'))
        self.assertIn('0 to file, 1 refused', report)
        self.assertIn('It comes in 20L', report)
        self.assertIn('Saizi / Rangi', report)

    def test_a_sheet_that_carries_no_size_column_files_unchanged(self):
        # Old sheets keep working: the two columns are optional, and a row without them is the
        # plain row it always was.
        report = self.run_command(self.sheet('Sunco 5L,Sunco,Cooking Oil,food,,,'), apply=True)
        self.assertIn('1 to file, 0 refused', report)
        self.assertEqual(MasterProduct.objects.get(name='Sunco 5L').size_options, [])


class PhotoDoorTests(TestCase):
    """The model reading a carton cannot be trusted to know a product's sizes either."""

    def setUp(self):
        self.typist = curator('variant-photo', 'food')

    def test_a_draft_naming_a_second_size_arrives_with_the_row_it_belongs_to(self):
        catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil',
                size_options=[{'value': '20L', 'barcode': ''}, {'value': '30L', 'barcode': ''}])
        drafts = shape_drafts(
            [{'name': 'Ndoo 50L', 'brand': 'Dawid', 'category': 'Cooking Oil', 'attributes': {}}],
            offered_words(self.typist, 'food'), 'food')
        clash = drafts[0]['already']
        self.assertEqual(clash['reason'], 'name')
        self.assertEqual(clash['stockedIn'], ['20L', '30L'])
        self.assertIn('"50L"', clash['message'])

    def test_a_draft_of_an_ordinary_product_is_still_clean(self):
        drafts = shape_drafts(
            [{'name': 'Maji Safi', 'brand': 'Kilimanjaro', 'category': 'Cooking Oil',
              'attributes': {}}],
            offered_words(self.typist, 'food'), 'food')
        self.assertIsNone(drafts[0]['already'])


class MerchantSeesTheListsTests(TestCase):
    """The picker has to be able to show the sizes, or the rep cannot choose one."""

    def setUp(self):
        self.food = CatalogSection.objects.get(key='food')
        self.oil = CatalogCategory.objects.get(section=self.food, name='Cooking Oil')
        self.lead = curator('variant-lead-two', 'food', lead=True)
        self.client = APIClient()
        self.client.force_authenticate(self.lead)

    def test_the_picker_ships_the_lists_the_rep_will_tap(self):
        catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil', is_active=True,
                size_options=[{'value': '20L', 'barcode': ''}],
                colour_options=[{'value': 'Nyekundu', 'barcode': ''}])
        response = self.client.get('/api/v1/master-products/', {'q': 'Ndoo'})
        row = next(item for item in response.data['results'] if item['name'] == 'Ndoo')
        self.assertEqual([option['value'] for option in row['size_options']], ['20L'])
        self.assertEqual([option['value'] for option in row['colour_options']], ['Nyekundu'])

    def test_the_filing_desk_ships_the_same_lists_to_the_lead(self):
        catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil', is_active=True,
                size_options=[{'value': '20L', 'barcode': ''}])
        response = self.client.get('/api/v1/catalog/master-products/')
        row = next(item for item in response.data['results'] if item['name'] == 'Ndoo')
        self.assertEqual([option['value'] for option in row['sizeOptions']], ['20L'])

    def test_a_row_from_before_variants_reads_as_an_empty_list(self):
        row = catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil', is_active=True)
        MasterProduct.objects.filter(pk=row.pk).update(size_options=None, colour_options=None)
        response = self.client.get('/api/v1/master-products/', {'q': 'Ndoo'})
        item = next(i for i in response.data['results'] if i['name'] == 'Ndoo')
        self.assertEqual(item['size_options'], [])
        self.assertEqual(item['colour_options'], [])

    def test_an_edit_that_adds_sizes_is_attributed(self):
        row = catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil',
                      submitted_by=str(self.lead.pk))
        response = self.client.patch(f'/api/v1/catalog/master-products/{row.pk}/',
                                     {'sizeOptions': ['20L', '30L']}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        edit = CatalogEdit.objects.filter(master_product=row, action='edited').first()
        self.assertEqual(edit.editor_email, self.lead.email)
