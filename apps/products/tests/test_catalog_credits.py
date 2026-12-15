"""What the platform owes its typists, and the ways it refuses to owe.

The rate is 10,000 TZS per 100 products a lead accepts, so a row typed by hand carries 100.
A row that came off a photo carries half that, because the platform paid for the model call
that read it. Money is created by the publish decision and by nothing else, which makes the
tests below the interesting ones: each describes a way a piecework scheme quietly pays for
work nobody did, or fails to pay for work somebody did.

A bundle is minted through the service rather than a hundred posts to the filing door on
purpose — the typing cap and the write throttle are real limits, and a test should not spend
them proving arithmetic.

Almost every money figure reads off the same settings the pay door uses. Only
``test_one_row_is_a_hundredth_of_a_bundle`` pins literal numbers, because that is the test
whose job is to notice if the arithmetic itself breaks.
"""
from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from apps.products.models import CatalogAiDraft, CatalogCredit, CatalogSection, MasterProduct
from apps.products.services import (
    CATALOG_AI_CREDIT_VALUE, CATALOG_CREDIT_VALUE, CATALOG_PAYOUT_BUNDLE_ROWS,
    bundle_split, grant_catalog_credit, record_ai_drafts,
)
from apps.users.models import User
from django.test import TestCase

# Money as this deployment states it, so a rate change moves the scheme rather than
# breaking thirty assertions that were only ever describing it.
BUNDLE = CATALOG_PAYOUT_BUNDLE_ROWS
ROW = int(CATALOG_CREDIT_VALUE)
AI_ROW = int(CATALOG_AI_CREDIT_VALUE)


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
        """A row already accepted, built straight on the table so a test need not file a bundle of them."""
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
    def test_one_row_is_a_hundredth_of_a_bundle(self):
        self.assertEqual(CATALOG_CREDIT_VALUE, Decimal('100.00'))
        self.assertEqual(CATALOG_AI_CREDIT_VALUE, Decimal('50.00'))
        self.assertEqual(bundle_split(137), (1, 37))

    def test_typing_alone_owes_nothing(self):
        # Filing is a request for a decision, not a completed job: the row is still
        # invisible to merchants, so paying for it would pay for unjudged work.
        self.filed()
        self.assertEqual(self.credits().count(), 0)

    def test_approval_mints_one_credit_naming_both_people(self):
        row = self.published()
        credit = self.credits().get()
        self.assertEqual(credit.master_product_id, row.pk)
        self.assertEqual(credit.amount, Decimal(ROW))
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
        # A typist told they are owed money needs to see the row still sitting with a lead,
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
        self.assertEqual(line['openAmount'], float(ROW * 2))

    def test_a_hundred_accepted_rows_make_one_bundle_of_ten_thousand(self):
        for index in range(BUNDLE + 1):
            self.queued(name=f'Sunco 5L {index}')
        response = self.client_for(self.admin).get(
            '/api/v1/catalog/credits/', {'user': str(self.typist.pk)})
        line = response.data['people'][0]
        self.assertEqual(line['open'], BUNDLE + 1)
        self.assertEqual(line['openAmount'], float((BUNDLE + 1) * ROW))
        self.assertEqual(line['bundlesReady'], 1)
        self.assertEqual(line['waitingRows'], 1)
        self.assertEqual(line['nextBundleIn'], BUNDLE - 1)
        self.assertEqual(response.data['rate'], {
            'bundleRows': BUNDLE, 'bundleAmount': float(BUNDLE * ROW), 'rowValue': float(ROW),
            'aiBundleAmount': float(BUNDLE * AI_ROW), 'aiRowValue': float(AI_ROW),
            'currency': 'TZS',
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
        for index in range(BUNDLE + 10):
            self.queued(name=f'Sunco 5L {index}')
        response = self.client_for(self.admin).post('/api/v1/catalog/credits/pay/', {
            'earner': str(self.typist.pk), 'rows': BUNDLE, 'reference': 'TPA-998877',
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['amount'], float(BUNDLE * ROW))
        self.assertEqual(response.data['leftWaiting'], 10)
        self.assertEqual(self.credits().filter(status='paid').count(), BUNDLE)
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
        self.assertEqual(response.data['amount'], float(ROW))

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


class OwnTallyTests(CreditTests):
    """The typist's own numbers, read from the desk rather than the admin door.

    Piecework the worker cannot count is a promise rather than a wage, so this surface
    exists — and every test here is about how narrow it is.
    """

    MINE = '/api/v1/catalog/credits/mine/'

    def test_a_typist_can_read_their_own_tally(self):
        for index in range(3):
            self.queued(name=f'Sunco 5L {index}')
        response = self.as_typist.get(self.MINE)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['me']['open'], 3)
        self.assertEqual(response.data['me']['openAmount'], float(ROW * 3))
        self.assertEqual(response.data['me']['bundlesReady'], 0)
        self.assertEqual(response.data['me']['nextBundleIn'], BUNDLE - 3)
        self.assertEqual(response.data['rate']['bundleAmount'], float(BUNDLE * ROW))

    def test_the_desk_agrees_with_the_number_the_owner_pays(self):
        for index in range(BUNDLE + 2):
            self.queued(name=f'Sunco 5L {index}')
        self.client_for(self.admin).post('/api/v1/catalog/credits/pay/', {
            'earner': str(self.typist.pk), 'rows': BUNDLE, 'reference': 'MP-1',
        }, format='json')
        mine = self.as_typist.get(self.MINE).data['me']
        board = self.client_for(self.admin).get(
            '/api/v1/catalog/credits/', {'user': str(self.typist.pk)},
        ).data['people'][0]
        for key in ('open', 'paid', 'void', 'openAmount', 'paidAmount', 'bundlesReady',
                    'waitingRows', 'nextBundleIn', 'filed', 'accepted'):
            self.assertEqual(mine[key], board[key], key)

    def test_asking_about_another_person_still_answers_about_yourself(self):
        # The endpoint has no identity to forge: whatever a client sends as a name, the
        # figures come from the token holding the door.
        other = typist('other-typist', self.food)
        MasterProduct.objects.create(
            name='Their Accepted Row', brand='Sunco', category_name='Cooking Oil',
            section=self.food, niche='food', is_active=True, review_status='approved',
            submitted_by=str(other.pk), submitted_by_email=other.email,
            submitted_at=timezone.now(), credit_eligible=True,
        )
        grant_catalog_credit(MasterProduct.objects.get(name='Their Accepted Row'), self.lead)
        self.published(name='My Row')
        response = self.as_typist.get(self.MINE, {'user': str(other.pk)})
        self.assertEqual(response.data['me']['earner'], str(self.typist.pk))
        self.assertEqual(response.data['me']['openAmount'], float(ROW))
        self.assertTrue({row['earner'] for row in response.data['credits']} == {str(self.typist.pk)})

    def test_typing_with_no_decision_yet_still_shows_the_work(self):
        # Mid-way to a first bundle there is nothing owed, and a strip that vanishes would
        # leave a typist guessing whether the desk counted their work at all.
        self.filed(name='Awaited One')
        self.filed(name='Awaited Two')
        response = self.as_typist.get(self.MINE)
        me = response.data['me']
        self.assertEqual(me['filed'], 2)
        self.assertEqual(me['waitingReview'], 2)
        self.assertEqual(me['accepted'], 0)
        self.assertEqual(me['openAmount'], 0.0)
        self.assertEqual(me['nextBundleIn'], BUNDLE)
        self.assertEqual(response.data['credits'], [])

    def test_a_turned_down_row_appears_as_cancelled_not_missing(self):
        row = self.published()
        self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/reject/')
        me = self.as_typist.get(self.MINE).data['me']
        self.assertEqual(me['void'], 1)
        self.assertEqual(me['voidAmount'], float(ROW))
        self.assertEqual(me['open'], 0)

    def test_money_already_paid_is_counted_apart_from_money_still_owed(self):
        self.queued(name='One Accepted Row')
        self.client_for(self.admin).post('/api/v1/catalog/credits/pay/', {
            'earner': str(self.typist.pk), 'reference': 'MP-PAID', 'final': True,
        }, format='json')
        me = self.as_typist.get(self.MINE).data['me']
        self.assertEqual(me['paid'], 1)
        self.assertEqual(me['paidAmount'], float(ROW))
        self.assertEqual(me['openAmount'], 0.0)

    def test_the_desk_cannot_settle_anything(self):
        # Read-only by construction: the verb that pays lives behind the admin door.
        self.assertEqual(self.as_typist.post(self.MINE, {}).status_code, 405)

    def test_a_shop_owner_cannot_read_anyone_elses_tally(self):
        stranger = account('plain-shopkeeper')
        self.assertEqual(self.client_for(stranger).get(self.MINE).status_code, 403)

    def test_anonymous_nobody_has_no_tally(self):
        # An anonymous request has no identity to report about, so it is turned away
        # rather than answered with a stranger's numbers.
        self.assertIn(APIClient().get(self.MINE).status_code, (401, 403))

    def test_a_lead_sees_their_own_typing_rather_than_their_own_approvals(self):
        # A lead is paid for what the other lead accepts, never for what they filed
        # themselves — the desk shows exactly that, not a number they could talk up.
        self.as_lead.post('/api/v1/catalog/master-products/', self.payload('Lead Typed Oil'), format='json')
        response = self.as_lead.get(self.MINE)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['me']['earner'], str(self.lead.pk))
        self.assertEqual(response.data['me']['openAmount'], 0.0)


class AiRateTests(CreditTests):
    """Two rates, one queue: typing pays a hundred a row, the camera pays half that.

    The discount exists because a photo costs the platform an OpenRouter call, so the
    question each of these tests answers is the same one: can the cheaper rate be dodged,
    and can the dearer one be claimed by someone who did not type?
    """

    def photographed(self, *names, brand='Sunco'):
        """Stand in for the camera having read these products off a shelf."""
        record_ai_drafts(self.typist, [
            {'brand': brand, 'name': name, 'sectionKey': 'food'} for name in names
        ])

    def test_typing_by_hand_still_pays_the_full_rate(self):
        self.published(name='Typed By Hand Only')
        self.assertEqual(self.credits().get().amount, Decimal(ROW))

    def test_a_row_that_came_off_a_photo_pays_half(self):
        self.photographed('Sunco 5L')
        row = self.filed(name='Sunco 5L')
        self.assertTrue(row.filed_via_ai)
        self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/publish/')
        self.assertEqual(self.credits().get().amount, Decimal(AI_ROW))

    def test_the_desk_does_not_have_to_admit_that_it_used_the_camera(self):
        # Nothing here depends on the client confessing: the match is against the drafts
        # the platform itself handed out.
        self.photographed('Sunco 5L')
        response = self.as_typist.post(
            '/api/v1/catalog/master-products/', self.payload('Sunco 5L'), format='json',
        )
        self.assertTrue(MasterProduct.objects.get(pk=response.data['id']).filed_via_ai)

    def test_correcting_the_models_spelling_does_not_turn_a_photo_back_into_typing(self):
        self.photographed('Sunco Cookin Oil 5ltr')
        row = self.filed(name='Sunco Cooking Oil 5 Litres')
        self.assertFalse(row.filed_via_ai)  # a different product, so a different rate is right
        self.photographed('Sunco 5L')
        declared = self.as_typist.post(
            '/api/v1/catalog/master-products/',
            {**self.payload('Sunco Pure Cooking Oil 5L'), 'viaAi': True}, format='json',
        )
        self.assertTrue(MasterProduct.objects.get(pk=declared.data['id']).filed_via_ai)

    def test_claiming_a_photo_that_was_never_read_does_not_change_the_rate(self):
        # The flag can only move a row to the cheaper rate, and only when the platform
        # really did pay for a call for that person.
        response = self.as_typist.post(
            '/api/v1/catalog/master-products/',
            {**self.payload('Typed Oil 5L'), 'viaAi': True}, format='json',
        )
        row = MasterProduct.objects.get(pk=response.data['id'])
        self.assertFalse(row.filed_via_ai)
        self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/publish/')
        self.assertEqual(self.credits().get().amount, Decimal(ROW))

    def test_a_photo_read_days_ago_does_not_discount_typed_work(self):
        self.photographed('Sunco 5L')
        CatalogAiDraft.objects.update(created_at=timezone.now() - timedelta(days=3))
        row = self.filed(name='Sunco 5L')
        self.assertFalse(row.filed_via_ai)

    def test_a_hundred_photo_rows_make_a_bundle_of_five_thousand(self):
        # The bundle is the same count of accepted rows as typing — the cadence does not
        # change, only what each row is worth, which is why the pay door sums the rows it
        # settles. Minted through the service like every other bundle here: that many posts
        # would spend the filing throttle to prove arithmetic.
        for index in range(BUNDLE):
            self.queued(name=f'Camera Carton {index}', filed_via_ai=True)
        line = self.client_for(self.admin).get(
            '/api/v1/catalog/credits/', {'user': str(self.typist.pk)},
        ).data['people'][0]
        self.assertEqual((line['open'], line['openAi'], line['openManual']), (BUNDLE, BUNDLE, 0))
        self.assertEqual(line['openAmount'], float(BUNDLE * AI_ROW))
        self.assertEqual(line['bundlesReady'], 1)
        receipt = self.client_for(self.admin).post('/api/v1/catalog/credits/pay/', {
            'earner': str(self.typist.pk), 'rows': BUNDLE, 'reference': 'MP-AI-BUNDLE',
        }, format='json')
        self.assertEqual(receipt.data['amount'], float(BUNDLE * AI_ROW))

    def test_a_mix_of_the_two_pays_each_row_at_its_own_rate(self):
        self.photographed('Camera Oil 5L')
        camera = self.filed(name='Camera Oil 5L')
        typed = self.filed(name='Typed Oil 5L')
        for row in (camera, typed):
            self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/publish/')
        line = self.client_for(self.admin).get(
            '/api/v1/catalog/credits/', {'user': str(self.typist.pk)},
        ).data['people'][0]
        self.assertEqual(line['openAmount'], float(ROW + AI_ROW))
        self.assertEqual(line['openAi'], 1)
        self.assertEqual(line['openManual'], 1)
        self.assertEqual(line['filedAi'], 1)
        self.assertEqual(line['bundlesReady'], 0)

    def test_the_statement_says_which_rows_came_from_the_camera(self):
        self.photographed('Sunco 5L')
        camera = self.filed(name='Sunco 5L')
        typed = self.filed(name='Sunco 20L')
        for row in (camera, typed):
            self.as_lead.post(f'/api/v1/catalog/master-products/{row.pk}/publish/')
        rows = self.as_typist.get('/api/v1/catalog/credits/mine/').data['credits']
        self.assertEqual({row['rowName']: (row['amount'], row['viaAi']) for row in rows}, {
            'Sunco Sunco 5L': (float(AI_ROW), True),
            'Sunco Sunco 20L': (float(ROW), False),
        })

    def test_the_typist_is_told_both_rates_before_they_start(self):
        self.photographed('Sunco 5L')
        self.filed(name='Sunco 5L')
        rate = self.as_typist.get('/api/v1/catalog/credits/mine/').data['rate']
        self.assertEqual((rate['rowValue'], rate['aiRowValue']), (float(ROW), float(AI_ROW)))
        self.assertEqual(
            (rate['bundleAmount'], rate['aiBundleAmount']),
            (float(BUNDLE * ROW), float(BUNDLE * AI_ROW)),
        )
