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

from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from apps.products.models import (
    CatalogCategory, CatalogEdit, CatalogSection, MasterProduct, Product,
)
from apps.products.selectors import search_master_products
from apps.products.tests.helpers import catalog, shop_with_branch
from apps.users.models import User
from django.test import TestCase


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
        self.assertEqual(len(lead_rows), 12)
        by_key = {row['key']: row for row in lead_rows}
        self.assertEqual(by_key['electronics']['canWrite'], True)
        # The lead reads the pharmacy queue to judge it, but does not type into it.
        self.assertEqual(by_key['health']['canWrite'], False)
        self.assertEqual(by_key['health']['live'], 0)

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

    def test_the_admin_refuses_a_second_spelling_of_a_row(self):
        self.create(self.as_typist, name='Sunco Cooking Oil 5L')
        form = self.form(name='sunco   cooking oil 5l')
        self.assertFalse(form.is_valid())
        self.assertIn('name', form.errors)

    def test_the_admin_refuses_a_code_already_filed(self):
        self.create(self.as_typist, barcode='6001234567890')
        form = self.form(name='Something Else Entirely', barcode='6001234567890')
        self.assertFalse(form.is_valid())
        self.assertIn('barcode', form.errors)
