"""The duplicate scan that had to run before the uniqueness rule could land.

Order matters in production: a uniqueness rule applied over rows that already
collide fails the migration and aborts the deploy mid-release, so this command
exists to find the clashes first, and the rule landed behind it. It still runs, because a
constraint cannot say which rows collide today or how much of the tree is empty. These tests pin the two ways a naive scan
would lie — case/spacing variants it would miss, and the empty barcodes it must
never treat as duplicates of each other.
"""
import io

from django.core.management import call_command
from django.test import TestCase

from apps.products.models import CatalogCategory, CatalogSection, MasterProduct, Product
from apps.products.tests.helpers import catalog, make_shop


def run_scan(coverage=False):
    out = io.StringIO()
    call_command('audit_catalog_duplicates', *(('--coverage',) if coverage else ()), stdout=out)
    return out.getvalue()


class CatalogDuplicateScanTests(TestCase):
    def test_no_duplicates_is_reported_as_a_clear_go(self):
        catalog('Spark 20')
        catalog('Galaxy A15', brand='Samsung')
        self.assertIn('No duplicates found', run_scan())

    def test_the_same_product_typed_two_ways_is_one_clash(self):
        catalog('Spark 20', brand='Tecno')
        # Filed as a rejection, because it is the only way a clash can still be built: a row's
        # identity is unique among everything a merchant can be shown, so the collision left for
        # the scan to find is one a lead turned down — and it has to be reported, because that is
        # the twin a curator re-files and then forgets about.
        catalog('  SPARK   20 ', brand=' tecno ', review_status='rejected')
        self.assertIn('Same brand and name: 1 clash(es)', run_scan())

    def test_a_reused_barcode_is_reported_even_for_different_products(self):
        catalog('Oraimo Cable', brand='Oraimo', barcode='6291041500213')
        catalog('Baseus Cable', brand='Baseus', barcode='6291041500213')
        self.assertIn('Same product code: 1 clash(es)', run_scan())

    def test_empty_barcodes_are_never_duplicates_of_each_other(self):
        # Every seeded row has a blank barcode; a scan that counted them would
        # report 222 clashes and block a rule that is actually safe.
        for name in ('Spark 20', 'Galaxy A15', 'Power Bank 10000mAh', 'USB-C Cable'):
            catalog(name, barcode='')
        output = run_scan()
        self.assertIn('Same product code: 0 clash(es)', output)
        self.assertIn('4 rows carry no barcode', output)

    def test_only_shops_that_still_carry_a_row_count_towards_it(self):
        # Telling a duplicate from a successor needs this number: the row more
        # merchants carry is the one to keep.
        kept = catalog('Spark 20')
        clash = catalog('SPARK 20 ', brand='Tecno', review_status='rejected')
        shop, _, _ = make_shop('Phone Corner')
        gone, _, _ = make_shop('Closed Shop')
        Product.objects.create(shop=shop, name='Spark 20', master_product=kept, is_active=True)
        Product.objects.create(shop=gone, name='Spark 20', master_product=clash, is_active=False)
        output = run_scan()
        self.assertIn('carried by 1', output)
        self.assertIn('carried by 0', output)

    def test_the_scan_writes_nothing(self):
        catalog('Spark 20')
        catalog('Spark 20 ', review_status='rejected')
        before = sorted(MasterProduct.objects.values_list('pk', 'name', 'barcode', 'is_active'))
        run_scan(coverage=True)
        self.assertEqual(
            before, sorted(MasterProduct.objects.values_list('pk', 'name', 'barcode', 'is_active')))

    def test_a_row_whose_stored_identity_was_written_around_is_reported(self):
        # A queryset ``update()`` skips ``save()``, which is the only thing keeping the row's own
        # identity column in step with its name. The uniqueness rule reads that column, so a
        # drifted row is a product the desk refuses under a spelling nobody can see.
        row = catalog('Spark 20')
        MasterProduct.objects.filter(pk=row.pk).update(name='Spark 40')
        self.assertIn('stored identity disagrees with their own name: 1', run_scan())


class CatalogCoverageTests(TestCase):
    """The coverage half of the scan, which is what says whether the tree is fillable at all.

    A duplicate report says the catalogue is clean; it cannot say that eleven of twelve
    verticals are empty, which is the number that decides where the typing team goes next.
    Sections and most shelf words are seeded by migrations, so these tests own their own names.
    """

    def setUp(self):
        self.food = CatalogSection.objects.get(key='food')
        CatalogCategory.objects.create(
            section=self.food, name='Audit buckets', name_sw='Vikopo vya ukaguzi')

    def test_a_row_on_a_word_nobody_filed_is_counted_as_stranded(self):
        catalog('Ndoo 20L', section=self.food, category='Audit nonesuch')
        self.assertIn('Live rows on a word no lead filed: 1', run_scan(coverage=True))

    def test_the_same_word_in_another_case_is_not_stranded(self):
        # A lead files "Audit buckets"; a typist's sheet says "AUDIT BUCKETS". Counting that
        # as drift would send someone hunting a problem that does not exist.
        catalog('Ndoo 20L', section=self.food, category='AUDIT  BUCKETS')
        self.assertIn('Live rows on a word no lead filed: 0', run_scan(coverage=True))

    def test_a_word_answered_only_by_its_swahili_name_is_not_stranded(self):
        catalog('Ndoo 20L', section=self.food, category='Vikopo vya ukaguzi')
        self.assertIn('Live rows on a word no lead filed: 0', run_scan(coverage=True))

    def test_a_row_no_shop_has_tapped_is_reported(self):
        catalog('Audit Spark 20', section=self.food, category='Audit buckets')
        carried = catalog('Audit Galaxy A15', brand='Samsung', section=self.food, category='Audit buckets')
        shop, _, _ = make_shop('Phone Corner')
        Product.objects.create(shop=shop, name='Audit Galaxy A15', master_product=carried, is_active=True)
        self.assertIn('Live rows never tapped into a shop: 1', run_scan(coverage=True))

    def test_a_row_without_a_vertical_is_called_out(self):
        # Policy reads a row's vertical from its category link, then from ``niche``; a row
        # with neither belongs to nobody, so it has to be visible in this report.
        MasterProduct.objects.create(name='Loose cable', brand='', category_name='', niche='')
        self.assertIn('Rows linked to no vertical: 1', run_scan(coverage=True))

    def test_an_empty_vertical_still_gets_a_line(self):
        # This is the whole point of the report: a lane with no products must read as empty
        # here, not vanish and leave the desk believing the catalogue is finished.
        CatalogSection.objects.create(key='audit-lane', name='Audit lane', name_sw='Ukaguzi')
        line = [l for l in run_scan(coverage=True).splitlines() if l.strip().startswith('Ukaguzi')]
        self.assertEqual(len(line), 1)
        self.assertEqual(line[0].split(), ['Ukaguzi', '0', '0', '0', '0', '0', '0', '0', '0'])
