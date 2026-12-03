"""The duplicate scan that has to run before any uniqueness rule.

Order matters in production: a uniqueness rule applied over rows that already
collide fails the migration and aborts the deploy mid-release, so this command
exists to find the clashes first. These tests pin the two ways a naive scan
would lie — case/spacing variants it would miss, and the empty barcodes it must
never treat as duplicates of each other.
"""
import io

from django.core.management import call_command
from django.test import TestCase

from apps.products.models import MasterProduct, Product
from apps.products.tests.helpers import catalog, make_shop


def run_scan():
    out = io.StringIO()
    call_command('audit_catalog_duplicates', stdout=out)
    return out.getvalue()


class CatalogDuplicateScanTests(TestCase):
    def test_no_duplicates_is_reported_as_a_clear_go(self):
        catalog('Spark 20')
        catalog('Galaxy A15', brand='Samsung')
        self.assertIn('No duplicates found', run_scan())

    def test_the_same_product_typed_two_ways_is_one_clash(self):
        catalog('Spark 20', brand='Tecno')
        catalog('  SPARK   20 ', brand=' tecno ')
        self.assertIn('Same brand and name: 1 clash(es)', run_scan())

    def test_a_reused_barcode_is_reported_even_for_different_products(self):
        catalog('Oraimo Cable', brand='Oraimo', barcode='6291041500213')
        catalog('Baseus Cable', brand='Baseus', barcode='6291041500213')
        self.assertIn('Same barcode: 1 clash(es)', run_scan())

    def test_empty_barcodes_are_never_duplicates_of_each_other(self):
        # Every seeded row has a blank barcode; a scan that counted them would
        # report 222 clashes and block a rule that is actually safe.
        for name in ('Spark 20', 'Galaxy A15', 'Power Bank 10000mAh', 'USB-C Cable'):
            catalog(name, barcode='')
        output = run_scan()
        self.assertIn('Same barcode: 0 clash(es)', output)
        self.assertIn('4 rows carry no barcode', output)

    def test_only_shops_that_still_carry_a_row_count_towards_it(self):
        # Telling a duplicate from a successor needs this number: the row more
        # merchants carry is the one to keep.
        kept = catalog('Spark 20')
        clash = catalog('SPARK 20 ', brand='Tecno')
        shop, _, _ = make_shop('Phone Corner')
        gone, _, _ = make_shop('Closed Shop')
        Product.objects.create(shop=shop, name='Spark 20', master_product=kept, is_active=True)
        Product.objects.create(shop=gone, name='Spark 20', master_product=clash, is_active=False)
        output = run_scan()
        self.assertIn('carried by 1', output)
        self.assertIn('carried by 0', output)

    def test_the_scan_writes_nothing(self):
        catalog('Spark 20')
        catalog('Spark 20 ')
        before = sorted(MasterProduct.objects.values_list('pk', 'name', 'barcode', 'is_active'))
        run_scan()
        self.assertEqual(
            before, sorted(MasterProduct.objects.values_list('pk', 'name', 'barcode', 'is_active')))
