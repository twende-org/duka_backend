"""Asking "what have I got for a Boxer?" from the three doors a shop actually stands at.

Builds 1A and 1B filed the fitment tree, build 2 taught the curation desk to claim a row against it,
and build 3 put the catalogue link on the merchant's own shelf. None of that is worth anything until the
question can be asked where the answer is used: in the tap-to-add picker before a part exists, in the
shop's own product list and the till after it has been bought, and on the storefront where a customer
types it. This module is those three reads.

The tenant rule is tested beside every one of them. ``fits`` is the first filter a shop can send that
resolves through another shop's data — the claim lives on the shared catalogue row, the price and the
stock live in one shop's inventory — so each door is checked for returning a shop's own numbers and
never another's, in both directions.

The scan path is pinned too, because it is the busiest keystroke in the app: a barcode carries no
letters, so it names no vehicle, and the read behind it must come back exactly as it was.
"""
from decimal import Decimal

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.products.models import (
    CatalogSection, FitmentTarget, Inventory, MasterProductCompatibility, Product,
)
from apps.products.selectors import (
    catalog_facets, fitment_targets_named, masters_fitting_word, search_public_products,
)
from apps.products.tests.helpers import catalog, make_shop
from apps.products.tests.test_catalog_curation_api import person

PICKER = '/api/v1/master-products/'
FACETS = '/api/v1/master-products/facets/'
SHELVES = '/api/v1/products/'


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


class FitmentSearchFixture(TestCase):
    """One tree, one lane, two shops carrying the same catalogue rows at different prices.

    Shared because every door below needs the same shape of data, and the interesting assertions are
    about the doors — a fixture duplicated three times is three chances to file a fit differently.
    """

    def setUp(self):
        self.vehicles = CatalogSection.objects.get(key='vehicles')

        # Bajaj > Boxer > Boxer BM150 is the depth a box is filed at and a merchant does not: the shoe
        # claims the model, the cable claims the engine, and both have to answer a tap on the make.
        self.bajaj = FitmentTarget.objects.create(
            section=self.vehicles, target_type='make', name='Bajaj')
        self.boxer = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.bajaj, target_type='model', name='Boxer')
        self.boxer_bm150 = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.boxer, target_type='engine', name='Boxer BM150')
        self.toyota = FitmentTarget.objects.create(
            section=self.vehicles, target_type='make', name='Toyota')
        self.hiace = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.toyota, target_type='model', name='Hiace')
        self.corona = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.toyota, target_type='model',
            name='Corolla', is_active=False)

        self.shoe = catalog('Brake Shoe Front', brand='Bosch', niche='vehicles')
        self.cable = catalog('Clutch Cable', brand='Bosch', niche='vehicles')
        # Two ways a catalogue row is not yet something to promise a customer, kept apart because the
        # merchant's own shelf door treats them differently on purpose.
        self.unaudited = catalog('Chain Guard', brand='Fram', niche='vehicles',
                                 review_status='pending')
        self.retired = catalog('Rim Tape', brand='Fram', niche='vehicles', is_active=False)
        self.hiace_filter = catalog('Oil Filter', brand='Fram', niche='vehicles')
        for row, target, note in ((self.shoe, self.boxer, '2005+'),
                                  (self.cable, self.boxer_bm150, ''),
                                  (self.unaudited, self.boxer, ''),
                                  (self.retired, self.boxer, ''),
                                  (self.hiace_filter, self.hiace, '')):
            MasterProductCompatibility.objects.create(
                master_product=row, fitment_target=target, fit_note=note)

        self.shop, self.branch, self.owner = make_shop('Duka la Mzungu')
        self.other_shop, self.other_branch, self.other_owner = make_shop('Benki Duka')

    def shelve(self, shop, branch, row, name, price, quantity, **flags):
        """One shop's own stock line for a catalogue row: its price, its stock, its barcode."""
        flags.setdefault('publish_to_directory', True)
        product = Product.objects.create(
            shop=shop, name=name, master_product=row, selling_price=Decimal(price), **flags)
        if quantity is not None:
            Inventory.objects.create(product=product, branch=branch, quantity=quantity)
        return product


class PickerFitsTests(FitmentSearchFixture):
    """``GET /api/v1/master-products/?fits=`` — the promise a rep leans on before the part exists."""

    def setUp(self):
        super().setUp()
        self.merchant = person('fits-picker-owner')
        self.client = client_for(self.merchant)

    def names(self, **params):
        response = self.client.get(PICKER, params)
        self.assertEqual(response.status_code, 200, response.data)
        return sorted(row['name'] for row in response.data['results'])

    def test_fits_returns_the_rows_claimed_on_that_branch(self):
        self.assertEqual(self.names(niche='vehicles', fits=str(self.boxer.pk)),
                         ['Brake Shoe Front', 'Clutch Cable'])

    def test_a_row_filed_on_an_engine_still_answers_the_make_above_it(self):
        """A shop searches the bike on their gate; the box states the engine. Both are the same bike."""
        self.assertEqual(self.names(niche='vehicles', fits=str(self.bajaj.pk)),
                         ['Brake Shoe Front', 'Clutch Cable'])
        self.assertEqual(self.names(niche='vehicles', fits=str(self.boxer_bm150.pk)), ['Clutch Cable'])

    def test_a_branch_that_is_not_offered_answers_with_another_branch_s_rows(self):
        """The lane has both trees in it, so a filter that ignored ``fits`` would read as a wide lane."""
        self.assertEqual(self.names(niche='vehicles', fits=str(self.hiace.pk)), ['Oil Filter'])

    def test_a_row_no_lead_has_published_is_not_offered(self):
        """``Chain Guard`` is claimed on the exact branch being filtered, so this is the only way a
        picker tells a published row from one a typist filed that nobody has answered for."""
        self.assertNotIn('Chain Guard', self.names(niche='vehicles', fits=str(self.boxer.pk)))

    def test_a_switched_off_row_is_not_offered(self):
        """Same claim, same branch, and the row is off: it is on nobody's shelf, so it answers nothing."""
        self.assertNotIn('Rim Tape', self.names(niche='vehicles', fits=str(self.boxer.pk)))

    def test_a_retired_branch_is_refused_rather_than_answered_as_empty(self):
        """A picker that quietly dropped a dead id would show every part in the lane to a rep who then
        restocks the wrong bike — the same reasoning the desk applies to a mistyped ``parent``."""
        response = self.client.get(PICKER, {'niche': 'vehicles', 'fits': str(self.corona.pk)})
        self.assertEqual(response.status_code, 400)
        self.assertIn('fits', response.data)

    def test_an_id_that_is_not_a_fitment_is_refused(self):
        response = self.client.get(PICKER, {'niche': 'vehicles', 'fits': 'not-a-fit'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('fits', response.data)

    def test_fits_narrows_a_search_without_reordering_it(self):
        """Both filters on one read: the word ranks, the branch limits, and neither moves the other."""
        self.assertEqual(self.names(niche='vehicles', q='shoe', fits=str(self.boxer.pk)),
                         ['Brake Shoe Front'])
        self.assertEqual(self.names(niche='vehicles', q='shoe', fits=str(self.hiace.pk)), [])

    def test_the_picker_never_reads_a_shop_it_was_not_asked_about(self):
        """``shopId`` on this door annotates ``alreadyAdded``; a stranger's id is refused outright."""
        response = self.client.get(PICKER, {
            'niche': 'vehicles', 'fits': str(self.boxer.pk), 'shopId': str(self.shop.id)})
        self.assertEqual(response.status_code, 403)

    def test_a_row_served_under_a_fits_filter_still_names_what_it_fits(self):
        """The card's "Inalingana na" line and the filter must agree, or the picker contradicts itself."""
        row = next(item for item in self.client.get(PICKER, {
            'niche': 'vehicles', 'fits': str(self.bajaj.pk)}).data['results']
            if item['name'] == 'Brake Shoe Front')
        self.assertEqual([fit['full_path'] for fit in row['fitments']], ['Bajaj > Boxer'])


class FacetFitRailTests(FitmentSearchFixture):
    """``GET /api/v1/master-products/facets/`` — the taps a picker offers before anything is typed."""

    def setUp(self):
        super().setUp()
        self.browsing = person('fits-facet-owner')
        self.client = client_for(self.browsing)

    def rails(self, **params):
        response = self.client.get(FACETS, {'niche': 'vehicles', **params})
        self.assertEqual(response.status_code, 200, response.data)
        return {row['name']: row for row in response.data['fits']}

    def test_a_branch_is_offered_with_the_rows_its_own_filter_would_return(self):
        """The number on a rail is a promise about the tap, and a tap walks the subtree."""
        rails = self.rails()
        self.assertEqual(rails['Bajaj']['count'], 2)   # shoe here, cable one branch below
        self.assertEqual(rails['Boxer']['count'], 2)
        self.assertEqual(rails['Boxer BM150']['count'], 1)
        self.assertEqual(rails['Toyota']['count'], 1)

    def test_a_branch_whose_rows_are_all_unpublished_is_not_offered(self):
        """No rail for a dead end: the picker would tap it into an empty list and blame the lane."""
        MasterProductCompatibility.objects.filter(
            master_product=self.hiace_filter).update(master_product=self.unaudited)
        self.assertNotIn('Hiace', self.rails())
        self.assertNotIn('Toyota', self.rails())

    def test_a_rail_names_the_branch_it_hangs_on(self):
        rails = self.rails()
        self.assertEqual(rails['Boxer']['full_path'], 'Bajaj > Boxer')
        self.assertEqual(rails['Boxer']['parent_id'], str(self.bajaj.pk))
        self.assertIsNone(rails['Bajaj']['parent_id'])

    def test_the_rail_is_counted_over_the_lane_not_over_the_page(self):
        """A rail built from fetched rows would shrink as the merchant scrolls, hiding the branch they need."""
        for index in range(6):
            row = catalog(f'Disk Pad {index}', brand='Bosch', niche='vehicles')
            MasterProductCompatibility.objects.create(
                master_product=row, fitment_target=self.boxer)
        self.assertEqual(self.rails()['Boxer']['count'], 8)

    def test_a_lane_with_no_fits_offers_no_rail(self):
        self.assertEqual(client_for(person('fits-facet-food')).get(
            FACETS, {'niche': 'food'}).data['fits'], [])


class ShelfFitsTests(FitmentSearchFixture):
    """``GET /api/v1/products/?fits=`` — the merchant's own shelf, narrowed through the catalogue."""

    def setUp(self):
        super().setUp()
        self.shoe_line = self.shelve(
            self.shop, self.branch, self.shoe, 'Ferodo Brake Shoe', '12000', 3, barcode='6181000000017')
        self.cable_line = self.shelve(
            self.shop, self.branch, self.cable, 'Bajaj Clutch Cable', '8000', 0)
        self.filter_line = self.shelve(
            self.shop, self.branch, self.hiace_filter, 'Toyota Oil Filter', '9000', 5)
        self.own_line = Product.objects.create(
            shop=self.shop, name='Bara mchuzi', selling_price=Decimal('500'))
        self.rival_shoe = self.shelve(
            self.other_shop, self.other_branch, self.shoe, 'Boxer Shoe', '99000', 7)

    def rows(self, user, **params):
        response = client_for(user).get(SHELVES, {'shopId': str(self.shop.id), **params})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['results']

    def test_fits_returns_the_shelves_hanging_off_that_branch(self):
        hits = {row['name']: row for row in self.rows(self.owner, fits=str(self.bajaj.pk))}
        self.assertEqual(set(hits), {'Ferodo Brake Shoe', 'Bajaj Clutch Cable'})
        # The shop's own numbers, not the catalogue's: this is what a rep charges and what they have.
        self.assertEqual(str(hits['Ferodo Brake Shoe']['sellingPrice']), '12000.00')
        self.assertEqual(hits['Ferodo Brake Shoe']['id'], str(self.shoe_line.id))

    def test_a_hand_typed_shelf_is_never_a_fitment_hit(self):
        """No catalogue link, so no claim to read — and it must not surface as an empty fit either."""
        self.assertNotIn('Bara mchuzi', {row['name'] for row in self.rows(self.owner,
                                                                         fits=str(self.boxer.pk))})

    def test_an_empty_shelf_still_shows_what_the_shop_has_for_that_vehicle(self):
        """Zero stock is a fact a rep needs to hear, not a reason to hide the line from the fitment."""
        hits = [row for row in self.rows(self.owner, fits=str(self.boxer_bm150.pk))
                if row['name'] == 'Bajaj Clutch Cable']
        self.assertEqual(len(hits), 1, 'a shelf is listed once however many rows it is filed against')

    def test_a_shelf_claimed_twice_is_listed_once(self):
        MasterProductCompatibility.objects.create(
            master_product=self.shoe, fitment_target=self.boxer_bm150)
        self.assertEqual(len([row for row in self.rows(self.owner, fits=str(self.bajaj.pk))
                              if row['name'] == 'Ferodo Brake Shoe']), 1)

    def test_an_unpublished_catalogue_row_still_answers_the_shop_s_own_filter(self):
        """A merchant's stock does not vanish because a lead has not audited the row it came from.

        The picker gates on ``approved``; this door does not, and the difference is deliberate — one
        side is a promise about a customer's vehicle, the other is the shop's own inventory count.
        """
        pending_line = self.shelve(
            self.shop, self.branch, self.unaudited, 'Chain Guard', '4000', 1)
        self.assertIn(str(pending_line.id), {row['id'] for row in self.rows(
            self.owner, fits=str(self.boxer.pk))})

    def test_a_dead_branch_is_refused_on_this_door_too(self):
        response = client_for(self.owner).get(SHELVES, {
            'shopId': str(self.shop.id), 'fits': str(self.corona.pk)})
        self.assertEqual(response.status_code, 400)
        self.assertIn('fits', response.data)

    def test_another_shop_s_shelf_never_arrives_through_a_shared_claim(self):
        """Both shops carry the same catalogue row. ``fits`` reads the claim, so it must not read across."""
        hits = {row['id'] for row in self.rows(self.owner, fits=str(self.bajaj.pk))}
        self.assertNotIn(str(self.rival_shoe.id), hits)
        rival_rows = client_for(self.other_owner).get(SHELVES, {
            'shopId': str(self.other_shop.id), 'fits': str(self.bajaj.pk)}).data['results']
        self.assertEqual([row['id'] for row in rival_rows], [str(self.rival_shoe.id)])
        self.assertEqual(str(rival_rows[0]['sellingPrice']), '99000.00')

    def test_a_stranger_asking_for_another_shop_s_fits_is_answered_with_nothing(self):
        response = client_for(self.other_owner).get(SHELVES, {
            'shopId': str(self.shop.id), 'fits': str(self.boxer.pk)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['results'], [], 'another tenant\'s shelf leaked through a fitment')


class ShelfSearchTests(FitmentSearchFixture):
    """``?search=`` on the merchant's list: the vehicle word, and the barcode that must not move."""

    def setUp(self):
        super().setUp()
        self.shoe_line = self.shelve(
            self.shop, self.branch, self.shoe, 'Ferodo Brake Shoe', '12000', 3,
            barcode='6181000000017')
        self.cable_line = self.shelve(
            self.shop, self.branch, self.cable, 'Bajaj Clutch Cable', '8000', 2)
        self.filter_line = self.shelve(
            self.shop, self.branch, self.hiace_filter, 'Toyota Oil Filter', '9000', 5)
        self.own_line = Product.objects.create(
            shop=self.shop, name='Boxer Shorts', selling_price=Decimal('1500'))
        self.rival = self.shelve(
            self.other_shop, self.other_branch, self.shoe, 'Boxer Shoe', '99000', 7)
        # A branch whose spelling is mostly digits, because that is the case that decides whether a
        # scanned code can reach the fitment table at all.
        self.uv81 = FitmentTarget.objects.create(
            section=self.vehicles, parent=self.toyota, target_type='model', name='UV81')
        MasterProductCompatibility.objects.create(
            master_product=self.hiace_filter, fitment_target=self.uv81)

    def search(self, user, shop=None, **params):
        response = client_for(user).get(SHELVES, {
            'shopId': str((shop or self.shop).id), **params})
        self.assertEqual(response.status_code, 200, response.data)
        return [row['name'] for row in response.data['results']]

    def test_typing_the_vehicle_finds_the_shelves_filed_against_it(self):
        self.assertEqual(sorted(self.search(self.owner, search='Boxer')),
                         ['Bajaj Clutch Cable', 'Boxer Shorts', 'Ferodo Brake Shoe'])

    def test_a_make_names_the_shelves_filed_on_any_branch_beneath_it(self):
        self.assertEqual(sorted(self.search(self.owner, search='Bajaj')),
                         ['Bajaj Clutch Cable', 'Ferodo Brake Shoe'])

    def test_a_word_is_matched_however_the_desk_filed_its_case(self):
        """A rep types what they hear, not what a curator capitalised."""
        self.assertIn('Ferodo Brake Shoe', self.search(self.owner, search='boxer'))
        self.assertIn('Bajaj Clutch Cable', self.search(self.owner, search='BM150'))

    def test_a_word_with_no_letters_in_it_names_no_vehicle(self):
        """The scan path. A code is digits and a bike is a word, so ``81`` must stay a code: it reaches
        the shelf it is printed on and never the one filed against a branch called ``UV81``."""
        self.assertEqual(fitment_targets_named('81'), [])
        self.assertIsNone(masters_fitting_word('81'))
        self.assertEqual(self.search(self.owner, search='81'), ['Ferodo Brake Shoe'])
        self.assertEqual(self.search(self.owner, search='UV81'), ['Toyota Oil Filter'])

    def test_a_barcode_search_returns_the_scanned_line_and_nothing_else(self):
        self.assertEqual(self.search(self.owner, search='6181000000017'), ['Ferodo Brake Shoe'])

    def test_a_barcode_search_never_pays_for_the_fitment_walk(self):
        """Pinned because the till is the hottest read in the app and this filter now lives beside it."""
        with CaptureQueriesContext(connection) as scanned:
            self.search(self.owner, search='6181000000017')
        with CaptureQueriesContext(connection) as spelled:
            self.search(self.owner, search='Boxer')
        self.assertLess(len(scanned.captured_queries), len(spelled.captured_queries),
                        'a scanned code is being asked of the fitment tree anyway')

    def test_a_fitment_word_never_reaches_another_shop_s_shelf(self):
        self.assertNotIn('Boxer Shoe', self.search(self.owner, search='Boxer'))
        self.assertEqual(self.search(self.other_owner, shop=self.other_shop, search='Boxer'),
                         ['Boxer Shoe'])

    def test_a_vehicle_the_shop_has_nothing_for_answers_empty(self):
        self.assertEqual(self.search(self.owner, search='Supra'), [])


class ShelfFitmentReadTests(FitmentSearchFixture):
    """``fitments`` on a shop's product row — what lets the till filter without another round trip."""

    def setUp(self):
        super().setUp()
        self.shoe_line = self.shelve(
            self.shop, self.branch, self.shoe, 'Ferodo Brake Shoe', '12000', 3)
        self.own_line = Product.objects.create(
            shop=self.shop, name='Bara mchuzi', selling_price=Decimal('500'))

    def test_a_tapped_in_shelf_carries_the_catalogue_s_fits(self):
        listed = client_for(self.owner).get(SHELVES, {'shopId': str(self.shop.id)}).data['results']
        row = next(item for item in listed if item['id'] == str(self.shoe_line.id))
        self.assertEqual([fit['full_path'] for fit in row['fitments']], ['Bajaj > Boxer'])
        self.assertEqual(row['fitments'][0]['fit_note'], '2005+')
        self.assertEqual(row['fitments'][0]['name'], 'Boxer')

    def test_a_shelf_the_shop_typed_himself_reports_no_fits(self):
        """Common and correct: nothing was filed, so nothing is claimed about a customer's vehicle."""
        listed = client_for(self.owner).get(SHELVES, {'shopId': str(self.shop.id)}).data['results']
        row = next(item for item in listed if item['id'] == str(self.own_line.id))
        self.assertEqual(row['fitments'], [])

    def test_the_read_is_the_same_shape_as_the_picker_s(self):
        """One builder behind both, so a label a rep tapped in the picker reads the same on their shelf."""
        picker = client_for(self.owner).get(PICKER, {'niche': 'vehicles'}).data['results']
        catalog_row = next(item for item in picker if item['name'] == 'Brake Shoe Front')
        shelf = client_for(self.owner).get(f'{SHELVES}{self.shoe_line.id}/').data
        self.assertEqual(set(shelf['fitments'][0]), set(catalog_row['fitments'][0]))

    def test_a_page_costs_the_same_whatever_it_holds(self):
        """Fits travel with the rows, so a longer shelf page must not mean more round trips."""
        # One shelf per size: a shop cannot carry the same catalogue row twice at the same variant,
        # which is the shelf rule build 3 put in the table, not an obstacle this test invented.
        for index in range(5):
            self.shelve(self.shop, self.branch, self.shoe, f'Spare Shoe {index}', '12000', 1,
                        size=f'S{index}')

        def count():
            with CaptureQueriesContext(connection) as ctx:
                client_for(self.owner).get(SHELVES, {'shopId': str(self.shop.id), 'page_size': 3})
            return len(ctx.captured_queries)

        seven = count()
        for index in range(5, 12):
            self.shelve(self.shop, self.branch, self.shoe, f'Spare Shoe {index}', '12000', 1,
                        size=f'S{index}')
        self.assertEqual(seven, count(), 'the shelf read pays per row for its fits')


class StorefrontFitsTests(FitmentSearchFixture):
    """``?fits=`` on the two public doors: the same shortlist a customer sees, at a shop's own price."""

    def setUp(self):
        super().setUp()
        self.shoe_line = self.shelve(
            self.shop, self.branch, self.shoe, 'Ferodo Brake Shoe', '12000', 3)
        self.cable_line = self.shelve(
            self.shop, self.branch, self.cable, 'Bajaj Clutch Cable', '8000', 0)
        self.filter_line = self.shelve(
            self.shop, self.branch, self.hiace_filter, 'Toyota Oil Filter', '9000', 5)
        self.hidden = self.shelve(
            self.shop, self.branch, self.shoe, 'Back Room Shoe', '15000', 4,
            size='XL', publish_to_directory=False)
        self.rival = self.shelve(
            self.other_shop, self.other_branch, self.shoe, 'Boxer Shoe', '99000', 7)

    def shop_rows(self, shop, **params):
        response = self.client.get(f'/api/v1/public/shops/{shop.id}/products/', params)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['results']

    def search_rows(self, **params):
        response = self.client.get('/api/v1/public/products/search/', params)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['results']

    def test_a_shop_page_filtered_by_a_branch_offers_only_its_own_fits(self):
        rows = self.shop_rows(self.shop, fits=str(self.bajaj.pk))
        self.assertEqual(sorted(row['name'] for row in rows),
                         ['Bajaj Clutch Cable', 'Ferodo Brake Shoe'])
        shoe = next(row for row in rows if row['name'] == 'Ferodo Brake Shoe')
        self.assertEqual(str(shoe['sellingPrice']), '12000.00')
        self.assertEqual(shoe['stock'], 3)

    def test_a_shelf_with_no_stock_still_shows_and_reads_as_zero(self):
        """An empty shelf is an answer: "I carry it, none today", not "this shop has nothing for it"."""
        rows = {row['name']: row for row in self.shop_rows(self.shop, fits=str(self.boxer.pk))}
        self.assertEqual(rows['Bajaj Clutch Cable']['stock'], 0)
        self.assertEqual(rows['Bajaj Clutch Cable']['minStock'], 5)

    def test_a_product_not_published_to_the_directory_stays_off_it(self):
        self.assertNotIn('Back Room Shoe', {row['name'] for row in self.shop_rows(
            self.shop, fits=str(self.boxer.pk))})

    def test_a_dead_branch_is_refused_on_the_storefront(self):
        self.assertEqual(self.client.get(
            f'/api/v1/public/shops/{self.shop.id}/products/',
            {'fits': str(self.corona.pk)}).status_code, 400)
        self.assertEqual(self.client.get(
            '/api/v1/public/products/search/', {'fits': 'not-a-fit'}).status_code, 400)

    def test_cross_shop_search_filters_by_the_branch_and_keeps_each_shop_s_numbers(self):
        rows = self.search_rows(fits=str(self.boxer.pk))
        self.assertEqual(sorted(row['name'] for row in rows),
                         ['Bajaj Clutch Cable', 'Boxer Shoe', 'Ferodo Brake Shoe'])
        by_shop = {str(row['shopId']): row for row in rows if row['name'] in
                   ('Ferodo Brake Shoe', 'Boxer Shoe')}
        self.assertEqual(str(by_shop[str(self.shop.id)]['sellingPrice']), '12000.00')
        self.assertEqual(str(by_shop[str(self.other_shop.id)]['sellingPrice']), '99000.00')

    def test_the_search_door_and_the_selector_agree_on_the_subtree(self):
        """The rail, the picker and the feed all answer the same walk of the tree."""
        self.assertEqual(
            sorted(row['name'] for row in self.search_rows(fits=str(self.bajaj.pk))),
            sorted(row.name for row in search_public_products(fits=self.bajaj)))
        self.assertEqual(
            {row['name'] for row in self.search_rows(fits=str(self.boxer_bm150.pk))},
            {'Bajaj Clutch Cable'})

    def test_an_unapproved_shop_serves_nothing_through_a_fitment_either(self):
        self.other_shop.isPublic = False
        self.other_shop.save(update_fields=['isPublic'])
        self.assertNotIn('Boxer Shoe', {row['name'] for row in self.search_rows(
            fits=str(self.boxer.pk))})

    def test_filtering_the_feed_to_one_shop_never_answers_with_another(self):
        """``?shop=`` and ``?fits=`` together: the branch resolves through shared data, and every
        number on the card still belongs to the one shop whose shelf it is."""
        rows = self.search_rows(shop=str(self.shop.id), fits=str(self.bajaj.pk))
        self.assertEqual(sorted(row['name'] for row in rows),
                         ['Bajaj Clutch Cable', 'Ferodo Brake Shoe'])
        self.assertEqual({str(row['shopId']) for row in rows}, {str(self.shop.id)})
        # What a customer is never shown: the shop's cost, not its price.
        self.assertNotIn('buyingPrice', rows[0])
