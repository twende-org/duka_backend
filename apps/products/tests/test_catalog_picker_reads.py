"""Reading the desk's two vocabularies: which makers exist, and which things a product fits.

The tables came first (1A, 1B) and were nobody's door: a curator could file a maker in the Django
admin and a lead could build a tree, and the picker still asked for free text. These reads are what
turns that work into something a shop can use — a merchant filtering by "Hiace" is only possible once
an endpoint can list the Hiace rows, and a typist can only tap a filed Brand once one names them.

So every test here is about the answer a picker gets: the branch a fit sits on, the lane a tree
belongs to, a spelling the desk already filed, and the refusal that stops a typist inventing a fourth
one. Writes stay lead-only for the reason a shelf word does — whatever is filed here is what a
thousand shops will repeat to their customers.
"""
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from api.v1.serializers.products import MasterProductCuratorSerializer
from apps.products.models import (
    Brand, CatalogSection, FitmentTarget, MasterProduct, MasterProductCompatibility,
)
from apps.products.selectors import products_fitting
from apps.products.tests.helpers import catalog
from apps.products.tests.test_catalog_curation_api import curator, person

BRANDS = '/api/v1/catalog/brands/'
TARGETS = '/api/v1/catalog/fitment-targets/'
PICKER = '/api/v1/master-products/'


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


class MakerReadTests(TestCase):
    """``GET /api/v1/catalog/brands/`` — the list a brand picker taps from."""

    def setUp(self):
        self.typist = curator('brand-typist', 'vehicles')
        self.merchant = person('brand-shop-owner')
        self.bosch = Brand.objects.create(name='Bosch', brand_type='genuine')
        self.tecno = Brand.objects.create(name='Tecno', brand_type='genuine')
        self.retired = Brand.objects.create(name='Nokia', brand_type='copy', is_active=False)

    def names(self, **params):
        return [row['name'] for row in client_for(self.typist).get(BRANDS, params).data['results']]

    def test_a_retired_maker_is_not_offered(self):
        """A spelling a lead decided against must not come back through a dropdown."""
        self.assertIn('Bosch', self.names())
        self.assertNotIn('Nokia', self.names())

    def test_a_search_finds_a_maker_whatever_case_it_was_filed_in(self):
        """Typing "bosch" must answer a desk that filed "Bosch": a miss reads as a maker to create."""
        self.assertEqual(self.names(q='bosch'), ['Bosch'])

    def test_a_maker_carries_the_number_of_rows_standing_on_it(self):
        """The count decides a merge: the spelling the book leans on is the one a lead keeps."""
        catalog('Spark Plug', brand='Bosch', niche='vehicles', brand_ref=self.bosch)
        catalog('Brake Pad', brand='BOSCH', niche='vehicles', brand_ref=self.bosch)
        catalog('Handset', brand='Tecno', niche='vehicles', brand_ref=self.tecno)
        rows = {row['name']: row for row in client_for(self.typist).get(BRANDS).data['results']}
        self.assertEqual(rows['Bosch']['rows'], 2)
        self.assertEqual(rows['Tecno']['rows'], 1)

    def test_the_list_is_paged_the_way_the_other_catalogue_reads_are(self):
        """``count``/``results`` and a bounded page, so a growing table never arrives all at once."""
        for index in range(30):
            Brand.objects.create(name=f'Maker {index:02d}')
        first = client_for(self.typist).get(BRANDS)
        self.assertEqual(first.data['count'], 32)  # 30 filed here, two live ones from setUp
        self.assertEqual(len(first.data['results']), 24)
        self.assertTrue(first.data['next'])
        second = client_for(self.typist).get(BRANDS, {'page': 2})
        self.assertEqual(len(second.data['results']), 8)
        page_two = {row['name'] for row in second.data['results']}
        self.assertFalse(set(self.names()) & page_two, 'page two repeats page one')
        self.assertEqual(self.names(q='Maker 2'),
                         [f'Maker {n:02d}' for n in range(20, 30)])

    def test_a_merchant_reaches_no_maker_list(self):
        """Platform vocabulary is staff data: this is the ``catalog/`` door, not a shop's own."""
        self.assertEqual(client_for(self.merchant).get(BRANDS).status_code, 403)


class MakerWriteTests(TestCase):
    """``POST /api/v1/catalog/brands/`` — filing is a lead's call, never a free-text shortcut."""

    def setUp(self):
        self.typist = curator('maker-file-typist', 'vehicles')
        self.lead = curator('maker-file-lead', 'vehicles', lead=True)
        Brand.objects.create(name='Bosch')

    def post(self, user, **body):
        return client_for(user).post(BRANDS, body, format='json')

    def test_a_typist_cannot_file_a_maker(self):
        """Their box stays typable; a maker is decided by the person who answers for it."""
        self.assertEqual(
            self.post(self.typist, name='Sundown', brand_type='aftermarket').status_code, 403)
        self.assertFalse(Brand.objects.filter(name='Sundown').exists())

    def test_a_lead_files_a_maker_and_says_what_kind_it_is(self):
        response = self.post(self.lead, name='Sundown', brand_type='aftermarket')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['name'], 'Sundown')
        self.assertEqual(response.data['rows'], 0)
        self.assertEqual(Brand.objects.get(name='Sundown').brand_type, 'aftermarket')

    def test_nothing_is_filed_when_the_kind_is_left_out(self):
        """Whether a box is genuine is a claim about a customer's warranty, not a default."""
        response = self.post(self.lead, name='Sundown')
        self.assertEqual(response.status_code, 400)
        self.assertIn('brand_type', response.data)
        self.assertFalse(Brand.objects.filter(name='Sundown').exists())

    def test_a_second_spelling_of_one_maker_is_refused(self):
        """The fold that merges "BOSCH" with "Bosch" has to answer at the door, not in the index."""
        response = self.post(self.lead, name='  BOSCH ', brand_type='genuine')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Bosch', str(response.data['name']))
        self.assertEqual(Brand.objects.count(), 1)

    def test_a_retired_maker_is_named_as_one_that_can_be_reopened(self):
        """Otherwise the desk is told "already filed" and goes off to invent a third spelling."""
        Brand.objects.create(name='Nokia', is_active=False)
        response = self.post(self.lead, name='Nokia ', brand_type='copy')
        self.assertEqual(response.status_code, 400)
        self.assertIn('retired', str(response.data['name']))


class MakerKindTests(TestCase):
    """``PATCH /api/v1/catalog/brands/<id>/`` — a lead settles what kind of maker a spelling is.

    A backfilled row inherits ``genuine``, which is a promise about a warranty the till has no way to
    check, so the correction has to be a decision that says who made it. These tests pin the three ways
    a door like this goes wrong: a typist reaching it, a kind outside the model's own list saving as a
    sixth nobody can filter for, and the name riding along with a tap on a dropdown.
    """

    def setUp(self):
        self.typist = curator('maker-kind-typist', 'vehicles')
        self.lead = curator('maker-kind-lead', 'vehicles', lead=True)
        self.bosch = Brand.objects.create(name='Bosch')

    def patch(self, user, brand=None, **body):
        row = brand or self.bosch
        return client_for(user).patch(f'{BRANDS}{row.pk}/', body, format='json')

    def test_the_list_says_what_kind_a_maker_is_and_who_said_so(self):
        """``brand_type`` is the answer a picker shows; an undecided one has to look undecided."""
        row = next(r for r in client_for(self.typist).get(BRANDS).data['results']
                   if r['name'] == 'Bosch')
        self.assertEqual(row['brand_type'], 'genuine')
        self.assertEqual(row['typeSetBy'], '')
        self.assertIsNone(row['typeSetAt'])

    def test_a_lead_settles_the_kind_and_the_answer_travels_back(self):
        response = self.patch(self.lead, brand_type='aftermarket')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['brand_type'], 'aftermarket')
        self.assertEqual(Brand.objects.get(name='Bosch').brand_type, 'aftermarket')

    def test_the_desk_camel_case_spelling_arrives_at_the_same_column(self):
        """The write helpers send camelCase bodies everywhere else on this surface."""
        self.assertEqual(self.patch(self.lead, brandType='copy').data['brand_type'], 'copy')

    def test_a_typist_cannot_settle_the_kind(self):
        """Reading the list is typing work; saying a box is the maker's own is a lead's claim."""
        self.assertEqual(self.patch(self.typist, brand_type='aftermarket').status_code, 403)
        self.assertEqual(Brand.objects.get(name='Bosch').brand_type, 'genuine')

    def test_a_kind_the_table_has_no_name_for_is_refused(self):
        """Not a sixth value stored quietly: a type no filter can name is a branch nobody opens."""
        response = self.patch(self.lead, brand_type='oem')
        self.assertEqual(response.status_code, 400)
        self.assertIn('brand_type', response.data)
        self.assertIn('unbranded', str(response.data['brand_type']))
        self.assertEqual(Brand.objects.get(name='Bosch').brand_type, 'genuine')

    def test_the_door_will_not_rename_a_maker(self):
        """A name is the spelling every row still carries, so renaming is a merge with its own rules."""
        response = self.patch(self.lead, brand_type='copy', name='Bosch GmbH')
        self.assertEqual(response.status_code, 400)
        self.assertIn('name', str(response.data['brand_type']))
        self.assertEqual(Brand.objects.get(name='Bosch').name, 'Bosch')

    def test_the_decision_is_stamped_with_who_gave_it(self):
        """The audit table links every entry to a product row, so a vocabulary decision lives here."""
        self.patch(self.lead, brand_type='aftermarket')
        self.bosch.refresh_from_db()
        self.assertEqual(self.bosch.type_set_by_email, self.lead.email)
        self.assertIsNotNone(self.bosch.type_set_at)

    def test_saying_the_same_kind_twice_is_not_a_second_decision(self):
        """Otherwise re-tapping an option pushes yesterday's answer down the "who decided lately" list."""
        self.patch(self.lead, brand_type='copy')
        self.bosch.refresh_from_db()
        settled = self.bosch.type_set_at
        self.patch(self.lead, brand_type='copy')
        self.bosch.refresh_from_db()
        self.assertEqual(self.bosch.type_set_at, settled)

    def test_a_maker_that_is_not_there_is_refused_rather_than_saved(self):
        response = client_for(self.lead).patch(
            f'{BRANDS}11111111-1111-1111-1111-111111111111/', {'brand_type': 'copy'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('id', response.data)


class FitmentReadTests(TestCase):
    """``GET /api/v1/catalog/fitment-targets/`` — the tree a "what fits X" picker walks."""

    def setUp(self):
        self.vehicles = CatalogSection.objects.get(key='vehicles')
        self.electronics = CatalogSection.objects.get(key='electronics')

        self.lead = curator('fit-read-lead', 'vehicles', lead=True)
        self.typist = curator('fit-read-typist', 'vehicles')
        self.phone_typist = curator('fit-read-phone', 'electronics')

        self.bajaj = FitmentTarget.objects.create(
            section=self.vehicles, target_type='make', name='Bajaj')
        self.boxer = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.bajaj, target_type='model', name='Boxer')
        self.boxer_bm150 = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.boxer, target_type='model', name='Boxer BM150')
        self.toyota = FitmentTarget.objects.create(
            section=self.vehicles, target_type='make', name='Toyota')
        self.hiace = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.toyota, target_type='model', name='Hiace')
        self.corona = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.toyota, target_type='model',
            name='Corona', is_active=False)
        self.samsung = FitmentTarget.objects.create(
            section=self.electronics, target_type='make', name='Samsung')
        self.galaxy = FitmentTarget.objects.create(
            section=self.electronics, parent=self.samsung, target_type='device', name='Galaxy A15')
        self.universal = FitmentTarget.objects.create(target_type='make', name='Universal')

    def rows(self, client, **params):
        return client.get(TARGETS, params).data['results']

    def test_a_target_arrives_with_the_branch_it_sits_on(self):
        """A bare "Boxer BM150" is not an answer: the branch is what the tree exists to state."""
        by_id = {row['id']: row for row in self.rows(client_for(self.typist))}
        leaf = by_id[str(self.boxer_bm150.pk)]
        self.assertEqual(leaf['name'], 'Boxer BM150')
        self.assertEqual(leaf['target_type'], 'model')
        self.assertEqual(leaf['parent_id'], str(self.boxer.pk))
        self.assertEqual(leaf['full_path'], 'Bajaj > Boxer > Boxer BM150')

    def test_a_root_names_no_parent_and_reads_as_its_own_path(self):
        by_id = {row['id']: row for row in self.rows(client_for(self.typist))}
        self.assertIsNone(by_id[str(self.bajaj.pk)]['parent_id'])
        self.assertEqual(by_id[str(self.bajaj.pk)]['full_path'], 'Bajaj')

    def test_parent_lists_the_branch_directly_under_it(self):
        """One tap walks one level, so the desk never fetches the country's tree to draw a row."""
        self.assertEqual({row['name'] for row in self.rows(client_for(self.typist),
                                                            parent=str(self.toyota.pk))},
                         {'Hiace'})

    def test_target_type_narrows_to_one_kind_of_row(self):
        self.assertEqual({row['name']: row['target_type']
                          for row in self.rows(client_for(self.lead), target_type='device')},
                         {'Galaxy A15': 'device'})

    def test_section_names_one_lane_s_own_branches(self):
        """``?section=`` asks for that lane's tree, and the lane-less rows answer the unfiltered read.

        Hanging "Universal" under every lane the desk opens is a shape no picker can draw — it would
        sit beneath each make as a sibling that belongs to none of them. A desk building its top level
        asks without a section and gets the shared rows with it, which is where a universal fit
        belongs.
        """
        self.assertEqual({row['name'] for row in
                          self.rows(client_for(self.lead), section='electronics')},
                         {'Samsung', 'Galaxy A15'})

    def test_a_curator_never_reads_another_lane_s_tree(self):
        """A phones curator is not handed the vehicle parts work list they were not hired for."""
        names = {row['name'] for row in self.rows(client_for(self.phone_typist))}
        self.assertNotIn('Hiace', names)
        self.assertIn('Galaxy A15', names)

    def test_a_target_with_no_lane_belongs_to_every_picker(self):
        """A lane-less "Universal" is the whole point of the nullable section: every picker, no owner."""
        for client in (client_for(self.typist), client_for(self.phone_typist)):
            self.assertIn('Universal', {row['name'] for row in self.rows(client)})

    def test_a_search_matches_a_name_whatever_way_it_was_typed(self):
        self.assertEqual({row['name'] for row in self.rows(client_for(self.lead), q='hia')},
                         {'Hiace'})
        self.assertEqual({row['name'] for row in self.rows(client_for(self.lead), q='BOXER')},
                         {'Boxer', 'Boxer BM150'})

    def test_a_retired_branch_is_not_offered(self):
        self.assertNotIn('Corona', {row['name'] for row in self.rows(client_for(self.lead))})

    def test_a_lane_this_curator_cannot_read_is_refused_not_answered_as_empty(self):
        """An empty list would read as "nobody has filed fits there", which is a different claim."""
        self.assertEqual(
            client_for(self.typist).get(TARGETS, {'section': 'fashion'}).status_code, 403)

    def test_an_unknown_kind_is_refused_rather_than_returning_nothing(self):
        response = client_for(self.typist).get(TARGETS, {'target_type': 'wheel'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('target_type', response.data)

    def test_a_parent_that_is_not_a_target_is_an_error(self):
        """A typo'd branch id must not arrive as the whole tree, nor as an empty one."""
        response = client_for(self.typist).get(TARGETS, {'parent': 'not-an-id'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('parent', response.data)

    def test_a_merchant_reaches_no_fitment_tree(self):
        self.assertEqual(client_for(person('fit-shop-owner')).get(TARGETS).status_code, 403)


class FitmentWriteTests(TestCase):
    """``POST /api/v1/catalog/fitment-targets/`` — a fit is a promise, so a lead makes it."""

    def setUp(self):
        self.vehicles = CatalogSection.objects.get(key='vehicles')
        self.typist = curator('fit-file-typist', 'vehicles')
        self.lead = curator('fit-file-lead', 'vehicles', lead=True)
        self.bajaj = FitmentTarget.objects.create(
            section=self.vehicles, target_type='make', name='Bajaj')

    def post(self, user, **body):
        return client_for(user).post(TARGETS, body, format='json')

    def test_a_typist_cannot_file_a_fit(self):
        self.assertEqual(self.post(
            self.typist, name='Boxer', target_type='model',
            parent=str(self.bajaj.pk)).status_code, 403)
        self.assertFalse(FitmentTarget.objects.filter(name='Boxer').exists())

    def test_a_lead_files_a_branch_and_it_hangs_where_they_said(self):
        response = self.post(self.lead, name='Boxer', target_type='model', parent=str(self.bajaj.pk))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['full_path'], 'Bajaj > Boxer')
        filed = FitmentTarget.objects.get(name='Boxer')
        self.assertEqual(filed.parent, self.bajaj)
        # The lane comes from the branch, not from a second box a lead has to remember to fill.
        self.assertEqual(filed.section, self.vehicles)

    def test_one_branch_under_another_spelling_is_refused(self):
        FitmentTarget.objects.create(section=self.vehicles, parent=self.bajaj,
                                     target_type='model', name='Boxer')
        response = self.post(self.lead, name=' boxer ', target_type='model',
                             parent=str(self.bajaj.pk))
        self.assertEqual(response.status_code, 400)
        self.assertIn('already filed', str(response.data['name']))
        self.assertEqual(FitmentTarget.objects.filter(name__iexact='boxer').count(), 1)

    def test_the_same_name_is_fine_under_a_different_make(self):
        """Uniqueness is per parent on purpose: "GL" is Toyota's and Mercedes', and both are real."""
        toyota = FitmentTarget.objects.create(
            section=self.vehicles, target_type='make', name='Toyota')
        self.assertEqual(self.post(
            self.lead, name='GL', target_type='model', parent=str(toyota.pk)).status_code, 201)
        self.assertEqual(self.post(
            self.lead, name='GL', target_type='model',
            parent=str(self.bajaj.pk)).status_code, 201)

    def test_a_fit_needs_a_lane_of_its_own_or_a_branch_to_inherit_one(self):
        """A lane-less row is listed by no lane's picker, so filing one by accident makes it dead."""
        response = self.post(self.lead, name='Boxer', target_type='model')
        self.assertEqual(response.status_code, 400)
        self.assertIn('section', response.data)
        self.assertFalse(FitmentTarget.objects.filter(name='Boxer').exists())

    def test_a_child_cannot_be_moved_into_another_lane_than_its_branch(self):
        """A vehicle make with an electronics child splits the tree and disappears from both.

        Asked of a lead who holds both lanes, so the answer here is the branch disagreeing with the
        lane — a lead holding one of them is refused at the door before the tree is even considered.
        """
        both = curator('two-lane-fit-lead', 'vehicles', 'electronics', lead=True)
        response = self.post(both, name='Boxer', target_type='model',
                             parent=str(self.bajaj.pk), section='electronics')
        self.assertEqual(response.status_code, 400)
        self.assertIn('parent', response.data)
        self.assertFalse(FitmentTarget.objects.filter(name='Boxer').exists())

    def test_a_tree_deeper_than_the_search_walks_is_refused(self):
        """A fifth level answers nothing: the fitment read walks four, so the row would be invisible."""
        model = FitmentTarget.objects.create(section=self.vehicles, parent=self.bajaj,
                                             target_type='model', name='Pulsar')
        engine = FitmentTarget.objects.create(section=self.vehicles, parent=model,
                                              target_type='engine', name='Pulsar 135LS')
        deep = FitmentTarget.objects.create(section=self.vehicles, parent=engine,
                                            target_type='engine', name='BS3123')
        response = self.post(self.lead, name='2019', target_type='engine', parent=str(deep.pk))
        self.assertEqual(response.status_code, 400)
        self.assertIn('deep', str(response.data['parent']))
        self.assertFalse(FitmentTarget.objects.filter(name='2019').exists())

    def test_a_lead_outside_the_lane_cannot_write_into_it(self):
        grocery = curator('grocery-fit-lead', 'food', lead=True)
        self.assertEqual(self.post(
            grocery, name='Boxer', target_type='model',
            parent=str(self.bajaj.pk)).status_code, 403)
        self.assertFalse(FitmentTarget.objects.filter(name='Boxer').exists())


class RowPayloadTests(TestCase):
    """``brandRef`` and ``fitments`` on a catalogue row, beside every key the picker already read.

    The additions are additions. ``PICKER_KEYS`` is the merchant picker's contract as it stood before
    these two columns existed, pinned because the tap-to-add client reads those keys by name: an
    addition is safe, a disappearance breaks a picker in every shop at once.
    """

    PICKER_KEYS = frozenset({
        'id', 'name', 'brand', 'brand_ref', 'category', 'category_name', 'categoryName', 'niche',
        'section', 'barcode', 'image_url', 'imageUrl', 'default_warranty', 'defaultWarranty',
        'requires_imei', 'requiresImei', 'attributes', 'size_options', 'sizeOptions',
        'colour_options', 'colourOptions', 'is_verified', 'isVerified', 'is_active', 'isActive',
        'created_at', 'createdAt', 'updated_at', 'updatedAt', 'alreadyAdded', 'addedSizes',
        'addedColours', 'identity_key', 'credit_eligible', 'filed_via_ai', 'review_status',
        'submitted_by', 'submitted_by_email', 'submitted_at', 'published_by',
        'published_by_email', 'published_at',
    })
    CURATOR_KEYS = frozenset({
        'id', 'name', 'brand', 'category', 'categoryId', 'categoryName', 'categorySw', 'section',
        'sectionKey', 'niche', 'barcode', 'imageUrl', 'defaultWarranty', 'requiresImei',
        'attributes', 'sizeOptions', 'colourOptions', 'isVerified', 'isActive', 'reviewStatus',
        'submittedByEmail', 'submittedBy', 'submittedAt', 'publishedByEmail', 'publishedAt',
        'createdAt', 'updatedAt',
    })

    def setUp(self):
        self.vehicles = CatalogSection.objects.get(key='vehicles')
        self.owner = person('fit-payload-owner')
        self.toyota = FitmentTarget.objects.create(
            section=self.vehicles, target_type='make', name='Toyota')
        self.hiace = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.toyota, target_type='model', name='Hiace')
        self.engine = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.hiace, target_type='engine', name='2L')
        self.bosch = Brand.objects.create(name='Bosch')

        self.linked = catalog('Brake Shoe Front', brand='Bosch', niche='vehicles',
                              size_options=[{'value': 'L'}], brand_ref=self.bosch)
        MasterProductCompatibility.objects.create(
            master_product=self.linked, fitment_target=self.hiace, fit_note='2005+',
            is_verified=True)
        MasterProductCompatibility.objects.create(
            master_product=self.linked, fitment_target=self.engine, is_verified=False)
        self.plain = catalog('Oil Filter', brand='Fram', niche='vehicles')
        for index in range(6):
            row = catalog(f'Disk Pad {index}', brand='Bosch', niche='vehicles', brand_ref=self.bosch)
            MasterProductCompatibility.objects.create(
                master_product=row, fitment_target=self.hiace)

    def results(self, **params):
        return client_for(self.owner).get(PICKER, params).data['results']

    def row_named(self, name, **params):
        return next(row for row in self.results(**params) if row['name'] == name)

    def test_every_key_the_picker_already_read_is_still_there(self):
        rows = self.results(niche='vehicles')
        self.assertEqual(len(rows), 8)
        for row in rows:
            missing = self.PICKER_KEYS - set(row)
            self.assertFalse(missing, sorted(missing))
        linked = self.row_named('Brake Shoe Front', niche='vehicles')
        self.assertEqual(linked['brand'], 'Bosch')
        self.assertEqual(linked['sizeOptions'][0]['value'], 'L')

    def test_a_row_names_the_maker_its_text_folds_onto(self):
        linked = self.row_named('Brake Shoe Front', niche='vehicles')
        self.assertEqual(linked['brandRef'], {
            'id': str(self.bosch.pk), 'name': 'Bosch', 'brand_type': 'genuine'})
        # The raw link stays too: an edit dialog preselects the maker by id, not by label.
        self.assertEqual(linked['brand_ref'], self.bosch.pk)

    def test_a_row_whose_maker_nobody_has_filed_reads_as_null(self):
        """Common, and not a failure: ``brand`` remains the text the row was typed with."""
        plain = self.row_named('Oil Filter', niche='vehicles')
        self.assertIsNone(plain['brandRef'])
        self.assertEqual(plain['brand'], 'Fram')
        self.assertEqual(plain['fitments'], [])

    def test_a_row_lists_what_it_fits_with_the_branch_each_fit_sits_on(self):
        by_path = {fit['full_path']: fit
                   for fit in self.row_named('Brake Shoe Front', niche='vehicles')['fitments']}
        self.assertEqual(set(by_path), {'Toyota > Hiace', 'Toyota > Hiace > 2L'})
        self.assertEqual(by_path['Toyota > Hiace']['fit_note'], '2005+')
        self.assertTrue(by_path['Toyota > Hiace']['is_verified'])
        self.assertEqual(by_path['Toyota > Hiace']['id'], str(self.hiace.pk))
        self.assertEqual(by_path['Toyota > Hiace']['target_type'], 'model')
        # An unconfirmed fit is shown rather than hidden: the merchant is being given the answer
        # either way, and a row that dropped it would read as "nothing fits that engine".
        self.assertFalse(by_path['Toyota > Hiace > 2L']['is_verified'])
        self.assertEqual(by_path['Toyota > Hiace > 2L']['fit_note'], '')

    def test_the_curation_row_answers_the_same_two_questions(self):
        """One shape for both surfaces, so a fit a lead confirms moves the merchant's picker."""
        data = MasterProductCuratorSerializer(MasterProduct.objects.get(pk=self.linked.pk)).data
        self.assertFalse(self.CURATOR_KEYS - set(data), sorted(self.CURATOR_KEYS - set(data)))
        self.assertEqual(data['brandRef']['name'], 'Bosch')
        self.assertEqual({fit['full_path'] for fit in data['fitments']},
                         {'Toyota > Hiace', 'Toyota > Hiace > 2L'})

    def test_the_desk_row_and_the_picker_row_agree_on_what_a_row_fits(self):
        """Both serializers read the same payload builders, so they cannot drift on the label."""
        picker = self.row_named('Disk Pad 3', niche='vehicles')['fitments']
        desk = MasterProductCuratorSerializer(self.linked).data['fitments']
        self.assertEqual({fit['full_path'] for fit in picker}, {'Toyota > Hiace'})
        self.assertEqual(set(desk[0]), set(picker[0]))

    def test_a_page_costs_the_same_whatever_it_holds(self):
        """Makers and fits travel with the rows, so a longer page must not mean more round trips.

        Checked on the ranked path as well as the browse: once a query carries signal the selector
        hands back a plain list of instances, which is the case a queryset-level ``select_related``
        would have quietly missed.
        """
        browse_small = self.query_count(niche='vehicles', page_size=1)
        browse_page = self.query_count(niche='vehicles', page_size=8)
        self.assertEqual(len(self.results(niche='vehicles', page_size=8)), 8)
        self.assertEqual(browse_small, browse_page, 'a page pays per row for its links')

        ranked_small = self.query_count(niche='vehicles', q='Pad', page_size=1)
        ranked_page = self.query_count(niche='vehicles', q='Pad', page_size=8)
        self.assertGreater(len(self.results(niche='vehicles', q='Pad', page_size=8)), 1)
        self.assertEqual(ranked_small, ranked_page, 'a ranked page pays per row for its links')

    def query_count(self, **params):
        with CaptureQueriesContext(connection) as ctx:
            self.results(**params)
        return len(ctx.captured_queries)


class FittingProductsReadTests(TestCase):
    """The question the tables were built for, and the label that answers it back."""

    def setUp(self):
        self.vehicles = CatalogSection.objects.get(key='vehicles')
        self.owner = person('fitting-owner')
        self.toyota = FitmentTarget.objects.create(
            section=self.vehicles, target_type='make', name='Toyota')
        self.hiace = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.toyota, target_type='model', name='Hiace')
        self.shoe = catalog('Brake Shoe Front', brand='Bosch', niche='vehicles')
        catalog('Brake Shoe Rear', brand='Bosch', niche='vehicles')
        MasterProductCompatibility.objects.create(
            master_product=self.shoe, fitment_target=self.hiace)

    def test_a_fit_filed_at_a_leaf_still_answers_its_make(self):
        """A shop searches the vehicle on its gate, so a shoe filed against an engine answers "Toyota"."""
        self.assertEqual(list(products_fitting(self.toyota)), [self.shoe])
        self.assertEqual(list(products_fitting(self.hiace)), [self.shoe])

    def test_the_path_a_row_reports_is_the_branch_that_answered_the_search(self):
        """The read and the label agree, or a picker would show a fit its own search cannot find."""
        rows = client_for(self.owner).get(PICKER, {'niche': 'vehicles'}).data['results']
        row = next(item for item in rows if item['name'] == 'Brake Shoe Front')
        self.assertEqual([fit['full_path'] for fit in row['fitments']], ['Toyota > Hiace'])
