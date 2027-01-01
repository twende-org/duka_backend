"""The upload doors themselves: who may knock, what a preview writes, and what a submit files.

The rules these two views enforce live in :mod:`apps.products.catalog_sheet` and are tested there line by
line. What is tested here is the part only an HTTP door can get wrong: that a preview really writes nothing,
that a submit believes the catalogue rather than the browser that sent it, that an unticked box stays
unasked, and that a sheet cannot mint the vocabulary it is asking about.

The framing test is ``test_a_preview_writes_no_row_no_ask_and_no_word``. The desk will offer a typist a
preview button they can press forty times while a sheet is open, and if that spent the day's 150 writes or
duplicated a row, the feature would be a way to fill the catalogue with junk by accident.
"""
from unittest.mock import patch

from django.core.cache import cache
from apps.core.catalog_policy import CURATOR_DAILY_WRITE_CAP, writes_left_today
from apps.products.models import (
    Brand, CatalogAiDraft, CatalogCategory, CatalogEdit, CatalogSection, FitmentTarget, MasterProduct,
)
from apps.products import catalog_sheet
from apps.products.services import record_ai_drafts
from apps.products.tests.helpers import catalog, filed_fits, filed_makers
from apps.users.models import User
from django.test import TestCase

PREVIEW = '/api/v1/catalog/sheet/preview/'
SUBMIT = '/api/v1/catalog/sheet/submit/'
V2 = list(catalog_sheet.UNIVERSAL)


def person(username, **flags):
    return User.objects.create_user(username=username, email=f'{username}@example.com', **flags)


def curator(username, *sections, lead=False, **flags):
    user = person(username, is_catalog_curator=True, is_catalog_lead=lead, **flags)
    user.catalog_sections.set(CatalogSection.objects.filter(key__in=list(sections)))
    return user


def line(**values):
    return values


def grid_of(headers, *rows) -> list:
    return [[str(row.get(column, '')) for column in headers] for row in rows]


class SheetApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.food = CatalogSection.objects.get(key='food')
        cls.vehicles = CatalogSection.objects.get(key='vehicles')
        cls.oil = CatalogCategory.objects.get(section=cls.food, name='Cooking Oil')
        cls.brake = CatalogCategory.objects.create(section=cls.vehicles, name='Brake Pads')
        filed_makers('Sunco', 'Bobs')

    def setUp(self):
        cache.clear()
        self.typist = curator('upload-typist', 'food', 'vehicles')
        self.grocer = curator('grocer-only', 'food')
        self.merchant = person('plain-merchant')
        # The curator door answers to ``is_superuser``, not to ``is_staff``: curation rights are granted
        # per vertical, and being able to see the admin API is not one of them.
        self.admin = person('platform-admin', is_superuser=True)

    def client_as(self, user):
        from rest_framework.test import APIClient

        client = APIClient()
        client.force_authenticate(user)
        return client

    def body(self, *rows, section='food', headers=None, **extra):
        headers = list(headers or V2)
        return {'section': section, 'headers': headers, 'rows': grid_of(headers, *rows), **extra}

    def post(self, path, body, user=None):
        return self.client_as(user or self.typist).post(path, body, format='json')

    def preview(self, *rows, user=None, **extra):
        return self.post(PREVIEW, self.body(*rows, **extra), user=user)

    def submit(self, *rows, user=None, **extra):
        return self.post(SUBMIT, self.body(*rows, **extra), user=user)


class WhoMayKnockTests(SheetApiTests):
    def test_anonymous_cannot_reach_the_door(self):
        from rest_framework.test import APIClient

        response = APIClient().post(PREVIEW, self.body(line(name='x', category='Cooking Oil')),
                                    format='json')
        self.assertIn(response.status_code, (401, 403))

    def test_a_merchant_is_refused_both_doors(self):
        for path in (PREVIEW, SUBMIT):
            response = self.post(path, self.body(line(name='x', category='Cooking Oil')),
                                 user=self.merchant)
            self.assertEqual(response.status_code, 403, path)

    def test_a_curator_without_the_vertical_is_told_who_grants_it(self):
        response = self.preview(line(name='Pad', category='Brake Pads'), section='vehicles',
                                user=self.grocer)
        self.assertEqual(response.status_code, 403)
        self.assertIn('Catalogue curation', str(response.data))

    def test_a_superuser_joins_a_vertical_they_were_never_granted(self):
        response = self.preview(line(name='Pad', category='Brake Pads'), section='vehicles',
                                user=self.admin)
        self.assertEqual(response.status_code, 200, response.data)

    def test_a_body_with_no_vertical_named_is_refused(self):
        response = self.post(PREVIEW, {'headers': V2, 'rows': []})
        self.assertEqual(response.status_code, 400)
        self.assertIn('section', response.data)

    def test_a_body_with_no_header_is_refused(self):
        response = self.post(PREVIEW, {'section': 'food', 'rows': [['a']]*3})
        self.assertEqual(response.status_code, 400)
        self.assertIn('headers', response.data)

    def test_a_row_that_is_not_cells_is_refused_by_line_number(self):
        body = self.body(line(name='Sunco 5L', category='Cooking Oil'))
        body['rows'].append('not a row')
        response = self.post(PREVIEW, body)
        self.assertEqual(response.status_code, 400)
        self.assertIn('row 3', str(response.data))


class PreviewWritesNothingTests(SheetApiTests):
    def test_a_preview_writes_no_row_no_ask_and_no_word(self):
        tables = (MasterProduct, CatalogEdit, CatalogCategory, Brand, FitmentTarget)
        before = {model.__name__: model.objects.count() for model in tables}
        response = self.preview(
            line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'),
            line(name='Kamba 5L', category='Cooking Oil', brand='Kamba'),
            line(name='Pad', category='Brake Pads', brand='Bobs'),
        )
        self.assertEqual(response.status_code, 200, response.data)
        for model in tables:
            self.assertEqual(model.objects.count(), before[model.__name__], model.__name__)

    def test_a_preview_the_desk_presses_again_and_again_spends_no_writes(self):
        body = self.body(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'))
        client = self.client_as(self.typist)
        for _ in range(12):
            response = client.post(PREVIEW, body, format='json')
            self.assertEqual(response.status_code, 200, 'a preview must not spend the write rate')
        self.assertEqual(MasterProduct.objects.count(), 0)
        self.assertEqual(writes_left_today(self.typist), CURATOR_DAILY_WRITE_CAP)

    def test_the_budget_is_answered_before_a_single_line_is_written(self):
        response = self.preview(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'))
        self.assertEqual(response.data['budget']['left'], CURATOR_DAILY_WRITE_CAP)
        self.assertEqual(response.data['budget']['cap'], CURATOR_DAILY_WRITE_CAP)
        self.assertFalse(response.data['budget']['uncapped'])


class PreviewReportTests(SheetApiTests):
    def test_the_report_is_one_entry_per_line_numbered_as_a_spreadsheet(self):
        response = self.preview(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'),
                                line(name='N/A', category='Cooking Oil'))
        self.assertEqual([entry['line'] for entry in response.data['lines']], [2, 3])
        self.assertEqual(response.data['counts'], {'ok': 1, 'waiting': 0, 'refused': 1, 'repeat': 0})

    def test_every_reason_arrives_with_a_key_and_the_words_together(self):
        response = self.preview(line(name='Sunco 5L', category='Mbehemshukuu', brand='Sunco'))
        problem = response.data['lines'][0]['problems'][0]
        self.assertEqual(problem['key'], 'category_unknown')
        self.assertIn('Shelf words', problem['en'])

    def test_a_clash_names_the_rival_row_the_desk_can_link(self):
        live = catalog('Sunco Cooking Oil 5L', brand='Sunco', niche='food', category='Cooking Oil',
                       section=self.food)
        response = self.preview(line(name='Sunco Cooking Oil 5L', category='Cooking Oil',
                                     brand='Sunco'))
        entry = response.data['lines'][0]
        self.assertEqual(entry['status'], 'refused')
        self.assertEqual(entry['clashWith']['pk'], str(live.pk))

    def test_a_v1_header_is_refused_as_a_file_rather_than_as_a_hundred_lines(self):
        v1 = ['name', 'brand', 'category', 'section', 'barcode', 'image_url', 'warranty',
              'requires_imei', 'sizes', 'colours']
        response = self.preview(line(name='x', category='Cooking Oil'), headers=v1)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], ['sheet_format'])
        self.assertIn('warranty_months', response.data['file'][0])

    def test_the_ask_candidates_come_back_grouped_and_default_ticked(self):
        response = self.preview(*[line(name=f'Kamba {index}', category='Cooking Oil', brand='Kamba')
                                   for index in range(3)])
        found = response.data['askCandidates']
        self.assertEqual([candidate['kind'] for candidate in found], ['brand'])
        self.assertEqual(found[0]['lines'], [2, 3, 4])
        self.assertTrue(found[0]['tickDefault'])
        self.assertEqual(response.data['counts']['waiting'], 3)

    def test_the_column_plan_comes_back_so_the_export_can_reuse_it(self):
        response = self.preview(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'))
        self.assertEqual(response.data['columns']['missing'], [])
        self.assertIn('name', response.data['columns']['columns'])

    def test_the_lines_past_the_days_writes_are_marked_as_tomorrows(self):
        rows = [line(name=f'Sunco {index}L', category='Cooking Oil', brand='Sunco')
                for index in range(3)]
        with patch('api.v1.views.catalog_sheet.writes_left_today', return_value=2):
            response = self.preview(*rows)
        self.assertEqual(response.data['blockedByBudget'], 1)
        self.assertEqual(response.data['counts']['ok'], 2)
        self.assertIn('out_of_budget',
                      [problem['key'] for problem in response.data['lines'][2]['problems']])


class SubmitFilesTests(SheetApiTests):
    def test_submitting_files_the_clean_lines_and_only_those(self):
        response = self.submit(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'),
                              line(name='N/A', category='Cooking Oil'))
        self.assertEqual(response.data['counts']['filed'], 1)
        self.assertEqual(MasterProduct.objects.count(), 1)
        self.assertEqual(MasterProduct.objects.get().name, 'Sunco 5L')

    def test_a_filed_row_is_pending_unverified_and_worth_nothing(self):
        self.submit(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco', sizes='5L;20L',
                         barcode='6001234500018'))
        row = MasterProduct.objects.get()
        self.assertEqual((row.is_active, row.review_status, row.is_verified),
                         (False, 'pending', False))
        # The money rule, stated in the model's own comment: a bulk upload must not pay one name for two
        # thousand rows. The sheet never touches the flag, and the default is what keeps it that way.
        self.assertFalse(row.credit_eligible)
        self.assertFalse(row.filed_via_ai)
        self.assertEqual([option['value'] for option in row.size_options], ['5L', '20L'])
        self.assertEqual(row.barcode, '6001234500018')
        self.assertEqual(str(row.submitted_by), str(self.typist.pk))

    def test_a_sheet_files_the_maker_as_the_brand_table_spells_it(self):
        filed_makers('VIFIX')
        self.submit(line(name='Fixed disc', category='Brake Pads', brand='vifix'), section='vehicles')
        row = MasterProduct.objects.get()
        self.assertEqual(row.brand, 'VIFIX')
        self.assertEqual(row.brand_ref_id, Brand.objects.get(name='VIFIX').pk)

    def test_a_waiting_line_files_pending_so_a_lead_can_answer_it_afterwards(self):
        row_count = MasterProduct.objects.count()
        response = self.submit(line(name='Kamba 5L', category='Cooking Oil', brand='Kamba'))
        # A sheet line cannot ask a question before it has a row to attach it to — the desk's own audit
        # entry needs one. So the row files pending and the word waits with it.
        self.assertEqual(MasterProduct.objects.count(), row_count + 1)
        self.assertEqual(response.data['counts']['waitingOnLead'], 1)
        self.assertEqual(CatalogEdit.objects.filter(action='requested').count(), 0)

    def test_nothing_is_asked_that_the_desk_did_not_tick(self):
        response = self.submit(line(name='Kamba 5L', category='Cooking Oil', brand='Kamba'))
        self.assertEqual(response.data['counts']['asksWritten'], 0)
        self.assertEqual(CatalogEdit.objects.filter(action='requested').count(), 0)

    def test_a_ticked_ask_is_written_and_files_no_word_of_its_own(self):
        brands, fits = Brand.objects.count(), FitmentTarget.objects.count()
        response = self.submit(line(name='Kamba 5L', category='Cooking Oil', brand='Kamba'),
                               asks=[{'kind': 'brand', 'value': 'Kamba'}])
        self.assertEqual(response.data['counts']['asksWritten'], 1)
        asks = CatalogEdit.objects.filter(action='requested')
        self.assertEqual(asks.count(), 1)
        self.assertEqual(asks.get().after['kind'], 'brand')
        self.assertEqual(asks.get().status, 'open')
        self.assertEqual((Brand.objects.count(), FitmentTarget.objects.count()), (brands, fits))

    def test_one_tick_answers_every_row_that_asked_for_the_same_maker(self):
        # The candidate is one question about a word; the ask is one entry per row that needs it, because
        # the lead's queue and the shop-facing read are both built per row.
        self.submit(*[line(name=f'Kamba {index}', category='Cooking Oil', brand='Kamba')
                      for index in range(3)],
                   asks=[{'kind': 'brand', 'value': 'Kamba'}])
        self.assertEqual(CatalogEdit.objects.filter(action='requested').count(), 3)

    def test_a_fit_claim_written_from_a_sheet_sits_on_the_row_beside_it(self):
        filed_fits(self.vehicles, 'Toyota', 'Hiace')
        self.submit(line(name='Pad', category='Brake Pads', brand='Bobs', fits='Toyota > Hiace'),
                    section='vehicles')
        row = MasterProduct.objects.get()
        self.assertEqual([claim.fitment_target.name for claim in row.fitments.all()], ['Hiace'])

    def test_a_kind_of_ask_a_sheet_may_not_request_is_refused_outright(self):
        # A shelf word has no filing door for a typist's question yet, so it is refused and exported. Letting
        # a payload invent the fifth kind would park a row on a word nothing can file.
        response = self.submit(line(name='Kamba 5L', category='Cooking Oil', brand='Kamba'),
                               asks=[{'kind': 'category', 'value': 'Mbehemshukuu'}])
        self.assertEqual(response.status_code, 400)
        self.assertIn('shelf word', str(response.data['asks']))

    def test_a_tick_the_sheet_no_longer_needs_is_ignored_and_said_so(self):
        filed_makers('Kamba')
        response = self.submit(line(name='Kamba 5L', category='Cooking Oil', brand='Kamba'),
                               asks=[{'kind': 'brand', 'value': 'Kamba'}])
        self.assertEqual(response.data['counts']['asksWritten'], 0)
        self.assertEqual([entry['kind'] for entry in response.data['ignoredAsks']], ['brand'])

    def test_the_audit_entry_carries_the_row_the_sheet_filed(self):
        filed_fits(self.vehicles, 'Toyota', 'Hiace')
        self.submit(line(name='Pad', category='Brake Pads', brand='Bobs', fits='Toyota > Hiace'),
                    section='vehicles')
        edit = CatalogEdit.objects.get(action='created')
        self.assertEqual(edit.master_product.name, 'Pad')
        self.assertEqual(edit.after['review_status'], 'pending')
        # Logged after the claims are written, so one entry per row is the row as filed: an undo that put
        # the name back and lost the fit would be a half-restore nobody could see.
        self.assertEqual(edit.after['fitments'], ['Toyota > Hiace'])
        # One write per row, so a 150-line sheet spends 150 of the ceiling and not 300.
        self.assertEqual(CatalogEdit.objects.filter(action='created').count(), 1)


class SubmitReJudgesTests(SheetApiTests):
    def test_a_row_published_between_the_preview_and_the_submit_is_not_duplicated(self):
        self.preview(line(name='Sunco Cooking Oil 5L', category='Cooking Oil', brand='Sunco'))
        catalog('Sunco Cooking Oil 5L', brand='Sunco', niche='food', category='Cooking Oil',
                section=self.food)
        response = self.submit(line(name='Sunco Cooking Oil 5L', category='Cooking Oil',
                                    brand='Sunco'))
        self.assertEqual(response.data['counts']['filed'], 0)
        self.assertEqual(MasterProduct.objects.count(), 1)
        self.assertIn('name_clash', [problem['key'] for problem in response.data['lines'][0]['problems']])

    def test_submitting_the_same_sheet_twice_files_it_once(self):
        rows = [line(name=f'Sunco {index}L', category='Cooking Oil', brand='Sunco')
                for index in range(3)]
        self.submit(*rows)
        second = self.submit(*rows)
        self.assertEqual(MasterProduct.objects.count(), 3)
        self.assertEqual(second.data['counts']['filed'], 0)
        self.assertEqual(second.data['counts']['refused'], 3)

    def test_a_line_that_collides_on_the_way_in_is_skipped_and_the_run_continues(self):
        # The judge saw a clean sheet; the unique index did not. The row that appeared under it is named in
        # the report and the rest of the sheet still lands, which is the one way a retry cannot end with a
        # catalogue filed twice.
        catalog('Sunco 0L', brand='Sunco', niche='food', category='Cooking Oil', section=self.food)
        rows = [line(name='Sunco 0L', category='Cooking Oil', brand='Sunco'),
                line(name='Sunco 1L', category='Cooking Oil', brand='Sunco')]
        with patch('apps.products.catalog_sheet.catalog_name_clash', return_value=None):
            response = self.submit(*rows)
        outcomes = {entry['line']: entry['status'] for entry in response.data['lines']}
        self.assertEqual(outcomes, {2: 'already-filed', 3: 'filed'})
        self.assertEqual(response.data['counts']['alreadyFiled'], 1)
        self.assertEqual(response.data['counts']['filed'], 1)
        self.assertEqual(MasterProduct.objects.filter(name='Sunco 0L').count(), 1)
        self.assertIn('already in the catalogue',
                      next(entry['note'] for entry in response.data['lines']
                           if entry['status'] == 'already-filed'))


class SubmitBudgetTests(SheetApiTests):
    def test_the_daily_cap_stops_the_submit_not_the_preview(self):
        rows = [line(name=f'Sunco {index}L', category='Cooking Oil', brand='Sunco')
                for index in range(4)]
        with patch('api.v1.views.catalog_sheet.writes_left_today', return_value=2):
            response = self.submit(*rows)
        self.assertEqual(response.data['counts']['filed'], 2)
        self.assertEqual(MasterProduct.objects.count(), 2)
        self.assertIn('out_of_budget',
                      [problem['key'] for problem in response.data['lines'][3]['problems']])

    def test_a_superuser_is_stopped_by_no_daily_cap(self):
        rows = [line(name=f'Sunco {index}L', category='Cooking Oil', brand='Sunco')
                for index in range(4)]
        response = self.submit(*rows, user=self.admin)
        self.assertEqual(response.data['counts']['filed'], 4)
        self.assertTrue(response.data['budget']['uncapped'])

    def test_the_payout_reports_the_typing_and_owes_nothing(self):
        response = self.submit(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'))
        payout = response.data['payout']
        self.assertEqual((payout['owed'], payout['hand'], payout['photo']), (0, 1, 0))
        self.assertIn('not credit-eligible', payout['note'])
        self.assertEqual(CatalogEdit.objects.filter(action='created').count(), 1)

    def test_a_row_read_from_a_photo_is_counted_as_one(self):
        # ``came_from_ai`` is the platform's own record, so the split it reports is the split the desk may
        # show a typist: a sheet line beside a draft a model read is worth half of what a typed one is.
        with patch('api.v1.views.catalog_sheet.came_from_ai', return_value=True):
            response = self.submit(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'))
        self.assertEqual(response.data['payout']['photo'], 1)
        self.assertEqual(response.data['payout']['hand'], 0)
        self.assertTrue(MasterProduct.objects.get().filed_via_ai)

    def test_the_answer_names_every_line_the_desk_has_to_act_on(self):
        response = self.submit(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'),
                              line(name='Kamba 5L', category='Cooking Oil', brand='Kamba'),
                              line(name='N/A', category='Cooking Oil'),
                              line(name='sunco 5l', category='Cooking Oil', brand='SUNCO'))
        self.assertEqual([entry['line'] for entry in response.data['lines']], [2, 3, 4, 5])
        self.assertEqual([entry['status'] for entry in response.data['lines']],
                         ['filed', 'filed', 'refused', 'repeat'])
        self.assertEqual(response.data['counts'],
                         {'filed': 2, 'filedByHand': 2, 'filedFromPhoto': 0, 'asksWritten': 0,
                          'alreadyFiled': 0, 'waitingOnLead': 1, 'refused': 1,
                          'duplicateInSheet': 1})


class SubmitRateTests(SheetApiTests):
    """Which rate each filed line is counted at, which is the platform's record's answer.

    Typing pays full and a shelf photo pays half, so the whole question these five tests answer is whether
    the desk can talk its way out of the cheaper rate. It cannot: the draft log decides on its own, the
    ``filedViaAi`` tick can only widen the photo rate to lines the fingerprint missed, and it has no power
    over a line the log already matches.
    """

    def photographed(self, *names, brand='Sunco'):
        """Stand in for the camera having read these products off a shelf."""
        record_ai_drafts(self.typist, [
            {'brand': brand, 'name': name, 'sectionKey': 'food'} for name in names
        ])

    def rates(self, response):
        return (response.data['payout']['hand'], response.data['payout']['photo'])

    def test_a_line_the_draft_log_matches_is_photo_rate_while_the_desk_says_nothing(self):
        # Silence is not a claim to the dearer rate. The match is against what the platform itself handed out,
        # so a typist who simply never ticks the box still gets counted at half.
        self.photographed('Sunco 5L')
        response = self.submit(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'))
        self.assertEqual(self.rates(response), (0, 1))
        self.assertTrue(MasterProduct.objects.get().filed_via_ai)

    def test_the_declaration_prices_a_corrected_line_at_the_photo_rate(self):
        # The model read a shelf, the typist typed the name the way the box spells it, and no fingerprint
        # survives the retyping. Their word for it is the only evidence there is, and it moves the row down.
        self.photographed('Sunco Cooking Oil 20 Litres')
        response = self.submit(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'),
                               filedViaAi=True)
        self.assertEqual(self.rates(response), (0, 1))
        self.assertTrue(MasterProduct.objects.get().filed_via_ai)

    def test_that_same_line_without_the_declaration_is_counted_as_typing(self):
        # The pair to the test above: nothing about the file changed but the tick, so the tick is what moved
        # the line. A rate the desk cannot reach would make the declaration a decoration.
        self.photographed('Sunco Cooking Oil 20 Litres')
        response = self.submit(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'))
        self.assertEqual(self.rates(response), (1, 0))
        self.assertFalse(MasterProduct.objects.get().filed_via_ai)

    def test_a_declaration_with_no_draft_behind_it_prices_nothing(self):
        # A price list typed from paper has no model call behind it. The tick cannot manufacture the record
        # it claims, so the sheet files at the full rate and no draft row appears in the log.
        response = self.submit(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'),
                               filedViaAi=True)
        self.assertEqual(self.rates(response), (1, 0))
        self.assertFalse(MasterProduct.objects.get().filed_via_ai)
        self.assertEqual(CatalogAiDraft.objects.count(), 0)

    def test_the_line_report_carries_the_rate_it_was_filed_at(self):
        # The desk shows the split, so it reads it off the answer rather than off its own tick: a typist who
        # declared a photo sheet the log could not see has to be told which lines landed as typing.
        response = self.submit(line(name='Sunco 5L', category='Cooking Oil', brand='Sunco'),
                               filedViaAi=True)
        self.assertEqual([entry['filedViaAi'] for entry in response.data['lines']], [False])
        self.assertEqual((response.data['counts']['filedByHand'],
                          response.data['counts']['filedFromPhoto']), (1, 0))

