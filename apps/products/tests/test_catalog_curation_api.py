"""The curation API's refusals — the reason the surface can be opened to a typing team.

Every test here is a way somebody could get a wrong product in front of merchants,
in their own shop's shelf, or into a vertical they were not hired for. Written
behaviour is tested in one place (``POST`` a row) and refused behaviour in fifteen,
because a permission that only fails in production is the expensive kind.

The throttle cache is cleared per test: 40 writes a minute is a real limit, and a
suite that fires twenty requests in a second would otherwise spend it.
"""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from api.v1.serializers.products import MAX_ATTR_KEYS
from api.v1.views.products import MAX_DRAFT_IMAGE_CHARS
from apps.core.assistant import AssistantError
from apps.core.catalog_policy import writes_left_today
from apps.products.catalog_ai import offered_words, prompt_words
from apps.products.catalog_fields import (
    FIELD_TYPES, HINT_MAX, MAX_FIELDS_PER_WORD, OPTION_MAX, UNIT_CHOICES, catalog_brand_key,
    defaults_for,
)
from apps.products.models import (
    Brand, CatalogAiDraft, CatalogCategory, CatalogCredit, CatalogEdit, CatalogSection,
    FitmentTarget, MasterProduct, Product,
)
from apps.products.selectors import catalog_coverage, search_master_products
from apps.products.services import bulk_tap_to_add_products
from apps.products.tests.helpers import (
    asked, catalog, filed_fits, filed_makers, make_shop, shop_with_branch,
)
from apps.users.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext


def person(username, **flags):
    return User.objects.create_user(username=username, email=f'{username}@example.com', **flags)


def curator(username, *sections, lead=False):
    user = person(username, is_catalog_curator=True, is_catalog_lead=lead)
    user.catalog_sections.set(CatalogSection.objects.filter(key__in=list(sections)))
    return user


class CurationApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.food = CatalogSection.objects.get(key='food')
        self.electronics = CatalogSection.objects.get(key='electronics')
        self.oil = CatalogCategory.objects.get(section=self.food, name='Cooking Oil')
        self.phone_word = CatalogCategory.objects.get(section=self.electronics, name='Smartphones')

        self.typist = curator('typist', 'food')
        self.typist2 = curator('typist-two', 'food')
        self.gadget_typist = curator('gadget-typist', 'electronics')
        self.lead = curator('grocery-lead', 'food', 'electronics', lead=True)
        self.merchant = person('shop-owner')
        self.shop, self.branch = shop_with_branch('Mama Ntilie')
        self.shop.productCategories = ['beverages', 'snacks']
        self.shop.save(update_fields=['productCategories'])
        self.admin = person('platform-admin', is_staff=True)

        self.as_typist = self.client_for(self.typist)
        self.as_lead = self.client_for(self.lead)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def payload(self, name='Sunco 5L', **extra):
        return {
            'name': name, 'brand': 'Sunco', 'category': str(self.oil.pk),
            'barcode': '', 'imageUrl': '', 'defaultWarranty': '', 'requiresImei': False,
            **extra,
        }

    def create(self, client, **kwargs):
        return client.post('/api/v1/catalog/master-products/', self.payload(**kwargs), format='json')


class WhoMayReachItTests(CurationApiTests):
    def test_a_merchant_reaches_nothing_here(self):
        response = self.client_for(self.merchant).get('/api/v1/catalog/master-products/')
        self.assertEqual(response.status_code, 403)

    def test_a_platform_admin_without_curation_reaches_nothing_here(self):
        # The inverse matters too: curation is not a side effect of admin, so an
        # admin login cannot file rows until it is also named a curator.
        response = self.client_for(self.admin).get('/api/v1/catalog/master-products/')
        self.assertEqual(response.status_code, 403)

    def test_a_curator_lists_only_their_own_vertical(self):
        catalog('Cooking oil 5l', brand='Sunco', niche='food', category='Cooking Oil',
                section=self.food)
        catalog('Tecno Spark 20', brand='Tecno', niche='electronics', category='Smartphones',
                section=self.electronics)
        names = {row['name'] for row in self.as_typist.get(
            '/api/v1/catalog/master-products/').data['results']}
        self.assertEqual(names, {'Cooking oil 5l'})

    def test_a_lead_lists_every_vertical(self):
        catalog('Cooking oil 5l', brand='Sunco', niche='food', category='Cooking Oil',
                section=self.food)
        catalog('Tecno Spark 20', brand='Tecno', niche='electronics', category='Smartphones',
                section=self.electronics)
        names = {row['name'] for row in self.as_lead.get(
            '/api/v1/catalog/master-products/').data['results']}
        self.assertEqual(names, {'Cooking oil 5l', 'Tecno Spark 20'})


class FilingRowsTests(CurationApiTests):
    def test_a_filed_row_is_pending_and_invisible_to_merchants(self):
        response = self.create(self.as_typist)
        self.assertEqual(response.status_code, 201, response.data)
        row = MasterProduct.objects.get(pk=response.data['id'])
        self.assertEqual(row.review_status, 'pending')
        self.assertFalse(row.is_active)
        self.assertEqual(row.submitted_by, str(self.typist.pk))
        self.assertEqual(row.submitted_by_email, 'typist@example.com')
        # The panel disables "make live" from this value, so it must be in the body.
        self.assertEqual(response.data['submittedBy'], str(self.typist.pk))
        self.assertEqual(row.category_name, 'Cooking Oil')
        self.assertEqual(row.niche, 'food')

        shop, _ = shop_with_branch('Other Grocer')
        self.assertNotIn(row.name, [r.name for r in search_master_products(shop=shop)])

    def test_filing_writes_one_attributed_edit(self):
        response = self.create(self.as_typist)
        edits = CatalogEdit.objects.filter(master_product_id=response.data['id'])
        self.assertEqual([(e.action, e.editor_email) for e in edits],
                         [('created', 'typist@example.com')])

    def test_a_row_cannot_be_saved_without_a_category_pick(self):
        data = self.payload()
        del data['category']
        response = self.as_typist.post('/api/v1/catalog/master-products/', data, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('category', response.data)

    def test_a_word_from_another_vertical_is_refused(self):
        # The tab never shows this pill; a hand-made POST must not accept it either.
        response = self.create(self.as_typist, category=str(self.phone_word.pk))
        self.assertEqual(response.status_code, 400)
        self.assertIn('category', response.data)
        self.assertEqual(MasterProduct.objects.filter(name='Sunco 5L').count(), 0)

    def test_the_publish_fields_are_not_writable(self):
        # Otherwise "pending until a lead reviews it" is a suggestion.
        data = self.payload(reviewStatus='approved', isVerified=False)
        data['isActive'] = True
        response = self.as_typist.post('/api/v1/catalog/master-products/', data, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        row = MasterProduct.objects.get(pk=response.data['id'])
        self.assertEqual(row.review_status, 'pending')
        self.assertFalse(row.is_active)
        # The row keeps the column default instead of the client's ``False``: a
        # curator's payload cannot restate the trust a lead grants on publish.
        self.assertTrue(row.is_verified)

    def test_the_same_product_under_another_spelling_is_refused(self):
        self.create(self.as_typist, name='Sunco Cooking Oil 5L')
        # Filed into a different vertical on purpose: one product is one row no
        # matter which typist reaches it first, or the picker shows it twice.
        response = self.create(self.as_lead, name='sunco   cooking  oil 5l',
                               category=str(self.phone_word.pk))
        self.assertEqual(response.status_code, 400)
        self.assertIn('name', response.data)
        self.assertEqual(MasterProduct.objects.filter(review_status='pending').count(), 1)

    def test_a_second_size_is_sent_to_the_row_that_lists_its_sizes(self):
        # The rule this replaces told typists to put the size into the name, which let one
        # person's typing create a shelf: "Ndoo 20L" and "Ndoo 30L" are two master rows, every
        # merchant sees one bucket split down the picker, and a lead approving one size
        # approves a product the shop does not sell.
        catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil',
                size_options=[{'value': '20L', 'barcode': ''}, {'value': '30L', 'barcode': ''}])
        response = self.create(self.as_typist, name='Ndoo 50L', brand='Dawid')
        self.assertEqual(response.status_code, 400, response.data)
        message = str(response.data['name'])
        self.assertIn('It comes in 20L, 30L', message)
        self.assertIn('"50L"', message)
        self.assertIn('Saizi / Rangi', message)
        self.assertFalse(MasterProduct.objects.filter(name='Ndoo 50L').exists())

    def test_a_size_the_row_already_offers_is_the_same_product_twice(self):
        catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil',
                size_options=[{'value': '20 litres', 'barcode': ''}])
        response = self.create(self.as_typist, name='Ndoo 20L', brand='Dawid')
        self.assertEqual(response.status_code, 400, response.data)
        # "20 litres" and "20L" are one size, so there is nothing to add to the list: the row
        # itself is the answer, and a sentence about lists would send them editing for nothing.
        message = str(response.data['name'])
        self.assertIn('same product twice', message)
        self.assertNotIn('Saizi / Rangi list', message)

    def test_a_size_answered_in_the_details_goes_on_the_same_list(self):
        catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil',
                size_options=[{'value': '20L', 'barcode': ''}])
        response = self.create(self.as_typist, name='Ndoo', brand='Dawid',
                               attributes={'size': '50L'})
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('"50L"', str(response.data['name']))
        self.assertIn('It comes in 20L', str(response.data['name']))

    def test_a_second_word_that_is_not_a_size_files_as_its_own_product(self):
        catalog('Kadi', brand='Kadi', niche='electronics', category='Smartphones',
                size_options=[{'value': '128GB', 'barcode': ''}])
        response = self.create(self.client_for(self.gadget_typist), name='Kadi mtandao',
                               brand='Kadi', category=str(self.phone_word.pk))
        self.assertEqual(response.status_code, 201, response.data)

    def test_a_model_number_beside_a_row_offering_colours_is_not_read_as_a_size(self):
        # "Tecno Spark 20" beside "Tecno Spark" is another phone, not another size. A bare
        # number carries no unit, so the guard has no evidence it is a variant and stays out.
        catalog('Spark', brand='Tecno', niche='electronics', category='Smartphones',
                colour_options=[{'value': 'bluu', 'barcode': ''}])
        response = self.create(self.client_for(self.gadget_typist), name='Spark 20',
                               brand='Tecno', category=str(self.phone_word.pk))
        self.assertEqual(response.status_code, 201, response.data)

    def test_a_row_with_no_size_list_files_the_way_it_always_did(self):
        # The safety rule: nothing about a merchant's or a typist's world changes until a lead
        # publishes an option list, so a filing next to a plain row is not refused.
        catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil')
        response = self.create(self.as_typist, name='Ndoo 50L', brand='Dawid')
        self.assertEqual(response.status_code, 201, response.data)

    def test_a_clash_on_a_shelf_that_never_asked_for_a_size_gives_no_size_advice(self):
        self.create(self.as_typist, attributes={'pack_size': '6 kwa kartoni'})
        response = self.create(self.as_lead, name='sunco   5l')
        self.assertEqual(response.status_code, 400, response.data)
        # "pack_size" is a carton count, not a size: an oil bottle told in the same
        # breath as a shoe would teach the typist a rule this shelf does not use.
        self.assertNotIn('Saizi', str(response.data['name']))

    def test_a_row_already_named_after_its_size_is_not_told_to_rename_it(self):
        catalog('Bata ya Kamba UK8', brand='Kamba', niche='fashion', category='Shoes',
                attributes={'size': 'UK8'})
        response = self.create(self.as_typist, name='Bata ya Kamba UK8', brand='Kamba')
        self.assertEqual(response.status_code, 400, response.data)
        # Same name, same size: this one genuinely is the duplicate. The advice that used to
        # fire here told the typist to put the size into the name, which is the habit that
        # split the family, so the plain answer stands and nothing about lists is said.
        message = str(response.data['name'])
        self.assertIn('already in the catalogue', message)
        self.assertNotIn('Saizi', message)

    def test_a_reused_barcode_is_refused(self):
        self.create(self.as_typist, barcode='6001234567890')
        response = self.create(self.client_for(self.gadget_typist), name='Kampala Sugar 1kg',
                               brand='Kampala', barcode='6001234567890',
                               category=str(self.phone_word.pk))
        self.assertEqual(response.status_code, 400)
        self.assertIn('barcode', response.data)

    def test_a_curator_cannot_edit_a_teammate_s_row(self):
        response = self.create(self.as_typist)
        url = f"/api/v1/catalog/master-products/{response.data['id']}/"
        refused = self.client_for(self.typist2).patch(url, {'name': 'Renamed by rival'}, format='json')
        self.assertEqual(refused.status_code, 403)
        allowed = self.as_typist.patch(url, {'name': 'Sunco 5 litre'}, format='json')
        self.assertEqual(allowed.status_code, 200, allowed.data)
        self.assertEqual(allowed.data['name'], 'Sunco 5 litre')

    def test_editing_an_editable_row_keeps_it_pending(self):
        # An edit must not smuggle a row onto the shelf without a lead's publish.
        created = self.create(self.as_typist)
        url = f"/api/v1/catalog/master-products/{created.data['id']}/"
        self.as_typist.patch(url, {'brand': 'Sunco Oil'}, format='json')
        row = MasterProduct.objects.get(pk=created.data['id'])
        self.assertEqual(row.review_status, 'pending')
        self.assertFalse(row.is_active)

    def test_a_row_in_another_vertical_is_not_even_found(self):
        created = self.create(self.as_typist)
        response = self.client_for(self.gadget_typist).patch(
            f"/api/v1/catalog/master-products/{created.data['id']}/",
            {'name': 'Crossed the aisle'}, format='json')
        # 404 rather than 403: a 403 confirms the row exists, which is a fact about
        # another team's work that this account has no reason to hold.
        self.assertEqual(response.status_code, 404)
        self.assertEqual(MasterProduct.objects.get(pk=created.data['id']).name, 'Sunco 5L')


    def test_a_row_comes_back_with_its_word_id_so_the_form_can_prefill(self):
        # ``category`` itself is write-only: the model has no such attribute, so a
        # response that echoed the pick as null would open the edit dialog with no
        # category chosen and invite a second filing of the same row.
        created = self.create(self.as_typist)
        self.assertEqual(created.data['categoryId'], str(self.oil.pk))
        again = self.as_typist.get(f"/api/v1/catalog/master-products/{created.data['id']}/").data
        self.assertEqual(again['categoryId'], str(self.oil.pk))
        self.assertEqual(again['categoryName'], 'Cooking Oil')
        self.assertEqual(again['categorySw'], 'Mafuta ya Kupikia')
        self.assertEqual(again['sectionKey'], 'food')

    def test_word_labels_do_not_cost_a_query_per_row_on_the_page(self):
        # A 50-row table that resolved each row's Swahili label one at a time is 50
        # queries per keystroke of search; the index is built once per response.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def fill(first, last):
            for index in range(first, last):
                catalog(f'Sunco Variant {index}', brand='Sunco', niche='food',
                        category='Cooking Oil', section=self.food)

        def measure():
            with CaptureQueriesContext(connection) as captured:
                response = self.as_typist.get('/api/v1/catalog/master-products/')
            return len(captured.captured_queries), response.data['count']

        fill(0, 4)
        small_queries, small_count = measure()
        self.assertEqual(small_count, 4)

        fill(4, 24)
        big_queries, big_count = measure()
        self.assertEqual(big_count, 24)
        self.assertLessEqual(big_queries, small_queries + 2)


class FitsAndMakerPickerTests(CurationApiTests):
    """The filing desk claims fits and *asks* for vocabulary — it never writes the vocabulary.

    Before this, the only box a curator had for "this fits a Hiace" was the size chips, so a typing
    team filled them with model names: every shop's size picker for a brake shoe offered bikes, and the
    question "what oil comes in 5L?" could not be answered at all, because the answer lived in a name.
    These tests hold the replacement to four rules — a claim is a row the catalogue already holds, one
    curator save is one write and one payday however many fits it carries, an unfiled word becomes a
    question rather than a table row, and a save that says nothing about fits cannot erase them.
    """

    def setUp(self):
        super().setUp()
        self.vehicles = CatalogSection.objects.get(key='vehicles')
        self.parts = CatalogCategory.objects.get(section=self.vehicles, name='Vehicle Parts')
        self.fitter = curator('fitter', 'vehicles')
        self.vehicle_lead = curator('vehicle-lead', 'vehicles', lead=True)
        self.as_fitter = self.client_for(self.fitter)
        self.as_vehicle_lead = self.client_for(self.vehicle_lead)
        self.tvs = filed_makers('TVS')[0]
        self.king = filed_fits(self.vehicles, 'TVS', 'King')
        self.boxer = filed_fits(self.vehicles, 'TVS', 'Boxer', 'BM 150')
        self.hiace = filed_fits(self.food, 'Toyota', 'Hiace')

    def file_part(self, client=None, **extra):
        extra.setdefault('name', 'Brake Shoe')
        return self.create(client or self.as_fitter, category=str(self.parts.pk), **extra)

    def row(self, response):
        return MasterProduct.objects.get(pk=response.data['id'])

    def claimed(self, row):
        """The branches this row claims, as labels — the table's own order is by newest first."""
        return sorted(fit.fitment_target.name for fit in row.fitments.all())

    def test_a_filed_claim_is_a_compatibility_row_not_a_word_on_the_product(self):
        response = self.file_part(fitmentIds=[str(self.king.pk), str(self.boxer.pk)])
        self.assertEqual(response.status_code, 201, response.data)
        row = self.row(response)
        self.assertEqual(self.claimed(row), ['BM 150', 'King'])
        # The typed name keeps its own words: the fit is a relation, so "Brake Shoe" still reads as
        # the part rather than as "Brake Shoe Hiace", and a picker can still answer "what fits a King".
        self.assertEqual(row.name, 'Brake Shoe')
        self.assertEqual(sorted(fit['full_path'] for fit in response.data['fitments']),
                         ['TVS > Boxer > BM 150', 'TVS > King'])

    def test_one_save_files_one_edit_carrying_the_claims_on_both_sides(self):
        # The trail has to show what the row claimed before the tap and after it, and it has to do it
        # in one line — a second entry per fit would charge the daily ceiling for one curator edit.
        row = self.row(self.file_part(fitmentIds=[str(self.king.pk)]))
        created = row.edits.get(action='created')
        self.assertEqual(created.after['fitments'], ['TVS > King'])
        self.assertNotIn('fitments', created.before)

        edited = self.as_fitter.patch(f'/api/v1/catalog/master-products/{row.pk}/',
                                      {'fitmentIds': [str(self.boxer.pk)]}, format='json')
        self.assertEqual(edited.status_code, 200, edited.data)
        change = row.edits.filter(action='edited').first()
        self.assertEqual(change.before['fitments'], ['TVS > King'])
        self.assertEqual(change.after['fitments'], ['TVS > Boxer > BM 150'])
        self.assertEqual(row.edits.exclude(action='edited').count(), 1)

    def test_a_save_that_says_nothing_about_fits_cannot_erase_them(self):
        # Half the desk patches one field: the barcode, the warranty. Absent is not "the picker is
        # empty", and a form that forgot the field would otherwise quietly un-file every fit.
        row = self.row(self.file_part(fitmentIds=[str(self.king.pk)]))
        response = self.as_fitter.patch(f'/api/v1/catalog/master-products/{row.pk}/',
                                        {'defaultWarranty': '6 months'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.claimed(row), ['King'])

    def test_an_empty_picker_clears_every_claim(self):
        row = self.row(self.file_part(fitmentIds=[str(self.king.pk), str(self.boxer.pk)]))
        response = self.as_fitter.patch(f'/api/v1/catalog/master-products/{row.pk}/',
                                        {'fitmentIds': []}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(row.fitments.count(), 0)
        self.assertEqual(response.data['fitments'], [])

    def test_a_claim_nobody_filed_is_refused_and_leaves_no_row(self):
        before = FitmentTarget.objects.count()
        response = self.file_part(fitmentIds=['not-a-fit'])
        self.assertEqual(response.status_code, 400)
        self.assertIn('fitmentIds', response.data)
        self.assertEqual(MasterProduct.objects.filter(name='Brake Shoe').count(), 0)
        self.assertEqual(FitmentTarget.objects.count(), before)

    def test_a_retired_branch_cannot_be_claimed(self):
        FitmentTarget.objects.filter(pk=self.king.pk).update(is_active=False)
        response = self.file_part(fitmentIds=[str(self.king.pk)])
        self.assertEqual(response.status_code, 400)
        self.assertIn('is retired', str(response.data))

    def test_a_branch_from_another_vertical_is_refused(self):
        # The branch is real, which is exactly why the refusal has to be explicit: a vehicle part that
        # claims a grocery curators' tree answers "what fits a Hiace" with a lie, and the tree it
        # borrowed belongs to another team's judgement.
        response = self.file_part(fitmentIds=[str(self.hiace.pk)])
        self.assertEqual(response.status_code, 400)
        self.assertIn('filed under', str(response.data))
        self.assertEqual(MasterProduct.objects.filter(name='Brake Shoe').count(), 0)

    def test_maker_text_that_matches_a_filed_brand_is_linked_and_reshelled(self):
        # A typist writes "tvs"; the catalogue holds "TVS". The row adopts the filed spelling and gains
        # the link, so "show me TVS parts" finds it and one maker is not filed as three spellings.
        row = self.row(self.file_part(brand=' tvs '))
        self.assertEqual(row.brand_ref_id, self.tvs.pk)
        self.assertEqual(row.brand, 'TVS')

    def test_an_unfiled_maker_stays_text_and_invents_nothing_by_itself(self):
        # A save that merely mentions a maker nobody filed is not a request about it — most of the
        # catalogue predates the tables, and asking on every save would bury the desk under backfill.
        brands = Brand.objects.count()
        row = self.row(self.file_part(brand='Mwangalia'))
        self.assertEqual(row.brand, 'Mwangalia')
        self.assertIsNone(row.brand_ref_id)
        self.assertEqual(Brand.objects.count(), brands)
        self.assertFalse(row.edits.filter(action='requested').exists())

    def test_requesting_a_maker_writes_an_ask_rather_than_a_brand_row(self):
        brands = Brand.objects.count()
        row = self.row(self.file_part(brand='Mwangalia', brandRequests='Mwangalia Gold'))
        self.assertEqual(Brand.objects.count(), brands)
        ask = row.edits.filter(action='requested').first()
        self.assertEqual(ask.after['kind'], 'brand')
        self.assertEqual(ask.after['value'], 'Mwangalia Gold')
        # Folded, so a second typist asking for "gold mwangalia" joins this line instead of opening
        # a second one for the same word.
        self.assertEqual(ask.after['key'], catalog_brand_key('Mwangalia Gold'))

        self.as_fitter.patch(f'/api/v1/catalog/master-products/{row.pk}/',
                             {'brandRequests': 'mwangalia gold'}, format='json')
        self.assertEqual(row.edits.filter(action='requested').count(), 1)

    def test_requesting_a_fit_writes_an_ask_and_no_branch(self):
        targets = FitmentTarget.objects.count()
        row = self.row(self.file_part(fitmentRequests='Boxer 125; Supro'))
        self.assertEqual(FitmentTarget.objects.count(), targets)
        asks = {ask.after['value'] for ask in row.edits.filter(action='requested')}
        self.assertEqual(asks, {'Boxer 125', 'Supro'})
        self.assertEqual({ask.after['kind'] for ask in row.edits.filter(action='requested')},
                         {'fitment'})

    def test_claims_cost_one_write_and_one_payday(self):
        left = writes_left_today(self.fitter)
        row = self.row(self.file_part(fitmentIds=[str(self.king.pk), str(self.boxer.pk)]))
        self.assertEqual(writes_left_today(self.fitter), left - 1)
        # Three fits is one row of typing: a lead approving it owes the typist for the row, not for
        # every branch the picker happened to offer.
        published = self.as_vehicle_lead.post(f'/api/v1/catalog/master-products/{row.pk}/publish/')
        self.assertEqual(published.status_code, 200, published.data)
        self.assertEqual(CatalogCredit.objects.filter(master_product=row).count(), 1)

    def test_a_warranty_count_files_beside_the_sentence_it_came_from(self):
        row = self.row(self.file_part(defaultWarranty='2 years', warrantyMonths=24))
        self.assertEqual(row.warranty_months, 24)
        self.assertEqual(row.default_warranty, '2 years')
        too_big = self.file_part(name='Clutch Plate', warrantyMonths=5000)
        self.assertEqual(too_big.status_code, 400)


class SheetVocabularyReadTests(CurationApiTests):
    """The bulk read a spreadsheet is judged against — every word, not one page of them.

    The pickers answer 24 makers and one branch because a phone should not carry a tree. A sheet does the
    opposite job: it writes the filed words into the file as reference tabs and refuses a line naming a word
    that is not among them. That refusal is only true against the whole list, so this read answers it entire
    — and the tests hold the two halves of that sentence: nothing truncated, and nothing from a lane the
    sheet was not written for.
    """

    def setUp(self):
        super().setUp()
        self.vehicles = CatalogSection.objects.get(key='vehicles')
        self.parts = CatalogCategory.objects.get(section=self.vehicles, name='Vehicle Parts')
        self.fitter = curator('fitter', 'vehicles')
        self.as_fitter = self.client_for(self.fitter)
        self.tvs = filed_makers('TVS')[0]
        filed_fits(self.vehicles, 'TVS', 'King')
        filed_fits(self.vehicles, 'TVS', 'Boxer', 'BM 150')
        filed_fits(self.food, 'Toyota', 'Hiace')

    def read(self, client=None, section='vehicles'):
        return (client or self.as_fitter).get('/api/v1/catalog/vocabulary/', {'section': section})

    def test_a_curator_gets_every_maker_and_every_branch_in_one_answer(self):
        filed_makers(*[f'Maker {index}' for index in range(30)])
        response = self.read()
        self.assertEqual(response.status_code, 200, response.data)
        # No page envelope: the desk cannot know it stopped early, and a sheet must.
        self.assertNotIn('results', response.data)
        self.assertNotIn('next', response.data)
        self.assertEqual(len(response.data['makers']), 31)
        # The whole tree, not its leaves: "TVS" is a fit a row may claim, and a sheet naming it is not
        # inventing a maker.
        self.assertEqual(
            sorted(fit['full_path'] for fit in response.data['fits']),
            ['TVS', 'TVS > Boxer', 'TVS > Boxer > BM 150', 'TVS > King'])

    def test_a_sheet_is_answered_only_for_the_vertical_it_was_written_for(self):
        # The typing team reading vehicles cannot have their food sheet judged against vehicles' branches:
        # the lanes answer each other only to someone who holds both.
        fits = {fit['full_path'] for fit in self.read().data['fits']}
        self.assertNotIn('Toyota > Hiace', fits)
        as_lead = self.client_for(self.lead)
        self.assertIn('Toyota > Hiace',
                      {fit['full_path'] for fit in self.read(as_lead, 'food').data['fits']})

    def test_a_branch_filed_with_no_vertical_answers_every_lane(self):
        # The importer lets a row claim a lane-less target, so a sheet judged without it would refuse a
        # line the server files — the one disagreement this read exists to avoid.
        FitmentTarget.objects.create(name='Universal', target_type='model', section=None)
        as_lead = self.client_for(self.lead)
        self.assertIn('Universal', [fit['name'] for fit in self.read().data['fits']])
        self.assertIn('Universal', [fit['name'] for fit in self.read(as_lead, 'food').data['fits']])

    def test_a_maker_answer_carries_the_rows_that_stood_on_it(self):
        MasterProduct.objects.create(name='Brake Shoe', brand='TVS', brand_ref=self.tvs,
                                     category=self.parts, review_status='approved', is_active=True)
        maker = next(entry for entry in self.read().data['makers'] if entry['name'] == 'TVS')
        self.assertEqual(maker['rows'], 1)

    def test_a_merchant_and_a_foreign_vertical_are_both_answered_the_door(self):
        self.assertEqual(self.read(self.client_for(self.merchant)).status_code, 403)
        self.assertEqual(self.read(self.client_for(self.gadget_typist)).status_code, 403)

    def test_a_sheet_without_a_vertical_is_asked_to_name_one(self):
        response = self.as_fitter.get('/api/v1/catalog/vocabulary/')
        self.assertEqual(response.status_code, 400)
        self.assertIn('section', response.data)


class ReviewTests(CurationApiTests):
    def setUp(self):
        super().setUp()
        self.created = self.create(self.as_typist).data['id']
        self.url = f'/api/v1/catalog/master-products/{self.created}/'

    def test_a_curator_cannot_publish(self):
        response = self.as_typist.post(f'{self.url}publish/')
        self.assertEqual(response.status_code, 403)

    def test_a_lead_cannot_publish_their_own_row(self):
        own = self.create(self.as_lead, name='Fresh Pilot Lake Milk 500ml').data['id']
        response = self.as_lead.post(f'/api/v1/catalog/master-products/{own}/publish/')
        self.assertEqual(response.status_code, 403)
        self.assertFalse(MasterProduct.objects.get(pk=own).is_active)

    def test_a_lead_publishes_another_person_s_row(self):
        response = self.as_lead.post(f'{self.url}publish/')
        self.assertEqual(response.status_code, 200, response.data)
        row = MasterProduct.objects.get(pk=self.created)
        self.assertTrue(row.is_active)
        self.assertEqual(row.review_status, 'approved')
        self.assertEqual(row.published_by, str(self.lead.pk))
        self.assertIsNotNone(row.published_at)

    def test_a_published_row_reaches_the_matching_shop_picker(self):
        self.as_lead.post(f'{self.url}publish/')
        names = {r.name for r in search_master_products(shop=self.shop)}
        self.assertIn('Sunco 5L', names)

    def test_a_superuser_may_publish_their_own_row(self):
        # The one account that answers for the whole catalogue, so self-review is
        # not a control it can lose; the grant itself stays superuser-only.
        boss = User.objects.create_superuser('root', 'root@example.com', 'root-pw-1')
        own = self.create(self.client_for(boss), name='Fresh Pilot Lake Milk 500ml').data['id']
        response = self.client_for(boss).post(
            f'/api/v1/catalog/master-products/{own}/publish/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(MasterProduct.objects.get(pk=own).is_active)

    def test_rejecting_keeps_the_row_for_the_person_who_typed_it(self):
        response = self.as_lead.post(f'{self.url}reject/')
        self.assertEqual(response.status_code, 200)
        row = MasterProduct.objects.get(pk=self.created)
        self.assertFalse(row.is_active)
        self.assertEqual(row.review_status, 'rejected')

    def test_a_retired_row_survives_and_keeps_its_shop_links(self):
        self.as_lead.post(f'{self.url}publish/')
        product = Product.objects.create(
            shop=self.shop, branch=self.branch, name='Sunco 5L', unit='pcs',
            buying_price=Decimal('0'), selling_price=Decimal('12000'),
            master_product=MasterProduct.objects.get(pk=self.created),
        )
        response = self.as_typist.delete(self.url)
        self.assertEqual(response.status_code, 204)
        row = MasterProduct.objects.get(pk=self.created)
        self.assertFalse(row.is_active)
        # Switching off is the curator's act, not a lead's judgement: the approval
        # decision survives, so the panel never reads "rejected" to the typist.
        self.assertEqual(row.review_status, 'approved')
        product.refresh_from_db()
        self.assertEqual(str(product.master_product_id), str(self.created))

    def test_a_switched_off_row_still_blocks_the_same_product_being_filed_twice(self):
        self.as_lead.post(f'{self.url}publish/')
        self.as_typist.delete(self.url)
        response = self.create(self.as_typist, name='Sunco 5L')
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('already in the catalogue', str(response.data['name']))

    def test_a_switched_off_row_can_be_restored_from_the_audit_snapshot(self):
        self.as_lead.post(f'{self.url}publish/')
        self.as_typist.delete(self.url)
        response = self.as_typist.post(f'{self.url}restore/')
        self.assertEqual(response.status_code, 200, response.data)
        row = MasterProduct.objects.get(pk=self.created)
        self.assertTrue(row.is_active)
        self.assertEqual(row.review_status, 'approved')

    def test_a_teammate_cannot_restore_a_row_they_did_not_switch_off(self):
        self.as_lead.post(f'{self.url}publish/')
        self.as_typist.delete(self.url)
        response = self.client_for(self.typist2).post(f'{self.url}restore/')
        self.assertEqual(response.status_code, 403)

    def test_a_lead_can_switch_off_a_row_another_typist_filed(self):
        # Restore has always been a lead's act in their own vertical, so the paired act of
        # taking a bad row down could not be left to whoever typed it: once that person's
        # account closed, the row stayed live with nobody able to act on it.
        self.as_lead.post(f'{self.url}publish/')
        response = self.as_lead.delete(self.url)
        self.assertEqual(response.status_code, 204, response.data)
        self.assertFalse(MasterProduct.objects.get(pk=self.created).is_active)

    def test_a_teammate_still_cannot_switch_off_another_person_s_row(self):
        # Opening the lead's half of that pair must not undo the reason the editing rule
        # exists: two people over one row, one of them quietly winning.
        self.as_lead.post(f'{self.url}publish/')
        response = self.client_for(self.typist2).delete(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(MasterProduct.objects.get(pk=self.created).is_active)

    def test_a_refusal_names_the_rule_that_refused_it(self):
        # Both refusals used to read "Catalogue curator access required", which sent a
        # typist to check a grant they already hold. One needs a grant, the other needs a
        # lead, so they cannot share a sentence.
        teammate = self.client_for(self.typist2).patch(
            self.url, {'name': 'Renamed Over Someone'}, format='json')
        self.assertEqual(teammate.status_code, 403)
        self.assertIn('another typist', str(teammate.data['detail']))

        grocery_lead = curator('grocery-only-lead', 'food', lead=True)
        handset = self.create(self.client_for(self.gadget_typist), name='Tecno Spark 20',
                              category=str(self.phone_word.pk)).data['id']
        outside = self.client_for(grocery_lead).delete(
            f'/api/v1/catalog/master-products/{handset}/')
        self.assertEqual(outside.status_code, 403)
        self.assertIn('not one of your verticals', str(outside.data['detail']))

    def test_the_undo_window_is_seven_days(self):
        self.as_lead.post(f'{self.url}publish/')
        self.as_typist.delete(self.url)
        CatalogEdit.objects.filter(master_product_id=self.created, action='retired').update(
            created_at=timezone.now() - timedelta(days=8)
        )
        response = self.as_typist.post(f'{self.url}restore/')
        self.assertEqual(response.status_code, 400)
        self.assertIn('7 days', response.data['detail'])

    def test_restoring_a_row_that_was_never_switched_off_is_refused(self):
        response = self.as_typist.post(f'{self.url}restore/')
        self.assertEqual(response.status_code, 400)


class VocabularyAndWorkListTests(CurationApiTests):
    def test_the_work_list_lists_only_what_this_account_may_reach(self):
        catalog('Cooking oil 5l', brand='Sunco', niche='food', category='Cooking Oil',
                section=self.food)
        MasterProduct.objects.filter(name='Cooking oil 5l').update(
            review_status='pending', is_active=False)
        response = self.as_typist.get('/api/v1/catalog/sections/')
        self.assertEqual(response.status_code, 200)
        rows = response.data['sections']
        # A grocery typist gets one lane, not a menu of eleven they cannot open.
        self.assertEqual([row['key'] for row in rows], ['food'])
        self.assertEqual(rows[0]['pending'], 1)
        self.assertEqual(rows[0]['live'], 0)
        self.assertEqual(rows[0]['canWrite'], True)
        self.assertEqual(rows[0]['nameSw'], 'Chakula na Vyakula')

        lead_rows = self.as_lead.get('/api/v1/catalog/sections/').data['sections']
        self.assertEqual(len(lead_rows), 13)
        by_key = {row['key']: row for row in lead_rows}
        self.assertEqual(by_key['electronics']['canWrite'], True)
        # The lead reads the pharmacy queue to judge it, but does not type into it.
        self.assertEqual(by_key['health']['canWrite'], False)
        self.assertEqual(by_key['health']['live'], 0)

    def test_the_work_list_carries_the_report_figures_field_for_field(self):
        # The lead argues with the panel by running the report, so the two have to say the same
        # numbers about the same rows — including the ones nobody has heard of yet.
        shop, _, _ = make_shop('Curation Corner')
        oil = catalog('Cooking oil 5l', brand='Sunco', section=self.food, category='Cooking Oil',
                      barcode='6001234500011', size_options=[{'value': '5L', 'barcode': ''}])
        oil.category = self.oil
        oil.save()
        catalog('Rice 25kg', brand='Mchele', section=self.food, category='Cooking Oil',
                review_status='pending', is_active=False)
        Product.objects.create(shop=shop, name='Cooking oil', master_product=oil, is_active=True)
        asked(oil, shop, '20L')

        served = {row['key']: row for row in self.as_lead.get('/api/v1/catalog/sections/').data['sections']}
        fields = ('rows', 'live', 'pending', 'tapped', 'shops', 'coded', 'sized',
                  'wordsFiled', 'wordsUnused', 'asksOpen')
        for line in catalog_coverage():
            self.assertEqual({key: served[line['key']][key] for key in fields},
                             {key: line[key] for key in fields}, line['key'])
        grocery = served['food']
        self.assertEqual([grocery['rows'], grocery['live'], grocery['pending']], [2, 1, 1])
        self.assertEqual([grocery['tapped'], grocery['shops'], grocery['coded']], [1, 1, 1])
        self.assertEqual([grocery['sized'], grocery['asksOpen']], [1, 1])
        # One of the lane's filed words now has a row linked to it, and the panel says so.
        filed_words = CatalogCategory.objects.filter(section=self.food, is_active=True).count()
        self.assertEqual([grocery['wordsFiled'], grocery['wordsUnused']],
                         [filed_words, filed_words - 1])

    def test_the_work_list_opens_in_one_pass_whatever_the_lanes(self):
        # The panel used to ask each vertical for its pending count separately, so opening it cost a
        # round trip per lane and got slower as the taxonomy grew. Counting the queries before and
        # after widening the tree is the only way to see that regression rather than live with it.
        with CaptureQueriesContext(connection) as twelve:
            self.as_lead.get('/api/v1/catalog/sections/')
        for index in range(3):
            CatalogSection.objects.create(key=f'extra-lane-{index}', name=f'Extra lane {index}',
                                          name_sw=f'Lani ya ziada {index}', is_active=True)
        with CaptureQueriesContext(connection) as fifteen:
            self.as_lead.get('/api/v1/catalog/sections/')
        self.assertEqual(len(twelve), len(fifteen),
                         'the work list costs more queries now that the tree is wider')
        # And a typist granted one lane is not cheaper in a way that hides the cost from the lead who
        # opens this screen every morning.
        with CaptureQueriesContext(connection) as typist:
            self.client_for(self.gadget_typist).get('/api/v1/catalog/sections/')
        self.assertEqual(len(typist), len(fifteen))

    def test_a_row_on_a_lane_nobody_filed_is_counted_rather_than_lost(self):
        # A row whose link is missing and whose lane text names no section fits no line of the list.
        # Dropping it off the panel is how it stays unreachable: the tree looks finished, and the row
        # is filed under nothing anybody owns.
        MasterProduct.objects.create(name='Loose anchor chain', brand='', category_name='Marine',
                                     niche='marine')
        unfiled = self.as_lead.get('/api/v1/catalog/sections/').data['unfiled']
        self.assertEqual([unfiled['rows'], unfiled['live'], unfiled['keys']], [1, 1, ['marine']])

    def test_a_row_with_neither_link_nor_lane_still_has_to_be_counted(self):
        # The blank is the shape a hand-typed import leaves behind, and it is the row a "the catalogue
        # is full" reading would miss entirely.
        MasterProduct.objects.create(name='Nameless stock', brand='', category_name='', niche='')
        unfiled = self.as_lead.get('/api/v1/catalog/sections/').data['unfiled']
        self.assertEqual([unfiled['rows'], unfiled['live'], unfiled['keys']], [1, 1, ['']])

    def test_a_curator_reads_the_words_but_cannot_add_one(self):
        listed = self.as_typist.get('/api/v1/catalog/categories/', {'section': 'food'})
        self.assertEqual(listed.status_code, 200)
        words = {row['name']: row for row in listed.data['categories']}
        self.assertEqual(words['Cooking Oil']['nameSw'], 'Mafuta ya Kupikia')

        added = self.as_typist.post('/api/v1/catalog/categories/',
                                    {'section': 'food', 'name': 'Rice', 'nameSw': 'Mchele'},
                                    format='json')
        self.assertEqual(added.status_code, 403)

    def test_a_lead_adds_a_word_and_it_becomes_picklable(self):
        added = self.as_lead.post('/api/v1/catalog/categories/',
                                 {'section': 'food', 'name': 'Rice', 'nameSw': 'Mchele'},
                                 format='json')
        self.assertEqual(added.status_code, 201, added.data)
        self.assertEqual(added.data['label'], 'Mchele (Rice)')
        response = self.create(self.as_typist, name='Pishori Rice 5kg', brand='Pishori',
                               category=added.data['id'])
        self.assertEqual(response.status_code, 201, response.data)

    def test_a_second_spelling_of_a_word_is_refused(self):
        first = self.as_lead.post('/api/v1/catalog/categories/',
                                 {'section': 'food', 'name': 'Rice', 'nameSw': 'Mchele'},
                                 format='json')
        self.assertEqual(first.status_code, 201)
        again = self.as_lead.post('/api/v1/catalog/categories/',
                                 {'section': 'food', 'name': 'rice'}, format='json')
        self.assertEqual(again.status_code, 400)

    def test_a_curator_cannot_read_another_vertical_s_words(self):
        response = self.as_typist.get('/api/v1/catalog/categories/', {'section': 'electronics'})
        self.assertEqual(response.status_code, 403)


class ShelfWordFilterTests(CurationApiTests):
    """``?category=<word id>`` — the desk's second level, Sehemu then Kundi.

    A word owns its rows by name rather than by a foreign key, so the filter and the
    pill's own count have to agree on the match: case-folded, and inside the vertical the
    curator is reading. Refusing a word the caller cannot read is the part a filter cannot
    get wrong, because the same name files rows in two verticals.
    """

    def names(self, client, **params):
        response = client.get('/api/v1/catalog/master-products/', params)
        self.assertEqual(response.status_code, 200, response.data)
        return {row['name'] for row in response.data['results']}

    def setUp(self):
        super().setUp()
        catalog('Sunco 5L', brand='Sunco', niche='food', category='Cooking Oil', section=self.food)
        catalog('Kaskaz Ground', brand='Kaskaz', niche='food', category='Spices', section=self.food)
        catalog('Tecno Spark 20', brand='Tecno', niche='electronics',
                category='Smartphones', section=self.electronics)

    def test_a_word_lists_only_the_rows_filed_under_it(self):
        self.assertEqual(self.names(self.as_lead, category=str(self.oil.pk)), {'Sunco 5L'})

    def test_the_word_still_matches_rows_filed_in_another_case(self):
        # Nothing stops an imported or admin-filed row from carrying "cooking oil", and the
        # shelf has to reach it — a pill that shows a row and filters to none reads as a
        # broken desk, not as a row in the wrong case.
        catalog('Lower case tin', brand='Pamolive', niche='food', category='cooking oil',
                section=self.food)
        self.assertEqual(
            self.names(self.as_lead, category=str(self.oil.pk)), {'Sunco 5L', 'Lower case tin'})

    def test_the_param_answers_to_every_spelling_the_app_sends(self):
        self.assertEqual(self.names(self.as_lead, categoryId=str(self.oil.pk)), {'Sunco 5L'})
        self.assertEqual(self.names(self.as_lead, category_id=str(self.oil.pk)), {'Sunco 5L'})

    def test_a_blank_word_is_no_filter_at_all(self):
        # Same as a blank ``section``: clearing the pill on the desk means "show the vertical".
        self.assertEqual(self.names(self.as_lead, section='food', category=''),
                         {'Sunco 5L', 'Kaskaz Ground'})

    def test_the_word_filter_composes_with_vertical_state_and_search(self):
        catalog('Sunco one litre', brand='Sunco', niche='food', category='Cooking Oil',
                section=self.food, review_status='pending', is_active=False)
        # Same word, another vertical: the desk sent ``section`` with the pill, and a shelf
        # is one vertical's, never a name shared across the catalogue.
        catalog('Sunco drum', brand='Sunco', niche='electronics', category='Cooking Oil',
                section=self.electronics)
        lead = self.as_lead
        scoped = str(self.oil.pk)
        self.assertEqual(self.names(lead, section='food', category=scoped),
                         {'Sunco 5L', 'Sunco one litre'})
        self.assertEqual(self.names(lead, section='food', category=scoped,
                                    review_status='pending'), {'Sunco one litre'})
        self.assertEqual(self.names(lead, section='food', category=scoped, search='5L'),
                         {'Sunco 5L'})

    def test_a_word_from_a_vertical_this_curator_cannot_read_is_refused(self):
        # The food typist is handed a phones word id by nothing but a hand-made request.
        # Rows must not arrive for a vertical they cannot open, and refusing is louder than
        # an empty list, which they would report as "the shelf has nothing on it".
        response = self.as_typist.get('/api/v1/catalog/master-products/',
                                      {'category': str(self.phone_word.pk)})
        self.assertEqual(response.status_code, 403)
        self.assertIn('not one you can read', str(response.data['detail']))
        # Naming their own vertical does not smuggle the other one's shelf in.
        hidden = self.as_typist.get('/api/v1/catalog/master-products/',
                                    {'section': 'food', 'category': str(self.phone_word.pk)})
        self.assertEqual(hidden.status_code, 403)

    def test_a_word_that_does_not_exist_is_refused(self):
        # A uuid-shaped id that matches no word, and one that is not an id at all, both say
        # so: a mistyped param that quietly returns nobody's rows is the failure here.
        import uuid

        for value in ('not-a-word', str(uuid.uuid4())):
            response = self.as_lead.get('/api/v1/catalog/master-products/', {'category': value})
            self.assertEqual(response.status_code, 400, value)
            self.assertIn('category', response.data)


class ShelfWordCountTests(CurationApiTests):
    """The two numbers on a pill: how many rows are live, and how many wait for a lead.

    The desk counts a whole vertical at once so the pill cloud does not cost two queries
    per shelf, and the batch answer has to match the single-word one the POST and PATCH
    paths still use.
    """

    def words(self, client, section):
        response = client.get('/api/v1/catalog/categories/', {'section': section})
        self.assertEqual(response.status_code, 200, response.data)
        return {row['name']: row for row in response.data['categories']}

    def file(self, name, category, **kwargs):
        """A row on the desk itself, so it carries the shelf's word and a real submitter."""
        return self.create(self.as_typist, name=name, category=str(category.pk), **kwargs)

    def test_a_pill_says_how_many_rows_wait_for_a_lead(self):
        catalog('Live tin', brand='Sunco', niche='food', category='Cooking Oil', section=self.food)
        # The second live row is filed under another spelling of the word: ``rows`` has always
        # folded case, and ``pending`` is its sibling, so it folds the same way.
        catalog('Second live tin', brand='Pwani', niche='food', category='cooking oil',
                section=self.food)
        catalog('Waiting tin', brand='Kokoo', niche='food', category='Cooking Oil',
                section=self.food, review_status='pending', is_active=False)
        catalog('Waiting pouch', brand='Fresh', niche='food', category='COOKING OIL',
                section=self.food, review_status='pending', is_active=False)
        # A rejected row is neither live nor waiting, and a row on another shelf belongs to
        # that pill.
        catalog('Judged tin', brand='Five', niche='food', category='Cooking Oil',
                section=self.food, review_status='rejected', is_active=False)
        catalog('Waiting spice', brand='Kaskaz', niche='food', category='Spices',
                section=self.food, review_status='pending', is_active=False)

        oils = self.words(self.as_typist, 'food')['Cooking Oil']
        self.assertEqual(oils['rows'], 2)
        self.assertEqual(oils['pending'], 2)
        spices = self.words(self.as_typist, 'food')['Spices']
        self.assertEqual((spices['rows'], spices['pending']), (0, 1))

    def test_a_word_with_no_rows_of_its_own_reports_both_as_zero(self):
        self.assertEqual(
            (self.words(self.as_typist, 'food')['Sugar & Salt']['rows'],
             self.words(self.as_typist, 'food')['Sugar & Salt']['pending']),
            (0, 0))

    def test_the_counts_a_new_word_answers_with_match_the_list(self):
        added = self.as_lead.post('/api/v1/catalog/categories/',
                                  {'section': 'food', 'name': 'Rice', 'nameSw': 'Mchele'},
                                  format='json')
        self.assertEqual(added.status_code, 201, added.data)
        self.assertEqual((added.data['rows'], added.data['pending']), (0, 0))
        word = CatalogCategory.objects.get(pk=added.data['id'])
        # Filed through the desk, so the row is pending and switched off: the single-word
        # count a PATCH answer uses must agree with the batch one the list uses.
        self.file('Pishori 5kg', word, brand='Pishori')

        patched = self.as_lead.patch(f'/api/v1/catalog/categories/{word.pk}/',
                                     {'fields': [{'key': 'weight'}]}, format='json')
        self.assertEqual(patched.status_code, 200, patched.data)
        self.assertEqual((patched.data['rows'], patched.data['pending']), (0, 1))
        listed = self.words(self.as_typist, 'food')['Rice']
        self.assertEqual((listed['rows'], listed['pending']), (0, 1))

    def test_the_word_list_does_not_cost_a_query_per_shelf(self):
        # Two numbers asked per pill made the categories call grow with the vertical's word
        # count — a dozen shelves, a dozen-and-a-bit round trips before the desk paints. The
        # whole vertical is counted in one grouped query instead.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def measure():
            with CaptureQueriesContext(connection) as captured:
                listed = self.as_typist.get('/api/v1/catalog/categories/', {'section': 'food'})
            return len(captured.captured_queries), listed.data['categories']

        before, shelves = measure()
        self.assertGreater(len(shelves), 4)
        for index in range(12):
            catalog(f'Sunco tin {index}', brand='Sunco', niche='food', category='Cooking Oil',
                    section=self.food)
            catalog(f'Kaskaz {index}', brand='Kaskaz', niche='food', category='Spices',
                    section=self.food, review_status='pending', is_active=False)
        after, recounted = measure()

        self.assertLessEqual(after, before)
        self.assertLess(after, len(shelves))
        by_name = {row['name']: row for row in recounted}
        self.assertEqual((by_name['Cooking Oil']['rows'], by_name['Spices']['pending']), (12, 12))


class EditFeedAndCapTests(CurationApiTests):
    def test_the_edit_feed_is_lead_work(self):
        self.create(self.as_typist)
        self.assertEqual(self.as_typist.get('/api/v1/catalog/edits/').status_code, 403)
        response = self.as_lead.get('/api/v1/catalog/edits/')
        self.assertEqual(response.status_code, 200)
        actions = [row['action'] for row in response.data['edits']]
        self.assertEqual(actions, ['created'])
        self.assertEqual(response.data['edits'][0]['editorEmail'], 'typist@example.com')

    def test_the_daily_cap_stops_filing_at_one_hundred_and_fifty(self):
        row = catalog('Seed row', niche='food', category='Cooking Oil', section=self.food)
        CatalogEdit.objects.bulk_create([
            CatalogEdit(master_product=row, editor=str(self.typist.pk), editor_email='typist@example.com',
                        action='created', before={}, after={})
            for _ in range(150)
        ])
        response = self.create(self.as_typist, name='One too many')
        self.assertEqual(response.status_code, 429)
        self.assertIn('Daily catalogue limit', str(response.data))
        self.assertFalse(MasterProduct.objects.filter(name='One too many').exists())

    def test_a_lead_s_publishes_do_not_spend_the_typing_budget(self):
        row = catalog('Seed row', niche='food', category='Cooking Oil', section=self.food)
        CatalogEdit.objects.bulk_create([
            CatalogEdit(master_product=row, editor=str(self.lead.pk), editor_email='grocery-lead@example.com',
                        action='published', before={}, after={})
            for _ in range(150)
        ])
        response = self.create(self.as_lead, name='Still filing')
        self.assertEqual(response.status_code, 201, response.data)


class AdminFormSharesTheRulesTests(CurationApiTests):
    """The admin stays the owner's tool, so it must refuse what the API refuses.

    Otherwise the same product is blocked on the curator's screen and accepted two
    tabs away, and every matching shop's picker shows two rows for one item.
    """

    def form(self, **data):
        from apps.products.admin import MasterProductAdminForm

        return MasterProductAdminForm(data={
            'name': 'Sunco 5L', 'brand': 'Sunco', 'barcode': '', 'niche': 'food',
            'is_verified': True, 'is_active': True, 'requires_imei': False,
            'attributes': '{}', 'catalog_category': str(self.oil.pk), **data,
        })

    def test_the_admin_form_still_files_a_clean_row_as_approved(self):
        # A row the owner files here is live at once: the review queue gates the
        # typing team, it is not a new step added to the owner's own tool.
        form = self.form()
        self.assertTrue(form.is_valid(), form.errors)
        row = form.save()
        self.assertEqual(row.review_status, 'approved')
        self.assertTrue(row.is_active)
        self.assertEqual(row.category_name, 'Cooking Oil')

    def test_the_admin_shapes_an_answer_the_same_way_the_desk_does(self):
        # Two doors, one vocabulary: an owner's row that stores "5 litres" beside the
        # till's "litre" is the same split the curator API was fixed for.
        form = self.form(attributes='{"volume": "5 litres", "pack_type": "Bottle"}')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['attributes'],
                         {'volume': '5 litre', 'pack_type': 'Bottle'})

    def test_the_admin_refuses_a_second_spelling_of_a_row(self):
        self.create(self.as_typist, name='Sunco Cooking Oil 5L')
        form = self.form(name='sunco   cooking oil 5l')
        self.assertFalse(form.is_valid())
        self.assertIn('name', form.errors)

    def test_the_admin_shows_the_same_size_rule_the_api_does(self):
        catalog('Ndoo', brand='Dawid', niche='food', category='Cooking Oil',
                size_options=[{'value': '20L', 'barcode': ''}])
        form = self.form(name='Ndoo 50L', brand='Dawid')
        self.assertFalse(form.is_valid())
        # Joined rather than printed: ``str(form.errors['name'])`` renders an ``<ul>`` and
        # escapes the quotes the message puts around the size the typist actually typed.
        message = ' '.join(form.errors['name'])
        self.assertIn('It comes in 20L', message)
        self.assertIn('"50L"', message)

    def test_the_admin_types_sizes_into_the_row_not_into_a_second_name(self):
        # The comma run a person writes is the same answer as the chips on the desk, and both
        # land as entries a till can read — a raw "30L" in a JSON column matches nothing.
        form = self.form(name='Ndoo', brand='Dawid', size_options='20L, 20 litres, 42/43',
                         colour_options='nyekundu, buluu')
        self.assertTrue(form.is_valid(), form.errors)
        row = form.save()
        # "20L" and "20 litres" are one size and are stored once; "42/43" is one shoe that
        # fits two fittings, so the slash stays inside the value rather than splitting it.
        self.assertEqual([option['value'] for option in row.size_options], ['20L', '42/43'])
        self.assertEqual([option['value'] for option in row.colour_options],
                         ['nyekundu', 'buluu'])

    def test_the_admin_refuses_a_code_already_filed(self):
        self.create(self.as_typist, barcode='6001234567890')
        form = self.form(name='Something Else Entirely', barcode='6001234567890')
        self.assertFalse(form.is_valid())
        self.assertIn('barcode', form.errors)


class ShelfWordFieldsTests(CurationApiTests):
    """What a given kind of product is expected to say about itself.

    A handset and a five-litre bottle of oil are both "products", but the questions
    worth asking are nothing alike — and the master row stores its details in one
    free-form blob. These tests hold the two things that make that usable: the list a
    word resolves to when nobody configured it, and who may change it.
    """

    def words(self, client, section):
        response = client.get('/api/v1/catalog/categories/', {'section': section})
        self.assertEqual(response.status_code, 200, response.data)
        return {row['name']: row for row in response.data['categories']}

    def test_a_known_shelf_asks_for_the_details_its_shopkeeper_comparisons_need(self):
        oil = self.words(self.as_typist, 'food')['Cooking Oil']
        self.assertFalse(oil['ownFields'])
        self.assertEqual([field['key'] for field in oil['fields']],
                         ['volume', 'pack_type', 'shelf_life'])
        self.assertEqual(oil['fields'][0]['sw'], 'Kiasi (ml/l)')
        self.assertTrue(oil['fields'][0]['required'])
        self.assertFalse(oil['fields'][1]['required'])

    def test_the_phones_shelf_asks_the_questions_the_phones_desk_already_types(self):
        # The same words ``seed_electronics_catalog`` writes row by row, plus the one twelve
        # filed handsets typed with nothing asking for it, so a typist's form and an existing
        # catalogue row speak one vocabulary.
        phones = self.words(self.as_lead, 'electronics')['Smartphones']
        self.assertEqual([field['key'] for field in phones['fields']],
                         ['storage', 'ram', 'screen', 'battery', 'camera', 'network', 'condition'])
        self.assertEqual([field['key'] for field in phones['fields'] if field['required']],
                         ['storage', 'ram'])
        # The chips are the spellings the live rows already hold. Offering "128GB" beside the
        # "128 GB" a shop carries is how one handset ends up as two products.
        storage, ram = phones['fields'][0], phones['fields'][1]
        self.assertEqual(storage['type'], 'choice')
        self.assertIn('128 GB', storage['options'])
        self.assertIn('8 GB', ram['options'])
        # Screen, battery and camera stay text because inches, mAh and MP are not units the
        # till knows: a declared unit outside its list is dropped, so the box would print
        # nothing and the typist would carry the unit in by hand regardless.
        self.assertEqual([field['key'] for field in phones['fields'] if field['type'] == 'text'],
                         ['screen', 'battery', 'camera'])

    def test_a_laptop_chip_answers_the_words_the_rows_actually_say(self):
        laptops = self.words(self.as_lead, 'electronics')['Laptops']
        by_key = {field['key']: field for field in laptops['fields']}
        self.assertEqual(by_key['storage']['type'], 'choice')
        # Every laptop row reads "256 GB SSD" or "512 GB SSD", so the drive technology rides
        # on the chip instead of being typed after it.
        self.assertIn('256 GB SSD', by_key['storage']['options'])
        self.assertEqual(by_key['ram']['type'], 'choice')

    def test_a_cable_measures_in_a_unit_the_till_keeps(self):
        cables = self.words(self.as_lead, 'electronics')['Chargers & Cables']
        by_key = {field['key']: field for field in cables['fields']}
        self.assertEqual((by_key['cable_length']['type'], by_key['cable_length']['unit']),
                         ('measure', 'metre'))
        # Nine rows answered "USB-C" to a shelf that never asked for a plug type.
        self.assertEqual(by_key['connector']['type'], 'choice')
        self.assertIn('USB-C', by_key['connector']['options'])
        self.assertEqual(by_key['fast_charge']['type'], 'yesno')

    def test_only_a_shelf_counted_one_unit_at_a_time_offers_a_serial(self):
        # The serial switch belongs to the shelf, not to the form. A typist filing a bag of
        # seed who is offered "this product has an IMEI" learns that the box is decoration,
        # and stops reading the ones that matter.
        phones = self.words(self.as_lead, 'electronics')
        seeds = self.words(self.as_lead, 'agriculture')
        self.assertTrue(phones['Smartphones']['tracksSerials'])
        self.assertTrue(phones['Laptops']['tracksSerials'])
        self.assertFalse(seeds['Fertilizers']['tracksSerials'])
        # A phone case sits in the same vertical as a handset and is not counted one by one,
        # which is why this is a per-shelf flag rather than a per-vertical switch in the form.
        self.assertFalse(phones['Phone Cases']['tracksSerials'])

    def test_a_chip_filed_under_another_name_still_answers_the_shelf(self):
        # Every laptop row wrote its chip under ``cpu`` while the shelf asks ``processor``, so
        # a photo reader looking for the template key found nothing on a row that says it.
        from apps.products.catalog_fields import value_for_key

        self.assertEqual(value_for_key({'cpu': 'Intel Core i5'}, 'processor'), 'Intel Core i5')
        self.assertEqual(value_for_key({'processor': 'Apple M1'}, 'processor'), 'Apple M1')
        # The alias answers the shelf's question; it does not invent an answer for a row
        # that carries neither spelling.
        self.assertEqual(value_for_key({'ram': '8 GB'}, 'processor'), '')

    def test_a_word_created_tomorrow_still_asks_its_vertical_s_questions(self):
        added = self.as_lead.post('/api/v1/catalog/categories/',
                                  {'section': 'food', 'name': 'Rice', 'nameSw': 'Mchele'},
                                  format='json')
        self.assertEqual(added.status_code, 201, added.data)
        self.assertEqual(added.data['ownFields'], False)
        self.assertEqual([field['key'] for field in added.data['fields']],
                         ['pack_size', 'weight', 'unit', 'shelf_life', 'flavour'])

    def test_a_lead_writes_the_list_for_their_own_shelf(self):
        patched = self.as_lead.patch(f'/api/v1/catalog/categories/{self.oil.pk}/', {
            'fields': [
                {'key': 'volume', 'sw': 'Kiasi', 'en': 'Volume', 'required': True},
                {'key': 'brand_line', 'en': 'Brand line'},
            ],
        }, format='json')
        self.assertEqual(patched.status_code, 200, patched.data)
        self.assertTrue(patched.data['ownFields'])
        self.assertEqual([field['key'] for field in patched.data['fields']],
                         ['volume', 'brand_line'])
        self.assertEqual(
            [field['key'] for field in self.words(self.as_typist, 'food')['Cooking Oil']['fields']],
            ['volume', 'brand_line'])

    def test_clearing_the_list_falls_back_to_the_vertical(self):
        self.as_lead.patch(f'/api/v1/catalog/categories/{self.oil.pk}/',
                           {'fields': [{'key': 'only_one'}]}, format='json')
        reset = self.as_lead.patch(f'/api/v1/catalog/categories/{self.oil.pk}/',
                                   {'fields': []}, format='json')
        self.assertEqual(reset.status_code, 200, reset.data)
        self.assertFalse(reset.data['ownFields'])
        self.assertEqual([field['key'] for field in reset.data['fields']],
                         ['volume', 'pack_type', 'shelf_life'])

    def test_a_typist_cannot_decide_what_a_shelf_asks_for(self):
        # The list lands in every merchant's product form eventually, so it is a
        # publishing-shaped decision, not typing.
        refused = self.as_typist.patch(f'/api/v1/catalog/categories/{self.oil.pk}/',
                                       {'fields': [{'key': 'whatever'}]}, format='json')
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(CatalogCategory.objects.get(pk=self.oil.pk).fields, [])

    def test_a_lead_of_another_vertical_cannot_retune_this_one(self):
        grocery_only = curator('grocery-only-lead', 'food', lead=True)
        refused = self.client_for(grocery_only).patch(
            f'/api/v1/catalog/categories/{self.phone_word.pk}/',
            {'fields': [{'key': 'storage'}]}, format='json')
        self.assertEqual(refused.status_code, 403)

    def test_a_details_list_that_needs_merging_is_refused_not_quietly_cut(self):
        raw = [{'key': f'detail_{index}'} for index in range(MAX_FIELDS_PER_WORD + 4)]
        refused = self.as_lead.patch(f'/api/v1/catalog/categories/{self.oil.pk}/',
                                     {'fields': raw}, format='json')
        self.assertEqual(refused.status_code, 400)
        self.assertIn('Merge', str(refused.data['fields']))
        self.assertEqual(CatalogCategory.objects.get(pk=self.oil.pk).fields, [])

    def test_repeated_and_over_required_fields_are_settled_here_not_downstream(self):
        patched = self.as_lead.patch(f'/api/v1/catalog/categories/{self.oil.pk}/', {'fields': [
            {'key': 'volume', 'en': 'Volume', 'required': True},
            {'key': 'Volume', 'en': 'Volume again', 'required': True},
            {'key': 'pack_type', 'required': True},
            {'key': 'shelf_life', 'required': True},
            {'key': 'origin', 'required': True},
        ]}, format='json')
        self.assertEqual(patched.status_code, 200, patched.data)
        fields = patched.data['fields']
        self.assertEqual([field['key'] for field in fields],
                         ['volume', 'pack_type', 'shelf_life', 'origin'])
        # A form that demands five answers from a photo teaches people to invent them.
        self.assertEqual([field['key'] for field in fields if field['required']],
                         ['volume', 'pack_type', 'shelf_life'])

    def test_a_shape_a_lead_sets_comes_back_on_every_door_that_reads_it(self):
        # The desk types from the list this API returns. If PATCH accepted a type and the
        # read dropped it, the form would quietly revert to a plain text box and the lead
        # would keep re-saving it — which is how a feature dies without a bug report.
        patched = self.as_lead.patch(f'/api/v1/catalog/categories/{self.oil.pk}/', {'fields': [
            {'key': 'volume', 'sw': 'Kiasi', 'en': 'Volume', 'required': True,
             'type': 'measure', 'unit': 'litre'},
            {'key': 'pack_type', 'en': 'Pack', 'type': 'choice',
             'options': ['Bottle', 'Sachet', 'Can', 'Jerry can']},
            {'key': 'expiry_date', 'en': 'Best before', 'type': 'date'},
        ]}, format='json')
        self.assertEqual(patched.status_code, 200, patched.data)
        by_key = {field['key']: field for field in patched.data['fields']}
        self.assertEqual(by_key['volume']['type'], 'measure')
        self.assertEqual(by_key['volume']['unit'], 'litre')
        self.assertEqual(by_key['pack_type']['options'],
                         ['Bottle', 'Sachet', 'Can', 'Jerry can'])
        self.assertEqual(by_key['expiry_date']['type'], 'date')
        # The typist's read of the same word is the same list, not a second copy of it.
        filed = self.words(self.as_typist, 'food')['Cooking Oil']['fields']
        self.assertEqual([(f['key'], f['type']) for f in filed],
                         [('volume', 'measure'), ('pack_type', 'choice'),
                          ('expiry_date', 'date')])
        self.assertEqual(CatalogCategory.objects.get(pk=self.oil.pk).fields, filed)

    def test_a_detail_nobody_gave_a_shape_is_still_a_usable_text_box(self):
        # The current editor sends {key, sw, en, required} and nothing else. Those rows
        # must normalise to something a form can render, not to a field with no type.
        patched = self.as_lead.patch(f'/api/v1/catalog/categories/{self.oil.pk}/', {'fields': [
            {'key': 'origin', 'en': 'Origin'},
        ]}, format='json')
        self.assertEqual(patched.data['fields'],
                         [{'key': 'origin', 'sw': '', 'en': 'Origin', 'required': False,
                           'type': 'text'}])

    def test_a_shape_nobody_recognises_degrades_instead_of_losing_the_detail(self):
        # A lead typing "currency" (not offered yet) still wants that price collected. The
        # cost of an unknown type falls on the widget, never on the question itself.
        patched = self.as_lead.patch(f'/api/v1/catalog/categories/{self.oil.pk}/', {'fields': [
            {'key': 'refill', 'type': 'CURRENCY', 'options': 'Bottle, sachet, bottle',
             'unit': 'bottle', 'hint': 'x' * 300},
        ]}, format='json')
        field = patched.data['fields'][0]
        self.assertEqual(field['type'], 'text')
        self.assertNotIn('unit', field)
        # Options typed as one comma-separated string are still a list of choices, and a
        # spelling written twice is offered once.
        self.assertEqual(field['options'], ['Bottle', 'sachet'])
        self.assertEqual(len(field['hint']), 90)

    def test_an_overlong_option_list_is_cut_to_tappable_size_not_refused(self):
        # A 400 here would strand a lead mid-save over someone else's opinion of how many
        # pickers fit a phone screen, so the ceiling trims and the save goes through.
        patched = self.as_lead.patch(f'/api/v1/catalog/categories/{self.oil.pk}/', {'fields': [
            {'key': 'size', 'type': 'choice',
             'options': [f'option {index} ' + 'y' * 60 for index in range(30)]},
        ]}, format='json')
        self.assertEqual(patched.status_code, 200, patched.data)
        options = patched.data['fields'][0]['options']
        self.assertEqual(len(options), 12)
        self.assertTrue(all(len(option) <= 40 for option in options))

    def test_the_vertical_default_arrives_in_the_same_shape_as_a_lead_s_own_list(self):
        # Packs are hand-written in ``catalog_fields``. A field that skips the same
        # normalising would mean the default door and the configured door disagree.
        for word in self.words(self.as_typist, 'food').values():
            for field in word['fields']:
                self.assertIn(field['type'], FIELD_TYPES, f'{word["name"]}:{field["key"]}')
                self.assertIn(field.get('unit'), (None, *UNIT_CHOICES),
                              f'{word["name"]}:{field["key"]} declares a unit no form offers')
                for option in field.get('options', ()):
                    self.assertLessEqual(len(option), OPTION_MAX, field['key'])
                self.assertLessEqual(len(field.get('hint', '')), HINT_MAX, field['key'])

    def test_the_families_that_type_most_ask_questions_with_shapes(self):
        # The five families this platform types most, checked by what the desk is handed:
        # the answers that decide a shelf (unit, count, size, grade) must not be text boxes.
        expected = {
            ('food', 'Fresh Food'): {'unit': 'unit', 'weight': 'measure'},
            ('food', 'Beverages'): {'volume': 'measure', 'pack_count': 'number'},
            ('food', 'Water & Soft Drinks'): {'volume': 'measure', 'pack_count': 'number'},
            ('electronics', 'Smartphones'): {'network': 'choice'},
            ('electronics', 'Feature Phones'): {'sim_slots': 'number'},
            ('fashion', 'Shoes'): {'condition': 'choice'},
            ('fashion', 'Men Clothing'): {'condition': 'choice'},
            ('fashion', 'Children Clothing'): {'size': 'text'},
        }
        for (section, name), shapes in expected.items():
            fields = {field['key']: field['type'] for field in defaults_for(section, name)}
            self.assertEqual({key: fields.get(key) for key in shapes}, shapes, f'{section}/{name}')

    def test_a_lead_can_add_the_list_while_adding_the_word(self):
        added = self.as_lead.post('/api/v1/catalog/categories/', {
            'section': 'food', 'name': 'Rice', 'nameSw': 'Mchele',
            'fields': [{'key': 'weight', 'sw': 'Uzito', 'en': 'Weight', 'required': True},
                       {'key': 'grain', 'en': 'Grain'}],
        }, format='json')
        self.assertEqual(added.status_code, 201, added.data)
        self.assertTrue(added.data['ownFields'])
        self.assertEqual([field['key'] for field in added.data['fields']], ['weight', 'grain'])

    def test_an_unknown_word_id_is_refused_rather_than_editing_every_word(self):
        refused = self.as_lead.patch('/api/v1/catalog/categories/not-a-word/',
                                     {'fields': [{'key': 'volume'}]}, format='json')
        self.assertEqual(refused.status_code, 400, refused.data)
        self.assertEqual(CatalogCategory.objects.filter(name='Cooking Oil')
                         .first().fields, [])


class AnswerShapingTests(CurationApiTests):
    """A detail asked in a shape comes back stored in that shape.

    Not tidiness for its own sake: ``Product.condition`` drives a storefront filter and a
    POS badge, the unit decides how the till counts what is left, and each of those reads
    one word. A row that says "Mitumba" while its column says "used" is one product a shop
    can only find half the time — which is the same failure Day 1 fixed on the column.
    """

    def filed(self, attributes, client=None, category=None):
        response = self.create(client or self.as_typist,
                              category=str(category or self.oil.pk), attributes=attributes)
        self.assertEqual(response.status_code, 201, response.data)
        return MasterProduct.objects.get(pk=response.data['id'])

    def test_a_measure_answer_keeps_its_count_and_takes_the_till_s_unit_word(self):
        row = self.filed({'volume': '5L', 'pack_type': 'Bottle'})
        self.assertEqual(row.attributes['volume'], '5 litre')
        # An answer with no shape on its key is not touched by the measure rule.
        self.assertEqual(row.attributes['pack_type'], 'Bottle')

    def test_a_unit_answer_lands_on_the_word_the_till_counts_in(self):
        fresh = CatalogCategory.objects.get(section=self.food, name='Fresh Food')
        row = self.filed({'unit': 'Kilo', 'weight': '5 kg'}, category=fresh.pk)
        self.assertEqual(row.attributes['unit'], 'kg')
        self.assertEqual(row.attributes['weight'], '5 kg')

    def test_a_grade_typed_in_swahili_is_stored_where_the_filters_look(self):
        shoes = curator('shoe-lead', 'fashion', lead=True)
        listed = CatalogCategory.objects.get(section__key='fashion', name='Shoes')
        row = self.filed({'size': '42', 'condition': 'Mitumba'},
                        client=self.client_for(shoes), category=listed.pk)
        self.assertEqual(row.attributes['condition'], 'used')
        self.assertEqual(row.attributes['size'], '42')

    def test_a_count_stated_in_words_becomes_the_number_the_form_wants(self):
        feature = CatalogCategory.objects.get(section=self.electronics, name='Feature Phones')
        row = self.filed({'sim_slots': 'Dual', 'network': '4G LTE'},
                        client=self.as_lead, category=feature.pk)
        self.assertEqual(row.attributes['sim_slots'], '2')
        # ``network`` is a picker, not a translation: "4G LTE" is nobody's listed word, so
        # it survives as the typist read it rather than being cut to something the box
        # never printed.
        self.assertEqual(row.attributes['network'], '4G LTE')

    def test_a_date_and_a_yes_no_answer_take_the_shape_the_lead_asked_for(self):
        self.as_lead.patch(f'/api/v1/catalog/categories/{self.oil.pk}/', {'fields': [
            {'key': 'volume', 'en': 'Volume'},
            {'key': 'stocked_from', 'en': 'Arrival date', 'type': 'date'},
            {'key': 'organic', 'en': 'Organic', 'type': 'yesno'},
        ]}, format='json')
        row = self.filed({'stocked_from': '12/06/2026', 'organic': 'Ndiyo'})
        self.assertEqual(row.attributes['stocked_from'], '2026-06-12')
        self.assertEqual(row.attributes['organic'], 'yes')

    def test_an_answer_the_shape_cannot_read_is_kept_rather_than_refused(self):
        # A typist told their own carton is invalid types what the form wants instead of
        # what is on the box, and the shelf then holds a confident wrong number.
        fresh = CatalogCategory.objects.get(section=self.food, name='Fresh Food')
        row = self.filed({'unit': 'Kikapu', 'weight': 'about a kilo'}, category=fresh.pk)
        self.assertEqual(row.attributes['unit'], 'Kikapu')
        self.assertEqual(row.attributes['weight'], 'about a kilo')

    def test_a_detail_the_shelf_never_asked_about_is_left_exactly_as_typed(self):
        row = self.filed({'volume': '5L', 'origin': 'Tanzania', 'batch': '7'})
        self.assertEqual(row.attributes['origin'], 'Tanzania')
        self.assertEqual(row.attributes['batch'], '7')

    def test_an_edit_that_leaves_the_shelf_pick_alone_is_shaped_too(self):
        row = self.filed({'volume': '5L'})
        edit = self.as_typist.patch(f'/api/v1/catalog/master-products/{row.pk}/',
                                    {'attributes': {'volume': '1.5 l'}}, format='json')
        self.assertEqual(edit.status_code, 200, edit.data)
        self.assertEqual(edit.data['attributes']['volume'], '1.5 litre')

    def test_an_edit_about_something_else_keeps_the_answers_already_filed(self):
        # A rename is the most common edit a typist makes, and the form never resends the
        # details it did not open. Shaping an answer that was not in the request hands back
        # an empty dict, which writes a whole shelf's answers off the row.
        row = self.filed({'volume': '5L'})
        edit = self.as_typist.patch(f'/api/v1/catalog/master-products/{row.pk}/',
                                    {'name': 'Sunco Cooking Oil 5L Twin'}, format='json')
        self.assertEqual(edit.status_code, 200, edit.data)
        self.assertEqual(edit.data['attributes'], {'volume': '5 litre'})

    def test_an_empty_detail_list_sent_on_purpose_stays_empty(self):
        # The desk clears a shelf's details by sending {} — an absent key means "leave them",
        # an empty one means "there are none", and the two cannot be collapsed.
        row = self.filed({'volume': '5L'})
        edit = self.as_typist.patch(f'/api/v1/catalog/master-products/{row.pk}/',
                                    {'attributes': {}}, format='json')
        self.assertEqual(edit.status_code, 200, edit.data)
        self.assertEqual(edit.data['attributes'], {})


class DuplicateProbeTests(CurationApiTests):
    """The desk asks the duplicate guard itself, so a warning cannot promise more than a filing.

    Identity is brand and name folded, decided in :mod:`apps.products.services`. Copying that
    rule into the app is what would let a form stay green and the POST still refuse — the same
    two-implementations failure the shelf shapes ran into one layer away.
    """

    url = '/api/v1/catalog/master-products/clash/'

    def test_a_name_already_filed_is_reported_while_the_form_is_still_open(self):
        self.create(self.as_typist, name='Sunco 5L')
        # Spacing and case are the typist's, not the product's: "sunco  5l" is the row they
        # are about to duplicate, so the folded spelling is what has to answer.
        probe = self.as_lead.get(self.url, {'name': 'sunco  5l', 'brand': 'SUNCO'})
        self.assertEqual(probe.status_code, 200, probe.data)
        clash = probe.data['name']
        self.assertEqual(clash['reason'], 'name')
        self.assertEqual(clash['reviewStatus'], 'pending')
        self.assertIn('Sunco 5L', clash['rowName'])
        self.assertIsNone(probe.data['barcode'])

    def test_a_product_nobody_holds_gets_an_empty_answer(self):
        probe = self.as_typist.get(self.url, {'name': 'Fresh Mango Nectar 1L', 'brand': 'Fresh',
                                              'barcode': '6190000000111'})
        self.assertEqual(probe.status_code, 200, probe.data)
        self.assertEqual(probe.data, {'name': None, 'barcode': None})

    def test_a_shared_code_is_reported_apart_from_a_shared_name(self):
        self.create(self.as_typist, name='Sunco 5L', barcode='6001234567890')
        probe = self.as_typist.get(self.url, {'name': 'Lindo Gold 5L', 'brand': 'Lindo',
                                              'barcode': '6001234567890'})
        self.assertEqual(probe.status_code, 200, probe.data)
        # A code on another row and a name on another row are different mistakes: one is the
        # same product typed twice, the other is two products sharing one label.
        self.assertIsNone(probe.data['name'])
        self.assertEqual(probe.data['barcode']['reason'], 'barcode')

    def test_the_row_being_edited_is_never_its_own_duplicate(self):
        created = self.create(self.as_typist, name='Sunco 5L').data['id']
        probe = self.as_typist.get(self.url, {'name': 'Sunco 5L', 'brand': 'Sunco',
                                              'exclude': created})
        self.assertEqual(probe.status_code, 200, probe.data)
        self.assertIsNone(probe.data['name'])

    def test_a_row_a_lead_turned_down_does_not_hold_the_name(self):
        created = self.create(self.as_typist, name='Sunco 5L').data['id']
        self.as_lead.post(f'/api/v1/catalog/master-products/{created}/reject/')
        probe = self.as_typist.get(self.url, {'name': 'Sunco 5L', 'brand': 'Sunco'})
        self.assertIsNone(probe.data['name'])

    def test_a_switched_off_row_still_holds_the_name(self):
        # The guard and the probe must agree: a retired row blocks a second filing, so it has
        # to warn about it too, or the desk says "clear" and the POST says otherwise.
        created = self.create(self.as_typist, name='Sunco 5L').data['id']
        url = f'/api/v1/catalog/master-products/{created}/'
        self.as_lead.post(f'{url}publish/')
        self.as_typist.delete(url)
        probe = self.as_typist.get(self.url, {'name': 'Sunco 5L', 'brand': 'Sunco'})
        self.assertIsNotNone(probe.data['name'])

    def test_an_unreadable_exclude_answers_like_no_exclude_at_all(self):
        self.create(self.as_typist, name='Sunco 5L')
        probe = self.as_typist.get(self.url, {'name': 'Sunco 5L', 'brand': 'Sunco',
                                              'exclude': 'not-a-uuid'})
        self.assertEqual(probe.status_code, 200, probe.data)
        self.assertIsNotNone(probe.data['name'])

    def test_a_merchant_cannot_ask_the_probe(self):
        response = self.client_for(self.merchant).get(self.url, {'name': 'Sunco 5L'})
        self.assertEqual(response.status_code, 403)


class AiDraftTests(CurationApiTests):
    """The merchant camera scan, aimed at the shared catalogue.

    The seam under every test here is ``extract_catalog_products``: the upstream model
    is not what this surface is responsible for, but everything decided from its answer
    is — which shelf a product lands on, which details survive, and the record the read
    leaves behind so a row can be priced as a photographed one. A photo still files no
    product: only the typist's own POST does that.
    """

    url = '/api/v1/catalog/ai-draft/'

    def draft(self, client, answers, **body):
        with patch('api.v1.views.products.extract_catalog_products', return_value=answers):
            return client.post(self.url, {'image': 'data:image/jpeg;base64,AAAA', **body},
                               format='json')

    def oil_answer(self, **extra):
        return {
            'name': 'Sunco Cooking Oil 5L', 'brand': 'Sunco', 'barcode': '6001234567890',
            'warranty': '', 'category': 'Cooking Oil',
            'attributes': {'volume': '5L', 'pack_type': 'Bottle'},
            **extra,
        }

    def test_only_the_typing_team_reaches_the_photo_path(self):
        for client, expected in ((self.client_for(self.merchant), (403,)),
                                 (self.client_for(self.admin), (403,)),
                                 (APIClient(), (401, 403))):
            response = client.post(self.url, {'image': 'data:image/jpeg;base64,AAAA'},
                                   format='json')
            self.assertIn(response.status_code, expected, response.data)

    def test_a_photo_is_refused_before_the_model_is_paid_for(self):
        missing = self.as_typist.post(self.url, {}, format='json')
        self.assertEqual(missing.status_code, 400)
        self.assertIn('image', missing.data)
        # Past Django's own 2.5 MB body limit the framework answers instead of the view,
        # so the ceiling has to sit under it for this message to be the one people see.
        huge = self.as_typist.post(self.url, {'image': 'x' * (MAX_DRAFT_IMAGE_CHARS + 1)},
                                   format='json')
        self.assertEqual(huge.status_code, 400)
        self.assertIn('too large', str(huge.data['image']))

    def test_a_photo_cannot_be_filed_into_someone_elses_vertical(self):
        response = self.draft(self.as_typist, [], section='electronics')
        self.assertEqual(response.status_code, 403)

    def test_a_curator_with_no_shelf_words_is_told_why(self):
        # Without this the typist sees a spinner, then an empty list, and assumes the
        # camera failed.
        drifting = curator('drifting-typist')
        response = self.draft(self.client_for(drifting), [])
        self.assertEqual(response.status_code, 400)
        self.assertIn('catalogue lead', str(response.data['section']))

    def test_the_prompt_is_built_from_the_callers_own_shelves_and_their_details(self):
        seen = {}

        def fake(image, words):
            seen['image'] = image
            seen['words'] = words
            return []

        with patch('api.v1.views.products.extract_catalog_products', fake):
            response = self.as_typist.post(self.url, {'image': 'data:image/jpeg;base64,AAAA',
                                                      'section': 'food'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(seen['image'], 'data:image/jpeg;base64,AAAA')
        self.assertNotIn('Smartphones', {word['name'] for word in seen['words']})
        oil = next(word for word in seen['words'] if word['name'] == 'Cooking Oil')
        self.assertEqual(oil['sw'], 'Mafuta ya Kupikia')
        self.assertEqual([field['key'] for field in oil['fields']],
                         ['volume', 'pack_type', 'shelf_life'])

    def test_the_reader_is_asked_for_each_answer_in_its_shape(self):
        # A bare key lets the model answer "five litres" for a shelf whose shops read "5L";
        # the shape is the only thing that makes the two agree before a typist has to fix it.
        from apps.core.assistant import _catalog_words_hint

        hint = _catalog_words_hint(prompt_words(offered_words(self.lead)))
        self.assertIn('volume (number with its unit, e.g. 5 litre', hint)
        self.assertIn('network [2G|3G|4G|5G]', hint)
        self.assertIn('sim_slots (number only; 1 or 2', hint)
        # A shelf that has already decided the words gets them, not an example: the reader
        # returns "128 GB" instead of "128GB" and lands on the chip the typist would tap.
        self.assertIn('storage [32 GB|64 GB|128 GB|256 GB|512 GB|1 TB]', hint)
        # A plain text detail costs nothing: this block repeats for every shelf in the
        # vertical on every photo, and a paid call is not the place to pad it out.
        self.assertIn('origin, shelf_life', hint)
        self.assertNotIn('origin (', hint)

    def test_a_weight_is_never_asked_for_in_litres(self):
        # The declared unit has to reach the prompt, or the shape instruction actively asks
        # for a wrong answer on the shelf that most needs a true one.
        from apps.core.assistant import _catalog_words_hint

        oil = {'name': 'Cooking Oil', 'sw': 'Mafuta ya Kupikia', 'fields': [
            {'key': 'weight', 'type': 'measure', 'unit': 'kg'},
            {'key': 'volume', 'type': 'measure'},
            {'key': 'pack_count', 'type': 'number'},
        ]}
        hint = _catalog_words_hint([oil])
        self.assertIn('weight (number with its unit, e.g. 5 kg)', hint)
        self.assertIn('volume (number with the unit printed on it)', hint)
        self.assertIn('pack_count (number only)', hint)

    def test_a_shelf_of_sixteen_details_is_not_photographed_against_ten(self):
        # The desk lets a lead list sixteen and the prompt used to ask for ten, so six
        # blanks came back on every single photo of that shelf.
        self.as_lead.patch(f'/api/v1/catalog/categories/{self.oil.pk}/', {'fields': [
            {'key': f'detail_{index}'} for index in range(MAX_FIELDS_PER_WORD)
        ]}, format='json')
        seen = {}

        def fake(image, words):
            seen['words'] = words
            return []

        from apps.core.assistant import MAX_CATALOG_FIELDS_PER_WORD, _catalog_words_hint
        self.assertEqual(MAX_CATALOG_FIELDS_PER_WORD, MAX_FIELDS_PER_WORD)
        oil = next(word for word in prompt_words(offered_words(self.lead, 'food'))
                   if word['name'] == 'Cooking Oil')
        self.assertEqual(len(oil['fields']), MAX_FIELDS_PER_WORD)
        self.assertIn('detail_15', _catalog_words_hint([oil]))
        with patch('api.v1.views.products.extract_catalog_products', fake):
            self.as_typist.post(self.url, {'image': 'data:image/jpeg;base64,AAAA',
                                           'section': 'food'}, format='json')
        filed = next(word for word in seen['words'] if word['name'] == 'Cooking Oil')
        self.assertEqual([field['key'] for field in filed['fields']][-1], 'detail_15')

    def test_a_read_row_lands_on_the_listed_shelf_with_its_details_filled(self):
        answer = self.oil_answer(attributes={
            'volume': '5L', 'pack_type': 'Bottle', 'origin': 'Tanzania',
            'expiryDate': '12 months', 'spicy': '',
        })
        response = self.draft(self.as_typist, [answer], section='food')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['readNothing'], False)
        draft = response.data['drafts'][0]
        self.assertEqual(draft['name'], 'Sunco Cooking Oil 5L')
        self.assertEqual(draft['categoryId'], str(self.oil.pk))
        self.assertEqual(draft['categoryName'], 'Cooking Oil')
        self.assertEqual(draft['sectionKey'], 'food')
        self.assertEqual({field['key']: field['value'] for field in draft['fields']},
                         {'volume': '5L', 'pack_type': 'Bottle', 'shelf_life': '12 months'})
        # Read but not asked for: kept where a typist can file it, not thrown away.
        self.assertEqual(draft['other'], {'origin': 'Tanzania'})
        self.assertEqual(draft['missing'], [])
        self.assertEqual(draft['unplacedCategory'], '')
        self.assertFalse(draft['requiresImei'])
        self.assertIsNone(draft['already'])

    def test_a_required_detail_the_pack_does_not_show_is_flagged_not_invented(self):
        answer = self.oil_answer(attributes={'pack_type': 'Bottle'})
        draft = self.draft(self.as_typist, [answer], section='food').data['drafts'][0]
        self.assertEqual(draft['missing'], ['volume'])
        self.assertEqual([field['value'] for field in draft['fields'] if field['key'] == 'volume'], [''])

    def test_a_swahili_only_answer_still_finds_its_shelf(self):
        # The prompt shows both spellings because that is what a local carton prints.
        answer = self.oil_answer(category='Mafuta ya Kupikia')
        draft = self.draft(self.as_typist, [answer], section='food').data['drafts'][0]
        self.assertEqual(draft['categoryId'], str(self.oil.pk))

    def test_a_category_that_matches_no_listed_shelf_is_left_for_a_human(self):
        answer = self.oil_answer(category='Power Tools', attributes={'volume': '5L'})
        draft = self.draft(self.as_typist, [answer], section='food').data['drafts'][0]
        self.assertEqual(draft['categoryId'], '')
        self.assertEqual(draft['unplacedCategory'], 'Power Tools')
        # No shelf, so no template: nothing is silently dropped, and nothing is claimed.
        self.assertEqual(draft['fields'], [])
        self.assertEqual(draft['other'], {'volume': '5L'})

    def test_an_ambiguous_shelf_is_not_guessed(self):
        # "Food" is a substring of two listed words here, so picking one would be a coin
        # toss that files a product in the wrong aisle of every shop.
        answer = self.oil_answer(category='Food')
        draft = self.draft(self.as_typist, [answer], section='food').data['drafts'][0]
        self.assertEqual(draft['categoryId'], '')
        self.assertEqual(draft['unplacedCategory'], 'Food')

    def test_a_handset_is_offered_as_a_unit_tracked_row(self):
        answer = {'name': 'Tecno Spark 20', 'brand': 'Tecno', 'barcode': '', 'warranty': '',
                  'category': 'Smartphones',
                  'attributes': {'storage': '128GB', 'ram': '4GB', 'screen': '6.6 inches'}}
        response = self.draft(self.client_for(self.gadget_typist), [answer], section='electronics')
        self.assertEqual(response.status_code, 200, response.data)
        draft = response.data['drafts'][0]
        self.assertEqual(draft['categoryId'], str(self.phone_word.pk))
        self.assertTrue(draft['requiresImei'])
        self.assertEqual({field['key']: field['value'] for field in draft['fields']},
                         {'storage': '128GB', 'ram': '4GB', 'screen': '6.6 inches',
                          'battery': '', 'camera': '', 'network': '', 'condition': ''})
        self.assertEqual(draft['missing'], [])

    def test_a_shelf_of_products_all_arrive_as_drafts(self):
        answers = [self.oil_answer(name=f'Sunco Oil {size}', barcode='')
                   for size in ('1L', '2L', '5L')]
        response = self.draft(self.as_typist, answers, section='food')
        self.assertEqual([draft['name'] for draft in response.data['drafts']],
                         ['Sunco Oil 1L', 'Sunco Oil 2L', 'Sunco Oil 5L'])

    def test_a_photo_the_catalogue_already_holds_is_warned_about_before_a_submit_is_spent(self):
        existing = catalog('Sunco Cooking Oil 5L', brand='Sunco', niche='food',
                           category='Cooking Oil', section=self.food)
        draft = self.draft(self.as_typist, [self.oil_answer()], section='food').data['drafts'][0]
        self.assertEqual(draft['already']['reason'], 'name')
        self.assertEqual(draft['already']['rowId'], str(existing.pk))

        self.create(self.as_typist, name='Other Brand 5L', brand='Other',
                    barcode='6001234567890')
        clash = self.draft(self.as_typist, [self.oil_answer(name='Totally New Name')],
                           section='food').data['drafts'][0]
        self.assertEqual(clash['already']['reason'], 'barcode')

    def test_a_photo_writes_nothing_and_spends_no_daily_writes(self):
        before_rows = MasterProduct.objects.count()
        before_edits = CatalogEdit.objects.count()
        before_left = writes_left_today(self.typist)
        response = self.draft(self.as_typist, [self.oil_answer()], section='food')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(MasterProduct.objects.count(), before_rows)
        self.assertEqual(CatalogEdit.objects.count(), before_edits)
        self.assertEqual(writes_left_today(self.typist), before_left)

    def test_the_desk_can_file_the_draft_it_was_shown(self):
        # The point of returning ``categoryId``: a draft goes through the same POST as
        # typing, so the review queue and the cap still decide what reaches merchants.
        draft = self.draft(self.as_typist, [self.oil_answer()], section='food').data['drafts'][0]
        response = self.create(self.as_typist, name=draft['name'], brand=draft['brand'],
                               barcode=draft['barcode'], category=draft['categoryId'],
                               attributes={field['key']: field['value'] for field in draft['fields']})
        self.assertEqual(response.status_code, 201, response.data)
        row = MasterProduct.objects.get(pk=response.data['id'])
        self.assertEqual(row.review_status, 'pending')
        self.assertFalse(row.is_active)
        # ``volume`` is a measure on this shelf, so the answer is stored with the unit
        # spelled the way the till spells it: "5L", "5 l" and "5 litres" from three
        # typists become one fact the shop can group by. Nothing is dropped or refused.
        self.assertEqual(row.attributes, {'volume': '5 litre', 'pack_type': 'Bottle'})

    def test_a_photo_read_leaves_a_record_so_the_row_is_priced_as_one(self):
        # The payout halves a row's value when it matches a draft this endpoint handed out,
        # so a read that recorded nothing would pay the typing rate for work the platform has
        # already paid a model to do.
        answer = self.oil_answer()
        self.draft(self.as_typist, [answer], section='food')
        self.assertEqual(CatalogAiDraft.objects.filter(filer=str(self.typist.pk)).count(), 1)
        filed = self.create(self.as_typist, name=answer['name'], brand=answer['brand'])
        self.assertEqual(filed.status_code, 201, filed.data)
        self.assertTrue(MasterProduct.objects.get(pk=filed.data['id']).filed_via_ai)

    def test_an_upstream_failure_is_passed_through_as_the_real_status(self):
        with patch('api.v1.views.products.extract_catalog_products',
                   side_effect=AssistantError('The image service did not answer.', 503)):
            response = self.as_typist.post(self.url, {'image': 'data:image/jpeg;base64,AAAA'},
                                           format='json')
        self.assertEqual(response.status_code, 503)
        self.assertIn('did not answer', response.data['detail'])

    def test_the_photo_path_has_its_own_ceiling(self):
        # Twelve paid calls a minute: a stuck capture button must not spend a week of
        # budget, and the ceiling is separate from the write cap because a draft is free.
        body = {'image': 'data:image/jpeg;base64,AAAA', 'section': 'food'}
        with patch('api.v1.views.products.extract_catalog_products', return_value=[]):
            codes = [self.as_typist.post(self.url, body, format='json').status_code
                     for _ in range(13)]
        self.assertEqual(codes[:12], [200] * 12)
        self.assertEqual(codes[12], 429)


class FiledAttributesTests(CurationApiTests):
    """One row's details become a thousand shops' product forms, so they are bounded.

    ``attributes`` is copied verbatim when a merchant taps a catalogue row in, which
    makes a free-text key here a permanent label in every shop that uses it.
    """

    def test_details_are_trimmed_to_bounded_scalar_pairs(self):
        response = self.create(self.as_typist, attributes={
            'Internal  Storage': '  64   GB  ', 'ram': '   ', 'note': {'nested': 1},
            'dual_sim': True, 'long': 'x' * 300,
            **{f'extra_{index}': str(index) for index in range(30)},
        })
        self.assertEqual(response.status_code, 201, response.data)
        stored = MasterProduct.objects.get(pk=response.data['id']).attributes
        self.assertEqual(stored['Internal Storage'], '64 GB')
        self.assertNotIn('ram', stored)
        self.assertNotIn('note', stored)
        self.assertNotIn('dual_sim', stored)
        self.assertEqual(len(stored['long']), 200)
        self.assertEqual(len(stored), MAX_ATTR_KEYS)

    def test_a_detail_spelled_two_ways_keeps_the_first_answer(self):
        response = self.create(self.as_typist, attributes={'ram': '4GB', 'RAM': '8GB'})
        self.assertEqual(MasterProduct.objects.get(pk=response.data['id']).attributes,
                         {'ram': '4GB'})

    def test_details_must_be_pairs(self):
        refused = self.create(self.as_typist, attributes=['volume', '5L'])
        self.assertEqual(refused.status_code, 400)
        self.assertIn('attributes', refused.data)


class CatalogAskStateTests(CurationApiTests):
    """A shop's ask has a state, so the desk can finish one and the shop can hear about it.

    The queue is grouped by the thing to file rather than by the shout, because four shops carrying
    the same unfiled 20L is one decision — and a refusal that reaches nobody is worse than never
    asking, since the rep keeps stocking a size the platform has said it will not file.
    """

    def setUp(self):
        super().setUp()
        self.health = CatalogSection.objects.get(key='health')
        self.health_lead = curator('pharmacy-lead', 'health', lead=True)
        self.row = catalog('Ndoo litro 20', brand='Dawid', category='Basins', section=self.food,
                           size_options=[{'value': '20L', 'barcode': ''}])
        self.duka, self.duka_branch, self.duka_owner = make_shop('Duka la Ndoo')
        self.rival, _, self.rival_owner = make_shop('Duka Pili')
        self.as_health_lead = self.client_for(self.health_lead)

    def resolve(self, client, ask_ids, decision, note=''):
        return client.post('/api/v1/catalog/asks/resolve/', {
            'askIds': ask_ids, 'decision': decision, 'note': note}, format='json')

    def test_the_queue_lists_one_line_per_size_to_file_not_per_shout(self):
        # "60L" from one shop and "lita 60" from another are the same size, spelled twice. Two lines
        # would send a curator to file 60L twice, which is the mistake the shelf keys already closed.
        asked(self.row, self.duka, '60L')
        asked(self.row, self.rival, 'lita 60')
        response = self.as_lead.get('/api/v1/catalog/asks/')
        self.assertEqual(response.status_code, 200)
        lines = [line for line in response.data['asks'] if line['rowId'] == str(self.row.pk)]
        self.assertEqual(len(lines), 1)
        self.assertEqual([lines[0]['value'], lines[0]['shops'], len(lines[0]['askIds'])],
                         ['60L', 2, 2])

    def test_the_panel_and_the_queue_count_the_same_lines(self):
        asked(self.row, self.duka, '60L')
        asked(self.row, self.duka, 'lita 90')
        asked(catalog('Spark 20', brand='Tecno', category='Smartphones', section=self.electronics),
              self.rival, 'Blue', kind='colour')
        by_key = {line['key']: line for line in self.as_lead.get(
            '/api/v1/catalog/sections/').data['sections']}
        queue = self.as_lead.get('/api/v1/catalog/asks/').data['asks']
        self.assertEqual([by_key['food']['asksOpen'], by_key['electronics']['asksOpen']], [2, 1])
        self.assertEqual(len(queue), 3, 'a lead who opens the lane finds a different list than the '
                                        'number on it promised')

    def test_a_curator_who_is_not_a_lead_cannot_open_the_ask_queue(self):
        asked(self.row, self.duka, '60L')
        self.assertEqual(self.client_for(self.typist).get(
            '/api/v1/catalog/asks/').status_code, 403)
        self.assertEqual(self.resolve(self.client_for(self.typist), ['x'], 'answered').status_code,
                         403)

    def test_a_lead_closes_an_ask_only_in_a_vertical_they_lead(self):
        # Answering is what every asking shop is then told, so it is filing in the lane — and a lead
        # reads another team's queue to judge it without taking over their answers.
        other = catalog('Paracetamol 500mg', brand='Samau', category='Tablets', section=self.health)
        request = asked(other, self.duka, 'Blister of 10')
        refused = self.resolve(self.as_lead, [str(request.pk)], 'answered', note='Filed.')
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(CatalogEdit.objects.get(pk=request.pk).status, 'open')
        # The pharmacy lead, who does own that lane, closes the same line.
        other.size_options = [{'value': 'Blister of 10', 'barcode': ''}]
        other.save()
        self.assertEqual(self.resolve(self.as_health_lead, [str(request.pk)], 'answered',
                                      note='Filed as a 10-tablet blister.').status_code, 200)

    def test_answering_closes_the_line_and_keeps_the_shops_own_words(self):
        # The ask is the only record of what merchants wanted and how they spelled it; the answer is a
        # state beside it. Overwriting the request with the answer would destroy the evidence the next
        # filing decision is made from.
        first = asked(self.row, self.duka, 'lita 60')
        second = asked(self.row, self.rival, '60L')
        self.row.size_options = [{'value': '60L', 'barcode': ''}]
        self.row.save()
        response = self.resolve(self.as_lead, [str(first.pk), str(second.pk)], 'answered',
                                note='Filed as 60L on the Ndoo row.')
        self.assertEqual(response.status_code, 200, response.data)
        both = list(CatalogEdit.objects.filter(pk__in=[first.pk, second.pk]))
        self.assertEqual([ask.status for ask in both], ['answered', 'answered'])
        self.assertEqual({ask.resolved_by for ask in both}, {self.lead.email})
        self.assertTrue(all(ask.resolved_at for ask in both))
        # Each shop keeps its own spelling in the ledger: the answer is a state, not a rewrite.
        self.assertEqual({ask.after['value'] for ask in both}, {'lita 60', '60L'})
        self.assertEqual(self.as_lead.get('/api/v1/catalog/asks/').data['asks'], [])
        answered = self.as_lead.get('/api/v1/catalog/asks/?status=answered').data['asks']
        self.assertEqual(len(answered), 1)
        self.assertEqual(answered[0]['status'], 'answered')
        self.assertEqual(answered[0]['note'], 'Filed as 60L on the Ndoo row.')

    def test_answering_a_line_twice_does_not_write_a_second_answer(self):
        request = asked(self.row, self.duka, '60L')
        self.row.size_options.append({'value': '60L', 'barcode': ''})
        self.row.save()
        self.resolve(self.as_lead, [str(request.pk)], 'answered', note='Filed as 60L.')
        again = self.resolve(self.as_lead, [str(request.pk)], 'refused', note='We changed our mind.')
        self.assertEqual(again.status_code, 400, again.data)
        fresh = CatalogEdit.objects.get(pk=request.pk)
        self.assertEqual([fresh.status, fresh.resolved_by, fresh.resolution_note],
                         ['answered', self.lead.email, 'Filed as 60L.'])

    def test_answering_an_ask_the_catalogue_still_does_not_offer_is_refused(self):
        # Marking a question answered while no row carries the size tells two shops a thing that is not
        # true, and they find out at the till. The filing is the answer; this door only records it.
        request = asked(self.row, self.duka, '60L')
        refused = self.resolve(self.as_lead, [str(request.pk)], 'answered', note='Done.')
        self.assertEqual(refused.status_code, 400, refused.data)
        self.assertIn('Nothing in the catalogue files these yet', str(refused.data))
        # The sentence names the door for the kind asked, so a lead is told where the word belongs.
        self.assertIn('File the size on the row first', str(refused.data))
        self.assertEqual(CatalogEdit.objects.get(pk=request.pk).status, 'open')

    def test_a_refusal_without_a_reason_is_refused(self):
        request = asked(self.row, self.duka, '60L')
        refused = self.resolve(self.as_lead, [str(request.pk)], 'refused')
        self.assertEqual(refused.status_code, 400, refused.data)
        self.assertIn('note', refused.data)
        self.assertEqual(CatalogEdit.objects.get(pk=request.pk).status, 'open')

    def test_a_refusal_travels_back_to_the_shop_that_taps_the_chip_again(self):
        # The rep restocking the size is the only person left who can be told the platform said no,
        # and a tap that stays silent reads as "the lead has not got to it yet".
        request = asked(self.row, self.duka, '60L')
        note = 'Bulk buckets only reach this town by lorry, so we will not file 60L.'
        self.resolve(self.as_lead, [str(request.pk)], 'refused', note=note)
        product = bulk_tap_to_add_products(
            self.duka, self.duka_owner, self.duka_branch,
            [{'master_product': self.row, 'variant': {'size': '60L'}, 'quantity': 1}])[0]
        reply = product.tap_requested[0]
        self.assertEqual([reply['value'], reply['state']], ['60L', 'refused'])
        self.assertEqual(reply['note'], note)
        self.assertEqual(CatalogEdit.objects.filter(action='requested').count(), 1,
                         'a refused ask must not be re-filed as a fresh shout')

    def test_the_ledger_says_which_ask_is_still_waiting(self):
        # The queue gives a curator the count, the feed gives them the story, and both read the same
        # rows: without the state here, an unanswered question and one a colleague closed last week
        # arrive as the same line and the desk gets worked twice or not at all.
        request = asked(self.row, self.duka, '60L', user=self.typist)
        feed = self.as_lead.get('/api/v1/catalog/edits/?days=90').data['edits']
        entry = next(line for line in feed if line['id'] == str(request.pk))
        self.assertEqual([entry['status'], entry['resolvedBy'], entry['resolutionNote']],
                         ['open', '', ''])
        self.assertFalse(entry['resolvedAt'])
        self.resolve(self.as_lead, [str(request.pk)], 'refused', note='Only 20L ships by bus.')
        entry = next(line for line in self.as_lead.get('/api/v1/catalog/edits/?days=90').data['edits']
                     if line['id'] == str(request.pk))
        self.assertEqual([entry['status'], entry['resolutionNote'], entry['resolvedBy']],
                         ['refused', 'Only 20L ships by bus.', self.lead.email])
        self.assertTrue(entry['resolvedAt'])

    def test_a_second_shop_asking_a_refused_size_stands_on_its_own_line(self):
        # A refusal belongs to the shop that was told it. Merged with the next shop's identical
        # request, the desk would read one answered line and never file the size for the shop still
        # waiting — and the waiting shop would inherit another trade's "no".
        first = asked(self.row, self.duka, '60L')
        self.resolve(self.as_lead, [str(first.pk)], 'refused', note='No bulk buckets upcountry.')
        second = asked(self.row, self.rival, '60L')
        waiting = self.as_lead.get('/api/v1/catalog/asks/').data['asks']
        self.assertEqual([line['status'] for line in waiting], ['open'])
        self.assertEqual(waiting[0]['askIds'], [str(second.pk)])
        self.assertEqual(waiting[0]['note'], '')
        every = self.as_lead.get('/api/v1/catalog/asks/?status=all').data['asks']
        self.assertEqual(sorted(line['status'] for line in every), ['open', 'refused'])

    def test_an_answered_size_stops_the_shop_asking_at_all(self):
        # Once the row carries the size the chip is listed, so the tap files no ask and needs no
        # answer: the queue empties from the shop's side as well as the desk's.
        request = asked(self.row, self.duka, '60L')
        self.row.size_options = [{'value': '60L', 'barcode': ''}]
        self.row.save()
        self.resolve(self.as_lead, [str(request.pk)], 'answered', note='Filed as 60L.')
        product = bulk_tap_to_add_products(
            self.duka, self.duka_owner, self.duka_branch,
            [{'master_product': self.row, 'variant': {'size': '60L'}, 'quantity': 1}])[0]
        self.assertEqual(product.tap_requested, [])

    def mine(self, user):
        return self.client_for(user).get('/api/v1/catalog/asks/mine/').data['asks']

    def test_a_shop_reads_a_refusal_without_tapping_the_chip_again(self):
        # The tap reply tells only the rep who happens to tap that size again, so a shop that asked,
        # was refused and moved on never hears. Read from the shop's own side, the lead's sentence
        # arrives verbatim: a paraphrase at the till would be a second claim to keep true.
        request = asked(self.row, self.duka, 'lita 60')
        note = 'Bulk buckets only reach this town by lorry, so we will not file 60L.'
        self.resolve(self.as_lead, [str(request.pk)], 'refused', note=note)
        line, = self.mine(self.duka_owner)
        self.assertEqual([line['value'], line['status'], line['note']], ['lita 60', 'refused', note])
        self.assertEqual([line['rowId'], line['kind'], line['shopIds']],
                         [str(self.row.pk), 'size', [str(self.duka.pk)]])
        self.assertTrue(line['resolvedAt'])

    def test_a_shop_reads_its_own_lines_and_not_a_rivals(self):
        # Two trades can want one size and get different answers. Shown another shop's "no", this rep
        # stops asking for a size the platform would file for them in a day.
        asked(self.row, self.duka, '60L')
        theirs = asked(self.row, self.rival, '60L')
        self.resolve(self.as_lead, [str(theirs.pk)], 'refused', note='No bulk buckets upcountry.')
        lines = self.mine(self.duka_owner)
        self.assertEqual([line['status'] for line in lines], ['open'])
        self.assertEqual(lines[0]['shopIds'], [str(self.duka.pk)])
        refused = self.mine(self.rival_owner)
        self.assertEqual([line['status'] for line in refused], ['refused'])
        self.assertEqual(refused[0]['shopIds'], [str(self.rival.pk)])

    def test_one_shop_spelling_one_size_twice_is_still_one_line(self):
        # Both doors read one grouping, and this is the test that says so: a shop counting its own asks
        # a second way would see two questions where the lead has one decision, then wait for an
        # answer that already came.
        asked(self.row, self.duka, '60L')
        asked(self.row, self.duka, 'lita 60')
        self.assertEqual(len(self.mine(self.duka_owner)), 1)
        line = self.mine(self.duka_owner)[0]
        # Both spellings come back, because the shop's shelf carries both chips and marking one of
        # them as declined means marking the size — not one way of typing it.
        self.assertEqual([line['value'], sorted(line['spellings'])], ['60L', ['60L', 'lita 60']])

    def test_a_shop_that_never_asked_and_a_stranger_get_nothing(self):
        # Nothing to forge and nothing to leak: the shops come from the caller's own live membership,
        # so a rep of a duka that never tapped sees an empty list rather than the town's queue.
        asked(self.row, self.duka, '60L')
        _, _, outsider = make_shop('Duka la Tatu')
        self.assertEqual(self.mine(outsider), [])
        self.assertEqual(self.mine(self.duka_owner)[0]['status'], 'open')
        self.assertEqual(APIClient().get('/api/v1/catalog/asks/mine/').status_code, 401)


class BrandSuggestionTests(CurationApiTests):
    """The desk's brand read — one maker per name, and never a list that closes on a new one.

    Tested here rather than only against the helper because the answer is a scoping answer: the
    rows a typist may see are the rows their vertical holds, published or not, and a read that
    leaked a second vertical would hand a grocery team a phone brand list and a fourth spelling
    to match.
    """

    url = '/api/v1/catalog/master-products/brands/'

    def offered(self, client, q=''):
        response = client.get(self.url, {'q': q})
        self.assertEqual(response.status_code, 200)
        return response.data['brands']

    def test_one_maker_typed_three_ways_arrives_as_one_name(self):
        catalog('Spark 20', brand='Tecno', section=self.electronics)
        catalog('Spark 30', brand='TECNO', section=self.electronics)
        catalog('Spark 40', brand='tecno ', section=self.electronics)
        catalog('Infinix Hot 40', brand='Infinix', section=self.electronics)

        brands = self.offered(self.as_lead)
        self.assertEqual([entry['brand'] for entry in brands], ['Tecno', 'Infinix'])
        # The count is the whole maker, not one spelling of it, and the name offered is the
        # spelling the most rows already wear — tapping it has to keep the book consistent.
        self.assertEqual(brands[0]['count'], 3)

    def test_a_brand_is_only_offered_to_the_vertical_that_files_it(self):
        catalog('Sunco 5L', brand='Sunco', section=self.food)
        self.assertEqual([entry['brand'] for entry in self.offered(self.as_typist)], ['Sunco'])
        self.assertEqual(self.offered(self.client_for(self.gadget_typist)), [])

    def test_a_row_no_lead_has_published_yet_still_counts(self):
        # This is the reason the read cannot reuse the shops' brand filter: the rows a typist
        # duplicates are the ones a teammate filed an hour ago and a lead has not reached.
        catalog('Fresh Milk 1L', brand='Pilot Lake', section=self.food,
                is_active=False, review_status='pending')
        self.assertEqual([entry['brand'] for entry in self.offered(self.as_typist)], ['Pilot Lake'])

    def test_a_typing_letter_narrows_and_a_stranger_is_refused(self):
        catalog('Spark 20', brand='Tecno', section=self.electronics)
        catalog('Tea Leaves', brand='Kericho Gold', section=self.food)
        self.assertEqual([entry['brand'] for entry in self.offered(self.as_lead, 'tec')],
                         ['Tecno'])
        self.assertEqual(self.offered(self.as_lead, 'zzz'), [])
        self.assertEqual(
            self.client_for(self.merchant).get(self.url).status_code, 403)

class SizeSuggestionTests(CurationApiTests):
    """The desk's size read — one pill per bucket, and a size nobody filed stays typeable.

    The pills are the only thing between a typist and a fifth spelling of one bucket, and a bucket
    written five ways is five stock lines in every shop that tapped the row in. Tested through the
    route because the answer is a scoping answer: the rows a typist may copy are the rows their own
    vertical holds, published or not.
    """

    url = '/api/v1/catalog/master-products/variants/'

    def offered(self, client, kind='size', q=''):
        response = client.get(self.url, {'kind': kind, 'q': q})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['kind'], kind)
        return response.data['variants']

    def test_the_size_most_rows_carry_is_offered_first(self):
        catalog('Ndoo 20L', section=self.food,
                size_options=[{'value': '20L'}, {'value': '50L'}])
        catalog('Ndoo 20L twin', section=self.food, size_options=[{'value': '20L'}])

        sizes = self.offered(self.as_typist)
        self.assertEqual([entry['value'] for entry in sizes], ['20L', '50L'])
        self.assertEqual(sizes[0]['count'], 2)

    def test_a_bucket_written_two_ways_arrives_as_one_pill(self):
        # ``20 litres`` and ``20L`` fold to one key, which is what the shelf's uniqueness rule already
        # compares on. A pill list that disagreed with that fold would offer the duplicate it exists
        # to prevent, and the shorter spelling is the one a shelf can show.
        catalog('Ndoo A', section=self.food, size_options=[{'value': '20 litres'}])
        catalog('Ndoo B', section=self.food, size_options=[{'value': '20L'}])
        self.assertEqual(self.offered(self.as_typist), [{'value': '20L', 'count': 2}])

    def test_a_colour_answer_reads_the_colour_column(self):
        catalog('Ndoo A', section=self.food, colour_options=[{'value': 'Blue'}])
        catalog('Ndoo B', section=self.food, size_options=[{'value': '30L'}])
        self.assertEqual(self.offered(self.as_typist, 'colour'), [{'value': 'Blue', 'count': 1}])

    def test_a_size_no_lead_has_published_yet_still_counts(self):
        # The rows a typist duplicates are the ones a teammate filed this morning, not the ones a
        # lead has reached — so this read cannot reuse the shops' published-only filter.
        catalog('New Drum', section=self.food, size_options=[{'value': '200L'}],
                is_active=False, review_status='pending')
        self.assertEqual([entry['value'] for entry in self.offered(self.as_typist)], ['200L'])

    def test_a_typing_letter_narrows_and_another_vertical_stays_private(self):
        catalog('Ndoo A', section=self.food, size_options=[{'value': '20L'}, {'value': '60L'}])
        catalog('Fridge 9 cubic feet', section=self.electronics,
                size_options=[{'value': '9 cubic feet'}])
        self.assertEqual([entry['value'] for entry in self.offered(self.as_typist, q='6')], ['60L'])
        self.assertEqual(
            [entry['value'] for entry in self.offered(self.client_for(self.gadget_typist))],
            ['9 cubic feet'])

    def test_a_size_the_vertical_never_filed_is_offered_as_nothing(self):
        # Empty is an answer, not a failure: a new vertical still gets its box to type into.
        self.assertEqual(self.offered(self.as_typist), [])
        self.assertEqual(self.client_for(self.merchant).get(self.url).status_code, 403)


class WarrantySuggestionTests(CurationApiTests):
    """The desk's warranty read, and the one duplication it cannot fold away yet.

    Production holds ``12 months warranty`` 148 times and ``1 year warranty`` 15 — one promise written
    two ways. Offering the wording the most rows already wear is what stops a third way arriving;
    merging the two spellings into one is a later decision about which wording the book adopts, and
    this test pins that the merge has not happened quietly here.
    """

    url = '/api/v1/catalog/master-products/warranties/'

    def offered(self, client, q=''):
        response = client.get(self.url, {'q': q})
        self.assertEqual(response.status_code, 200)
        return response.data['warranties']

    def test_a_warranty_written_two_ways_arrives_as_one_tap(self):
        catalog('Spark 20', section=self.electronics, default_warranty='12 months warranty')
        catalog('Spark 30', section=self.electronics, default_warranty='12 MONTHS  warranty')
        catalog('Spark 40', section=self.electronics, default_warranty='12 months warranty')

        warranties = self.offered(self.as_lead)
        self.assertEqual(warranties, [{'warranty': '12 months warranty', 'count': 3}])

    def test_two_wordings_for_the_same_length_stay_two_taps_for_now(self):
        catalog('Spark 20', section=self.electronics, default_warranty='12 months warranty')
        catalog('Spark 30', section=self.electronics, default_warranty='1 year warranty')
        self.assertEqual(
            [entry['warranty'] for entry in self.offered(self.as_lead)],
            ['1 year warranty', '12 months warranty'])

    def test_a_row_promising_nothing_is_not_offered_as_a_warranty(self):
        catalog('Spark 20', section=self.electronics, default_warranty='')
        catalog('Ndoo 20L', section=self.food, default_warranty='6 months warranty')
        self.assertEqual(self.offered(self.client_for(self.gadget_typist)), [])
        self.assertEqual([entry['warranty'] for entry in self.offered(self.as_typist)],
                         ['6 months warranty'])

    def test_a_long_tail_is_cut_at_four_most_used_first(self):
        for count, wording in ((4, '12 months warranty'), (3, '6 months warranty'),
                               (2, '3 months warranty'), (2, '24 months warranty'),
                               (1, '1 month warranty')):
            for index in range(count):
                catalog(f'Spark {wording} {index}', section=self.electronics,
                        default_warranty=wording)
        self.assertEqual([entry['warranty'] for entry in self.offered(self.as_lead)],
                         ['12 months warranty', '6 months warranty', '24 months warranty',
                          '3 months warranty'])
