"""One tap per size, so a shelf holds what the shop actually stocks (slice 3b).

Tap-to-add used to be idempotent on *(shop, catalogue row)*, which was correct right up until a
row started carrying sizes: the second tap on a family row found the first one's shelf and
restocked it, so a merchant who sells a bucket in 20L and 30L could only ever carry one of them,
and the price they typed for the 30L quietly overwrote the 20L's.

The tests here hold the four things that replaced it. Two sizes make two shelves. Re-tapping one
size stocks the shelf it already filled rather than starting a twin — including when the phone
spelled the size differently. A size nobody filed still reaches the shop's shelf, and the lead
hears about it once. And a row with no option list, or a tap that names no chip, behaves exactly
as it did before variants existed, which is every other shop product in the database.
"""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.catalog_policy import writes_left_today
from apps.products.models import (
    CatalogEdit, Inventory, InventorySerialItem, MasterProduct, Product,
)
from apps.products.selectors import carried_variants
from apps.products.services import bulk_tap_to_add_products
from apps.products.tests.helpers import catalog, make_shop


def ndoo(name='Ndoo', brand='Dawid', category='Buckets', **kwargs):
    """A family row: three sizes, two colours, and a code printed on the 30L bucket."""
    return catalog(name, brand=brand, category=category, **kwargs)


class TwoSizesTwoShelvesTests(TestCase):
    def setUp(self):
        self.shop, self.branch, self.owner = make_shop('Duka la Ndoo')
        self.row = ndoo(size_options=[
            {'value': '20L', 'barcode': ''},
            {'value': '30L', 'barcode': '6181000000017'},
        ], colour_options=[{'value': 'nyekundu', 'barcode': ''}])

    def tap(self, *items):
        return bulk_tap_to_add_products(self.shop, self.owner, self.branch, list(items))

    def line(self, size, **extra):
        return {'master_product': self.row, 'variant': {'size': size},
                'selling_price': Decimal('3000'), 'quantity': 1, **extra}

    def test_two_sizes_of_one_row_make_two_shelves(self):
        added = self.tap(self.line('20L'), self.line('30L'))
        self.assertEqual([product.name for product in added], ['Ndoo 20L', 'Ndoo 30L'])
        self.assertEqual([product.size for product in added], ['20L', '30L'])
        self.assertNotEqual(added[0].id, added[1].id)
        self.assertEqual(
            Inventory.objects.get(product=added[1], branch=self.branch).quantity, 1)

    def test_the_code_printed_on_a_size_is_that_shelfs_code(self):
        big, small = self.tap(self.line('30L'), self.line('20L'))
        # A till scanning the 30L has to find the 30L, not the family it belongs to; a size
        # filed without a code keeps the row's own, which is the only code that exists for it.
        self.assertEqual(big.barcode, '6181000000017')
        self.assertEqual(small.barcode, self.row.barcode)

    def test_re_tapping_a_size_stocks_the_shelf_it_already_filled(self):
        first = self.tap(self.line('30L', selling_price=Decimal('3100')))[0]
        second = self.tap({'master_product': self.row, 'variant': {'size': '30L'},
                           'quantity': 4})[0]
        self.assertEqual(second.id, first.id)
        self.assertEqual(
            Product.objects.filter(shop=self.shop, master_product=self.row).count(), 1)
        self.assertEqual(Inventory.objects.get(product=second, branch=self.branch).quantity, 5)
        # Nothing was sent to price it with, so the merchant's margin survived the restock.
        self.assertEqual(second.selling_price, Decimal('3100'))

    def test_a_size_the_phone_spelled_differently_is_the_same_shelf(self):
        first = self.tap(self.line('20L'))[0]
        second = self.tap(self.line(' lita 20 '))[0]
        self.assertEqual(second.id, first.id)
        self.assertEqual(Product.objects.filter(shop=self.shop).count(), 1)

    def test_a_size_tap_reaches_the_shelf_that_carries_it_even_with_a_colour(self):
        self.tap({'master_product': self.row,
                  'variant': {'size': '30L', 'colour': 'nyekundu'}})
        again = self.tap(self.line('30L'))[0]
        # The merchant's question is "do I stock a 30L here", so answering it with a second
        # bucket that happens to be colourless is how one product ends up on the shelf twice.
        self.assertEqual(again.name, 'Ndoo 30L nyekundu')
        self.assertEqual(Product.objects.filter(shop=self.shop).count(), 1)

    def test_the_tap_writes_the_chip_into_the_columns_the_till_reads(self):
        product = self.tap({'master_product': self.row,
                            'variant': {'size': '20L', 'colour': 'buluu'}})[0]
        self.assertEqual((product.size, product.color), ('20L', 'buluu'))
        self.assertEqual(product.name, 'Ndoo 20L buluu')

    def test_the_same_size_selected_twice_in_one_batch_is_refused_by_name(self):
        with self.assertRaises(ValidationError) as ctx:
            self.tap(self.line('20L'), self.line('20L'))
        self.assertIn('"Ndoo 20L" was selected more than once', str(ctx.exception))

    def test_two_sizes_of_one_row_may_share_one_batch(self):
        # The refusal above is about the same shelf, not the same catalogue row: a rep adding
        # three sizes in one tap is the ordinary way this feature gets used.
        self.assertEqual(len(self.tap(self.line('20L'), self.line('30L'))), 2)

    def test_a_tap_that_names_no_chip_adds_the_row_as_it_always_did(self):
        """The picker built before variants, and a rep who wants the product unnamed."""
        first = self.tap({'master_product': self.row, 'quantity': 1})[0]
        second = self.tap({'master_product': self.row, 'quantity': 2})[0]
        self.assertEqual((first.name, first.size), ('Ndoo', None))
        self.assertEqual(second.id, first.id)
        self.assertEqual(Inventory.objects.get(product=first, branch=self.branch).quantity, 3)

    def test_a_shelf_stocked_before_variants_is_left_as_the_merchant_had_it(self):
        # The row was added whole, so it holds whatever the shop actually buys. Relabelling it
        # "30L" would move their stock and their price under a bucket they never tapped, so the
        # tap starts its own shelf and the old one stays the merchant's to keep or delete.
        generic = self.tap({'master_product': self.row, 'quantity': 4})[0]
        tapped = self.tap(self.line('30L', selling_price=None))[0]
        generic.refresh_from_db()
        self.assertNotEqual(tapped.id, generic.id)
        self.assertEqual((generic.name, generic.size, generic.barcode), ('Ndoo', None, ''))
        self.assertEqual((tapped.name, tapped.size, tapped.barcode),
                         ('Ndoo 30L', '30L', '6181000000017'))

    def test_a_merchants_own_size_is_never_overwritten_by_a_tap(self):
        carried = self.tap(self.line('20L'))[0]
        Product.objects.filter(pk=carried.pk).update(size='20 Litres')
        carried.refresh_from_db()
        self.tap(self.line('20L', selling_price=None))
        carried.refresh_from_db()
        self.assertEqual(carried.size, '20 Litres')

    def test_the_door_says_what_the_tap_did(self):
        added = self.tap(self.line('20L'))[0]
        self.assertEqual(added.tap_outcome, 'added')
        self.assertEqual(self.tap(self.line('20L'))[0].tap_outcome, 'restocked')


class PlainRowUntouchedTests(TestCase):
    """A row nobody gave an option list to stocks exactly the way it did yesterday."""

    def setUp(self):
        self.shop, self.branch, self.owner = make_shop('Duka la Maji')
        self.row = ndoo(name='Maji Safi', brand='Kilimanjaro')
        MasterProduct.objects.filter(pk=self.row.pk).update(
            size_options=None, colour_options=None)
        self.row.refresh_from_db()

    def test_one_shelf_per_row_and_a_repeat_tap_restocks_it(self):
        first = bulk_tap_to_add_products(
            self.shop, self.owner, self.branch,
            [{'master_product': self.row, 'quantity': 2}])[0]
        second = bulk_tap_to_add_products(
            self.shop, self.owner, self.branch,
            [{'master_product': self.row, 'quantity': 3}])[0]
        self.assertEqual((first.name, first.size), ('Maji Safi', None))
        self.assertEqual(second.id, first.id)
        self.assertEqual(Inventory.objects.get(product=first, branch=self.branch).quantity, 5)

    def test_the_same_row_twice_in_one_batch_is_still_refused(self):
        line = {'master_product': self.row, 'quantity': 1}
        with self.assertRaises(ValidationError) as ctx:
            bulk_tap_to_add_products(self.shop, self.owner, self.branch, [line, dict(line)])
        self.assertIn('"Maji Safi" was selected more than once', str(ctx.exception))


class ShopOnlySizeTests(TestCase):
    """The escape hatch: a shop stocks a size the catalogue has never heard of."""

    def setUp(self):
        self.shop, self.branch, self.owner = make_shop('Duka la 60L')
        self.row = ndoo(size_options=[{'value': '20L', 'barcode': ''}])

    def tap(self, size):
        return bulk_tap_to_add_products(
            self.shop, self.owner, self.branch,
            [{'master_product': self.row, 'variant': {'size': size}, 'quantity': 1}])[0]

    def test_an_off_catalogue_size_reaches_the_shelf_immediately(self):
        product = self.tap('60L')
        self.assertEqual(product.name, 'Ndoo 60L')
        self.assertEqual(product.size, '60L')
        self.assertEqual(product.tap_outcome, 'added')
        self.assertEqual(product.tap_requested, [
            {'kind': 'size', 'value': '60L', 'state': 'open'}])

    def test_the_lead_hears_about_it_against_the_row_it_belongs_to(self):
        self.tap('60L')
        ask = CatalogEdit.objects.get(master_product=self.row, action='requested')
        self.assertEqual(ask.after['value'], '60L')
        self.assertEqual(ask.after['kind'], 'size')
        self.assertEqual(ask.after['shop_name'], 'Duka la 60L')
        self.assertEqual(ask.editor_email, self.owner.email)
        # An ask is not an edit: the row itself keeps whatever the lead published.
        self.assertEqual(ask.before, {})

    def test_restocking_the_same_size_does_not_shout_at_the_lead_again(self):
        self.tap('60L')
        second = self.tap('60L')
        self.assertEqual(CatalogEdit.objects.filter(action='requested').count(), 1)
        # Deducing the shout must not deduce the answer: silence at the till reads as "nobody was
        # told", while the shop's question is in fact sitting open on a lead's desk.
        self.assertEqual(second.tap_requested, [
            {'kind': 'size', 'value': '60L', 'state': 'open'}])

    def test_a_size_the_row_offers_never_reaches_the_lead(self):
        self.tap('20L')
        self.assertEqual(CatalogEdit.objects.filter(action='requested').count(), 0)

    def test_the_same_size_spelled_two_ways_asks_a_lead_once(self):
        # The dedupe reads the fold, not the typing. A rep who spelled it "lita 60" the second time is
        # restocking the same bucket, and a second ask would make one size look like two to file.
        self.tap('60L')
        self.tap(' lita 60 ')
        self.assertEqual(CatalogEdit.objects.filter(action='requested').count(), 1)

    def test_an_ask_does_not_eat_a_typists_daily_writes(self):
        # The cap counts the work a curator does to the catalogue. A rep stocking their own
        # shelf is not that, and one shop's 60L would otherwise cost them a filing.
        self.owner.is_catalog_curator = True
        self.owner.save(update_fields=['is_catalog_curator'])
        before = writes_left_today(self.owner)
        self.tap('60L')
        self.assertEqual(writes_left_today(self.owner), before)

    def test_a_batch_that_rolls_back_leads_the_lead_to_nothing(self):
        phone = ndoo(name='Spark 20', requires_imei=True)
        taken = InventorySerialItem.objects.create(
            shop=self.shop, product=Product.objects.create(shop=self.shop, name='A54'),
            imei_number='356938035643809', status='in_stock')
        with self.assertRaises(ValidationError):
            bulk_tap_to_add_products(self.shop, self.owner, self.branch, [
                {'master_product': self.row, 'variant': {'size': '60L'}, 'quantity': 1},
                {'master_product': phone, 'imei_numbers': [taken.imei_number]},
            ])
        self.assertEqual(Product.objects.filter(name='Ndoo 60L').count(), 0)
        self.assertEqual(CatalogEdit.objects.filter(action='requested').count(), 0)


class CarriedVariantTests(TestCase):
    def setUp(self):
        self.shop, self.branch, self.owner = make_shop('Duka la Rangi')
        self.other, _, _ = make_shop('Rival')
        self.row = ndoo(size_options=[{'value': '20L', 'barcode': ''}],
                        colour_options=[{'value': 'nyekundu', 'barcode': ''}])
        self.plain = ndoo(name='Maji Safi')

    def test_it_lists_what_the_shop_carries_and_nothing_else(self):
        Product.objects.create(shop=self.shop, master_product=self.row, name='Ndoo 20L',
                               size='20L', color='Nyekundu')
        Product.objects.create(shop=self.shop, master_product=self.row, name='Ndoo 30L',
                               size='30L')
        Product.objects.create(shop=self.other, master_product=self.row, name='Ndoo 90L',
                               size='90L')
        carried = carried_variants(self.shop, [self.row.pk, self.plain.pk])
        self.assertEqual(carried[str(self.row.pk)]['sizes'], ['20L', '30L'])
        self.assertEqual(carried[str(self.row.pk)]['colours'], ['Nyekundu'])
        # A row the shop carries with no size column filled has nothing to mark.
        self.assertNotIn(str(self.plain.pk), carried)

    def test_a_soft_deleted_shelf_stops_marking_the_chip_added(self):
        shelf = Product.objects.create(shop=self.shop, master_product=self.row,
                                       name='Ndoo 20L', size='20L')
        self.assertEqual(carried_variants(self.shop, [self.row.pk])[str(self.row.pk)]['sizes'],
                         ['20L'])
        Product.objects.filter(pk=shelf.pk).update(is_active=False)
        self.assertEqual(carried_variants(self.shop, [self.row.pk]), {})

    def test_two_spellings_of_one_size_appear_once(self):
        Product.objects.create(shop=self.shop, master_product=self.row, size='20L')
        twin = Product.objects.create(shop=self.shop, master_product=self.row)
        # The second line is written with ``update`` because the shelf rule now refuses two keyed
        # lines for one bucket, and rows like this are the state that survives it: words the shop
        # typed with no key beside them. Both spellings still mark one chip.
        Product.objects.filter(pk=twin.pk).update(size='20l ')
        self.assertEqual(carried_variants(self.shop, [self.row.pk])[str(self.row.pk)]['sizes'],
                         ['20L'])

    def test_no_shop_means_no_lists(self):
        self.assertEqual(carried_variants(None, [self.row.pk]), {})
        self.assertEqual(carried_variants(self.shop, []), {})


class VariantDoorTests(TestCase):
    """The picker's own two doors: what it offers to tap, and what a tap reports back."""

    def setUp(self):
        self.shop, self.branch, self.owner = make_shop('Duka la Picker')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.row = ndoo(size_options=[{'value': '20L', 'barcode': ''},
                                      {'value': '30L', 'barcode': ''}],
                        colour_options=[{'value': 'nyekundu', 'barcode': ''}],
                        category='Buckets')
        self.plain = ndoo(name='Maji Safi', brand='Kilimanjaro')

    def tap(self, items):
        return self.client.post('/api/v1/products/tap-to-add/',
                                {'shopId': str(self.shop.id), 'items': items}, format='json')

    def picker_row(self, name='Ndoo'):
        rows = self.client.get('/api/v1/master-products/',
                               {'q': name, 'shopId': str(self.shop.id)}).data['results']
        return next(row for row in rows if row['name'] == name)

    def test_a_tapped_chip_arrives_already_tapped(self):
        self.tap([{'masterProductId': str(self.row.id), 'variant': {'size': '30L'},
                   'quantity': 1}])
        row = self.picker_row()
        self.assertEqual([option['value'] for option in row['sizeOptions']], ['20L', '30L'])
        self.assertEqual(row['addedSizes'], ['30L'])
        self.assertEqual(row['addedColours'], [])
        # The row as a whole still reads added, the way the picker has always used it.
        self.assertTrue(row['alreadyAdded'])

    def test_a_shop_that_carries_nothing_gets_empty_lists(self):
        row = self.picker_row()
        self.assertEqual((row['addedSizes'], row['addedColours']), ([], []))

    def test_a_row_with_no_chips_has_no_variant_to_send(self):
        response = self.tap([{'masterProductId': str(self.plain.id),
                             'variant': {'size': '60L'}, 'quantity': 1}])
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('comes in one form', str(response.data))
        self.assertEqual(Product.objects.filter(shop=self.shop).count(), 0)

    def test_the_door_reports_the_sizes_it_asked_a_lead_about(self):
        response = self.tap([
            {'masterProductId': str(self.row.id), 'variant': {'size': '20L'}, 'quantity': 1},
            {'masterProductId': str(self.row.id), 'variant': {'size': '60L'}, 'quantity': 2},
        ])
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['summary']['added'], 2)
        self.assertEqual(response.data['summary']['restocked'], 0)
        # The ask's state travels with it: this line is how a rep learns the lead was told, and the
        # same line is where a refusal reaches the person standing at the shelf.
        self.assertEqual(response.data['summary']['requested'],
                         [{'product': 'Ndoo 60L', 'kind': 'size', 'value': '60L',
                           'state': 'open'}])
        self.assertEqual([product['size'] for product in response.data['products']],
                         ['20L', '60L'])

    def test_an_empty_variant_is_refused_rather_than_stocking_the_whole_row_by_accident(self):
        response = self.tap([{'masterProductId': str(self.row.id), 'variant': {}}])
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('Name a size or a colour', str(response.data))

    def test_the_colour_key_is_accepted_whichever_way_it_is_spelled(self):
        response = self.tap([{'masterProductId': str(self.row.id),
                             'variant': {'color': ' bluu '}, 'quantity': 1}])
        self.assertEqual(response.status_code, 201, response.data)
        product = Product.objects.get(shop=self.shop)
        self.assertEqual((product.name, product.color), ('Ndoo bluu', 'bluu'))
