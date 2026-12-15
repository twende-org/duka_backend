"""What the platform owes its typists, and the ways it refuses to owe.

The rate is 10,000 TZS per 50 products a lead accepts, so an accepted row carries 200.
Money is created by the publish decision and by nothing else, which makes the tests
below the interesting ones: each describes a way a piecework scheme quietly pays for
work nobody did, or fails to pay for work somebody did.

The bundle of 51 is minted through the service rather than 51 posts to the filing door
on purpose — the typing cap is a real limit and a test should not spend it proving
arithmetic.
"""
from decimal import Decimal

from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from apps.products.models import CatalogCredit, CatalogSection, MasterProduct
from apps.products.services import (
    CATALOG_CREDIT_VALUE, bundle_split, grant_catalog_credit,
)
from apps.users.models import User
from django.test import TestCase


def account(username, **flags):
    return User.objects.create_user(username=username, email=f'{username}@example.com', **flags)


def typist(username, section, lead=False):
    user = account(username, is_catalog_curator=True, is_catalog_lead=lead)
    user.catalog_sections.set([section])
    return user


class CreditTests(TestCase):
    def setUp(self):
        cache.clear()
        self.food = CatalogSection.objects.get(key='food')
        self.oil = self.food.categories.filter(name='Cooking Oil').first()
        self.typist = typist('credit-typist', self.food)
        self.lead = typist('credit-lead', self.food, lead=True)
        self.admin = account('credit-admin', is_staff=True)
        self.boss = account('credit-superuser', is_superuser=True)

        self.as_typist = self.client_for(self.typist)
        self.as_lead = self.client_for(self.lead)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def payload(self, name='Sunco 5L'):
        return {
            'name': name, 'brand': 'Sunco', 'category': str(self.oil.pk),
            'barcode': '', 'imageUrl': '', 'defaultWarranty': '', 'requiresImei': False,
        }

    def filed(self, name='Sunco 5L'):
        """A row typed at the desk by a signed-in person — the only kind that can earn."""
        response = self.as_typist.post(
            '/api/v1/catalog/master-products/', self.payload(name), format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        return MasterProduct.objects.get(pk=response.data['id'])

    def published(self, name='Sunco 5L'):
        row = self.filed(name)
        response = self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/publish/')
        self.assertEqual(response.status_code, 200, response.data)
        return row

    def queued(self, **kwargs):
        """A row already accepted, built straight on the table so a test need not file 50 of them."""
        row = MasterProduct.objects.create(
            name=kwargs.pop('name', 'Sunco 5L'), brand='Sunco', category_name='Cooking Oil',
            section=self.food, niche='food', is_active=True, review_status='approved',
            submitted_by=str(self.typist.pk), submitted_by_email=self.typist.email,
            submitted_at=timezone.now(), credit_eligible=True, **kwargs,
        )
        grant_catalog_credit(row, self.lead)
        return row

    def credits(self):
        return CatalogCredit.objects.filter(earner=str(self.typist.pk))


class MintingTests(CreditTests):
    def test_one_row_is_worth_a_fiftieth_of_a_bundle(self):
        self.assertEqual(CATALOG_CREDIT_VALUE, Decimal('200.00'))
        self.assertEqual(bundle_split(137), (2, 37))

    def test_typing_alone_owes_nothing(self):
        # Filing is a request for a decision, not a completed job: the row is still
        # invisible to merchants, so paying for it would pay for unjudged work.
        self.filed()
        self.assertEqual(self.credits().count(), 0)

    def test_approval_mints_one_credit_naming_both_people(self):
        row = self.published()
        credit = self.credits().get()
        self.assertEqual(credit.master_product_id, row.pk)
        self.assertEqual(credit.amount, Decimal('200.00'))
        self.assertEqual(credit.currency, 'TZS')
        self.assertEqual(credit.status, 'open')
        self.assertEqual(credit.earner_email, 'credit-typist@example.com')
        self.assertEqual(credit.decided_by, str(self.lead.pk))

    def test_a_rejected_row_owes_nothing(self):
        row = self.filed()
        self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/reject/')
        self.assertEqual(self.credits().count(), 0)

    def test_approving_the_same_row_twice_is_not_two_paydays(self):
        row = self.published()
        self.as_lead.delete(f'/api/v1/catalog/master-products/{row.pk}/')
        self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/publish/')
        self.assertEqual(self.credits().count(), 1)

    def test_a_uploaded_row_owes_nothing_even_when_it_is_approved(self):
        # The spreadsheet importer credits whoever ran the command, which would turn a
        # one-off load of two thousand rows into a fortune for one name.
        row = MasterProduct.objects.create(
            name='Imported Rice 25kg', brand='Mama Ntilie', category_name='Grains',
            section=self.food, niche='food', is_active=False, review_status='pending',
            submitted_by=str(self.typist.pk), submitted_by_email=self.typist.email,
            submitted_at=timezone.now(), credit_eligible=False,
        )
        self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/publish/')
        self.assertEqual(self.credits().count(), 0)

    def test_a_row_with_nobody_named_owes_nothing(self):
        # Every row filed before the review queue existed is like this.
        row = MasterProduct.objects.create(
            name='Legacy Oil 5L', brand='Sunco', category_name='Cooking Oil',
            section=self.food, niche='food', is_active=False, review_status='pending',
            credit_eligible=True,
        )
        self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/publish/')
        self.assertEqual(self.credits().count(), 0)

    def test_nobody_is_paid_for_approving_their_own_typing(self):
        # A lead cannot do this at all, but a superuser can, and that is the hole the
        # money rule has to close on its own.
        row = MasterProduct.objects.create(
            name='Self Approved Oil', brand='Sunco', category_name='Cooking Oil',
            section=self.food, niche='food', is_active=False, review_status='pending',
            submitted_by=str(self.boss.pk), submitted_by_email=self.boss.email,
            submitted_at=timezone.now(), credit_eligible=True,
        )
        self.client_for(self.boss).post(
            f'/api/v1/catalog/master-products/{row.pk}/publish/')
        self.assertEqual(CatalogCredit.objects.count(), 0)


    def test_a_row_turned_down_then_accepted_still_pays(self):
        # One row is still one payday, but a lead who changes their mind must not leave
        # the typist owed nothing for work that ended up on every shelf.
        row = self.published()
        self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/reject/')
        self.assertEqual(self.credits().get().status, 'void')
        self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/publish/')
        credit = self.credits().get()
        self.assertEqual(self.credits().count(), 1)
        self.assertEqual(credit.status, 'open')
        self.assertEqual(credit.void_reason, '')


class WithdrawalTests(CreditTests):
    def test_taking_approval_back_cancels_what_was_not_paid(self):
        row = self.published()
        self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/reject/')
        self.assertEqual(self.credits().get().status, 'void')

    def test_switching_a_shelf_off_does_not_take_the_money_back(self):
        # Retiring is housekeeping — a row pulled while a variant is sorted out — and
        # not a verdict on the typing, so the credit stays waiting.
        row = self.published()
        self.as_lead.delete(f'/api/v1/catalog/master-products/{row.pk}/')
        self.assertEqual(self.credits().get().status, 'open')

    def test_money_already_paid_is_not_snatched_back_by_a_reject(self):
        row = self.published()
        self.client_for(self.admin).post('/api/v1/catalog/credits/pay/', {
            'earner': str(self.typist.pk), 'reference': 'MP-112233', 'final': True,
        }, format='json')
        self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/reject/')
        self.assertEqual(self.credits().get().status, 'paid')


class PayoutTests(CreditTests):
    def test_a_line_shows_what_was_typed_as_well_as_what_is_owed(self):
        # A typist told they are owed 400 needs to see the row still sitting with a lead,
        # otherwise the figure looks like a mistake rather than a queue.
        self.queued(name='Accepted One')
        self.queued(name='Accepted Two')
        self.filed(name='Still Waiting')
        response = self.client_for(self.admin).get(
            '/api/v1/catalog/credits/', {'user': str(self.typist.pk)})
        line = response.data['people'][0]
        self.assertEqual(line['filed'], 3)
        self.assertEqual(line['accepted'], 2)
        self.assertEqual(line['waitingReview'], 1)
        self.assertEqual(line['turnedDown'], 0)
        self.assertEqual(line['openAmount'], 400.0)

    def test_fifty_accepted_rows_make_one_bundle_of_ten_thousand(self):
        for index in range(51):
            self.queued(name=f'Sunco 5L {index}')
        response = self.client_for(self.admin).get(
            '/api/v1/catalog/credits/', {'user': str(self.typist.pk)})
        line = response.data['people'][0]
        self.assertEqual(line['open'], 51)
        self.assertEqual(line['openAmount'], 10200.0)
        self.assertEqual(line['bundlesReady'], 1)
        self.assertEqual(line['waitingRows'], 1)
        self.assertEqual(line['nextBundleIn'], 49)
        self.assertEqual(response.data['rate'], {
            'bundleRows': 50, 'bundleAmount': 10000.0, 'rowValue': 200.0, 'currency': 'TZS',
        })

    def test_a_short_bundle_is_refused_and_nothing_changes(self):
        self.queued(name='Only One Row')
        response = self.client_for(self.admin).post('/api/v1/catalog/credits/pay/', {
            'earner': str(self.typist.pk), 'reference': 'MP-1',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('short of a bundle', response.data['detail'])
        self.assertEqual(self.credits().get().status, 'open')

    def test_settling_a_bundle_leaves_the_remainder_waiting(self):
        for index in range(60):
            self.queued(name=f'Sunco 5L {index}')
        response = self.client_for(self.admin).post('/api/v1/catalog/credits/pay/', {
            'earner': str(self.typist.pk), 'rows': 50, 'reference': 'TPA-998877',
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['amount'], 10000.0)
        self.assertEqual(response.data['leftWaiting'], 10)
        self.assertEqual(self.credits().filter(status='paid').count(), 50)
        paid = self.credits().filter(status='paid').first()
        self.assertEqual(paid.payment_reference, 'TPA-998877')
        self.assertEqual(paid.paid_by_email, 'credit-admin@example.com')
        self.assertEqual(self.credits().filter(status='open').count(), 10)

    def test_a_final_settlement_can_pay_the_leftovers(self):
        self.queued(name='Last Odd Row')
        response = self.client_for(self.admin).post('/api/v1/catalog/credits/pay/', {
            'earner': str(self.typist.pk), 'reference': 'MP-EXIT', 'final': True,
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['amount'], 200.0)

    def test_paying_by_email_reaches_the_same_person(self):
        self.queued(name='One Accepted Row')
        response = self.client_for(self.admin).post('/api/v1/catalog/credits/pay/', {
            'earner': 'credit-typist@example.com', 'reference': 'MP-BY-EMAIL', 'final': True,
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.credits().get().status, 'paid')

    def test_an_unknown_name_is_refused_rather_than_paying_whoever_matches(self):
        self.queued()
        response = self.client_for(self.admin).post('/api/v1/catalog/credits/pay/', {
            'earner': 'stranger@nowhere.test', 'reference': 'MP-X', 'final': True,
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('earner', response.data)
        self.assertEqual(self.credits().get().status, 'open')

    def test_paying_needs_a_reference(self):
        self.queued()
        response = self.client_for(self.admin).post('/api/v1/catalog/credits/pay/', {
            'earner': str(self.typist.pk),
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('reference', response.data)


class WhoMaySeeTheMoneyTests(CreditTests):
    def test_a_typist_cannot_see_the_payout_desk(self):
        self.assertEqual(self.as_typist.get('/api/v1/catalog/credits/').status_code, 403)

    def test_a_lead_cannot_see_the_payout_desk(self):
        # Judging rows and settling salaries are kept apart on purpose.
        self.assertEqual(self.as_lead.get('/api/v1/catalog/credits/').status_code, 403)

    def test_a_person_only_told_about_their_own_rows(self):
        # Nothing here is secret by accident: another typist's line must not ride along
        # when one person's tally is asked for.
        other = typist('other-typist', self.food)
        MasterProduct.objects.create(
            name='Their Row', brand='Sunco', category_name='Cooking Oil', section=self.food,
            niche='food', is_active=True, review_status='approved',
            submitted_by=str(other.pk), submitted_by_email=other.email,
            submitted_at=timezone.now(), credit_eligible=True,
        )
        self.published(name='My Row')
        response = self.client_for(self.admin).get(
            '/api/v1/catalog/credits/', {'user': str(self.typist.pk)})
        self.assertEqual(len(response.data['people']), 1)
        self.assertEqual(response.data['people'][0]['earner'], str(self.typist.pk))
