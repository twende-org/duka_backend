"""The two doors a typist's spreadsheet goes through: judge it, then file what the judge allowed.

``POST /api/v1/catalog/sheet/preview/`` answers "which of these 150 lines would the catalogue take, and what
would it have to ask a lead for". ``POST /api/v1/catalog/sheet/submit/`` files the lines that pass plus the
asks the desk ticked. Both read :mod:`apps.products.catalog_sheet`, and that shared judge is what makes the
split honest: a preview that disagrees with the submit door sends a typist back to retype a sheet for nothing.

**The browser parses the file; the server decides what it means.** An ``.xlsx`` is a zip of XML and this
backend carries no reader for it — ``openpyxl`` is not a dependency, and adding one to serve a file the
browser has already opened would be a production package for a client-side job. ExcelJS is in the desk's
bundle and round-trips the ``Bidhaa`` tab today. So a request body is the header row and the cells as plain
strings, and how the client produced them is its own business.

Which is also why **submit re-judges every line** instead of trusting the preview's ``ok`` list. Between a
preview and a submit a lead can file the maker, retire the fit, or publish the row this line duplicates.
Filing what a browser claimed was fine would let a stale — or hand-edited — payload grow the catalogue past
the rules, and the feature exists because a spreadsheet must not decide vocabulary.

Nothing here publishes, and nothing here pays. A filed line is ``is_active=False``, ``pending`` and
``is_verified=False``: the sheet says what a price list carried, not that somebody held the box. Rows also
stay outside ``credit_eligible``, whose default already excludes them — piecework pays a typist for rows
typed at the desk, and :func:`apps.products.services.grant_catalog_credit` names a bulk upload as the leak
that default exists to stop.
"""
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.catalog_policy import (
    CURATOR_DAILY_WRITE_CAP, can_write_section, seconds_to_daily_reset, writes_left_today,
)
from apps.core.permissions import IsCatalogCurator
from apps.core.utils import first_param
from apps.products import catalog_sheet
from apps.products.catalog_ai import unit_tracked
from apps.products.catalog_fields import ask_fold, coerce_answers, fields_of
from apps.products.models import FitmentTarget, MasterProduct
from apps.products.services import (
    came_from_ai, catalog_snapshot, log_catalog_edit, request_vocabulary, set_row_fitments,
)

#: The verdicts a submit may write. ``refused`` and ``repeat`` are a report and an export, never a row:
#: rule 16 exists because a sheet carrying one product twice should grow the catalogue once.
FILING = ('ok', 'waiting')


class CatalogSheetView(APIView):
    """The half both doors share: the gate, the rate, and reading the grid out of a request.

    A sheet is a curator's write made in a browser, so it answers to the curator door (``IsCatalogCurator``,
    which a superuser passes outright and an ``is_staff`` account does not) and to the same per-minute rate as
    typing a row.
    The daily cap is the real ceiling — 150 catalogue writes — and this only stops a stuck submit button
    from spending a day of it in a minute.
    """

    permission_classes = [IsAuthenticated, IsCatalogCurator]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'catalog_write'

    def read(self, request) -> tuple:
        """``(section_key, headers, cells)`` — the vertical this account may file, and the grid.

        A file name, a mime type, a ``template_info`` tab or a row count the client swears by decide nothing
        here: the only paperwork that matters is the grid itself, because a sheet that has been through
        Google Sheets or an AI tool has quietly lost the rest of it.
        """
        data = request.data if isinstance(request.data, dict) else {}
        section = str(first_param(data, 'section', 'sectionKey', 'section_key') or '').strip().lower()
        if not section:
            raise DRFValidationError({'section': (
                'Name the vertical the sheet was written for. A fit belongs to one and a shelf word lives '
                'in exactly one, so judging the lines without it would guess which catalogue to grow.'
            )})
        if not can_write_section(request.user, section):
            raise PermissionDenied(
                f'"{section}" is not one of the verticals this account may file in. A platform admin grants '
                'them under Users → Catalogue curation; meanwhile download the sheet for one you have and '
                'the rows copy across.')
        headers = data.get('headers')
        if not isinstance(headers, (list, tuple)) or not [h for h in headers if str(h or '').strip()]:
            raise DRFValidationError({'headers': (
                'Send the header row as text, in the file\'s own order. The nine universal columns are what '
                'a line is judged against, and a judge that had to guess them would invent a column.'
            )})
        rows = data.get('rows')
        if not isinstance(rows, (list, tuple)):
            raise DRFValidationError({'rows': (
                'Send the data rows as a list of cell lists — the Bidhaa tab, below its header.'
            )})
        grid = [self._cells(row, index, headers) for index, row in enumerate(rows)]
        return section, [str(header or '') for header in headers], grid

    @staticmethod
    def _cells(row, index, headers) -> list:
        """One row of the grid as strings, in the header's order.

        A client that keyed its cells by column name is the same file: the keys are read back in the order
        *this* request's own header listed them, so the server still decides what column 7 means rather than
        believing a payload that could reorder it.
        """
        if isinstance(row, dict):
            return ['' if row.get(str(header).strip()) is None else str(row[str(header).strip()])
                    for header in headers]
        if isinstance(row, (list, tuple)):
            return ['' if cell is None else str(cell) for cell in row]
        raise DRFValidationError({'rows': (
            f'row {index + 2} is not a list of cells — a sheet sends the grid, not an object per row'
        )})


def _budget(user, left=None) -> dict:
    """What this account may still file today, in the shape the desk prints above the submit button."""
    left = writes_left_today(user) if left is None else left
    return {
        'cap': CURATOR_DAILY_WRITE_CAP,
        # ``-1`` is the policy's own "no cap" answer for a superuser. It travels as ``uncapped`` rather than
        # as a number the desk would print as minus one.
        'left': left if left >= 0 else CURATOR_DAILY_WRITE_CAP,
        'uncapped': left < 0,
        'resetsInSeconds': seconds_to_daily_reset(user) if left == 0 else 0,
    }


def _line(verdict, *, outcome=None) -> dict:
    """One judged line as the desk renders it: a status, keyed reasons, and the asks it would raise.

    Each reason carries its ``key`` and the English together. The Swahili is the desk's dictionary like
    every other staff string — the server's copy exists so both halves of a refusal say one thing, and a
    reason with no key to look up is a bug rather than a translation gap.
    """
    brief = verdict['row']
    line = {
        'line': verdict['line'], 'status': outcome or verdict['status'], 'name': brief.get('name', ''),
        'problems': verdict['problems'], 'warnings': verdict['warnings'],
        'asks': [{'kind': ask['kind'], 'value': ask['value'], 'foldedKey': ask['foldedKey'],
                  'door': ask['door']} for ask in verdict['asks']],
    }
    # Only what the desk acts on: the pair a repeat names, the rival row a clash points at, and the hint
    # that turns "already filed" into "add the 32 GB to the row that exists".
    for key in ('identity', 'clashWith', 'advice', 'firstLine'):
        if brief.get(key):
            line[key] = brief[key]
    return line


def _judged(request, section, headers, grid):
    """Run the shared judge once and hand back the vocabulary it read.

    The index comes back with the verdicts because the write path links a row to the very shelf word the
    judge matched — reading it again would be a second answer to one question, and filing against a word the
    judge never saw is exactly the drift this split exists to make impossible.
    """
    vocab = catalog_sheet.sheet_vocabulary(section)
    try:
        return catalog_sheet.judge_sheet(section, headers, grid, owner=request.user,
                                         vocab=vocab), vocab
    except catalog_sheet.SheetFormatError as exc:
        # The file as a whole rather than a line of it: a sheet with no ``Barcode`` column has nothing to
        # report per row, and the fix is one click on the desk's own download.
        raise DRFValidationError({'file': [str(exc)], 'code': ['sheet_format']})


class CatalogSheetPreviewView(CatalogSheetView):
    """``POST /api/v1/catalog/sheet/preview/`` -> per-line verdicts, ask candidates, budget left.

    Reads only: no row, no ask, no audit entry. A typist can preview a sheet as often as they like and the
    day's ceiling is what it was, because the cap counts catalogue writes and a judgement is not one.

    Refused lines come back with their verdicts and no file attached. Rule 21's "export with the same
    header" is a spreadsheet the desk writes from the grid it already holds, so the server's part is to say
    *which* lines and *why*, in the order the sheet listed them.
    """

    def post(self, request):
        section, headers, grid = self.read(request)
        judged, _vocab = _judged(request, section, headers, grid)
        left = writes_left_today(request.user)
        blocked = catalog_sheet.apply_budget(judged, left)
        return Response({
            'section': section,
            'counts': judged['counts'],
            'budget': _budget(request.user, left),
            'lines': [_line(verdict) for verdict in judged['rows']],
            'askCandidates': catalog_sheet.ask_candidates(judged['rows'], section),
            'columns': judged['columns'],
            'fieldKeys': judged['fieldKeys'],
            # Named apart from ``counts`` because it is the one refusal a typist cannot fix by editing the
            # cell: the lines are right, the day is spent, and this is how many come back tomorrow.
            'blockedByBudget': blocked,
        })


class CatalogSheetSubmitView(CatalogSheetView):
    """``POST /api/v1/catalog/sheet/submit/`` -> the same grid, filed, with a per-line outcome.

    Body: ``{section, headers, rows, asks?: [{"kind": "brand", "value": "Sunco"}], filedViaAi?: bool}`` — the
    grid that was previewed, plus the ask candidates the desk actually ticked and its claim that the list was
    typed off photos rather than read out of a spreadsheet somebody else made.

    Three promises, each one a way a bulk write goes wrong:

    * **Re-judged, not trusted.** The grid runs through the judge again, so a maker filed since the preview
      stops being an ask, and a row published since it stops being filable.
    * **One line, one savepoint.** A line that collides with a row the desk filed a second ago is named and
      skipped while the rest of the sheet lands. Anything genuinely unexpected rolls the whole submit back,
      so a retry starts from the same catalogue rather than from a half-filed one.
    * **Nothing sent unticked, nothing auto-created.** An ask is written for a word the re-judged sheet
      still needs *and* the desk ticked, and it files no vocabulary — ``Brand`` and ``FitmentTarget`` stay a
      lead's to write.
    """

    def post(self, request):
        section, headers, grid = self.read(request)
        judged, vocab = _judged(request, section, headers, grid)
        left = writes_left_today(request.user)
        # Applied to the *re-judged* lines, so a sheet that grew since its preview is the one held back
        # rather than the one the desk was promised.
        catalog_sheet.apply_budget(judged, left)
        filable = [verdict for verdict in judged['rows'] if verdict['status'] in FILING]
        ticked = _ticked_asks(request, catalog_sheet.ask_candidates(judged['rows'], section))
        # The desk's claim that the whole list was typed off shelf photos. It travels to ``came_from_ai`` as
        # a hint and nothing more: a row the platform's own drafts still match stays at the photo rate with
        # the box unchecked, so the declaration can never buy back the dearer rate.
        declared = (isinstance(request.data, dict)
                    and bool(first_param(request.data, 'filedViaAi', 'filed_via_ai')))
        # The three indexes the write path needs, each built from the same read the judge made: a row is
        # filed under the word, maker and branch the verdict named, with no second lookup to disagree.
        words = {str(word.pk): word for word in vocab['words']}
        makers = {str(maker.pk): maker for maker in vocab['makers'].values()}
        nodes = self._fitment_nodes(filable)
        counts = {'filed': 0, 'filedByHand': 0, 'filedFromPhoto': 0, 'asksWritten': 0,
                  'alreadyFiled': 0, 'waitingOnLead': 0,
                  'refused': judged['counts']['refused'], 'duplicateInSheet': judged['counts']['repeat']}
        outcomes = []
        with transaction.atomic():
            for verdict in filable:
                outcome = self._file(request.user, verdict, words=words, makers=makers,
                                     nodes=nodes, ticked=ticked, counts=counts, declared=declared)
                outcomes.append(outcome)
                # Re-reading the cap per row would be a query per row for a number only this loop changes.
                if outcome['status'] == 'filed' and left > 0:
                    left -= 1
        return Response({
            'section': section,
            'counts': counts,
            'budget': _budget(request.user),
            'lines': sorted(outcomes + [_line(verdict) for verdict in judged['rows']
                                        if verdict['status'] not in FILING],
                            key=lambda line: line['line']),
            'ignoredAsks': [{'kind': kind, 'value': value,
                             'why': 'the re-judged sheet no longer needs this word, so nothing was asked'}
                            for kind, value in ticked['ignored']],
            # Reported because it is true, not because it is money. The hand/photo split is what the desk
            # shows a typist; ``owed`` is zero because a sheet files no piecework, and saying so here is what
            # stops the desk promising a payout the publish door will not honour.
            'payout': {'owed': 0, 'hand': counts['filedByHand'], 'photo': counts['filedFromPhoto'],
                       'note': 'rows filed from a spreadsheet are not credit-eligible; piecework pays desk typing'},
        })

    def _fitment_nodes(self, filable) -> dict:
        """The branches the judged lines claimed, in one read, so each row files its claims beside it."""
        wanted = {pk for verdict in filable for pk in verdict['row'].get('fitPks', ())}
        if not wanted:
            return {}
        return {str(node.pk): node
                for node in FitmentTarget.objects.filter(pk__in=wanted, is_active=True)}

    def _file(self, user, verdict, *, words, makers, nodes, ticked, counts, declared=False) -> dict:
        """One filable line into one pending row, plus the asks the desk ticked for it.

        An outcome is returned rather than an exception raised: a sheet that files 149 of 150 lines is a
        sheet whose report names the line that did not land, and the typist decides what to do about it.
        """
        brief = verdict['row']
        # The same shelf word the judge matched, from the one vocabulary read the verdict was built against —
        # a write path that re-looked-up the word could file a row the report never promised.
        word = words[brief['categoryId']]
        maker = makers.get(brief.get('brandRef'))
        # The platform's own draft record decides which rows a model read: a row it matches is worth half even
        # when the desk declares nothing, so the dearer rate cannot be won back by keeping quiet. The
        # declaration only widens that to the whole sheet, for the typist who corrected the model's spelling
        # line by line and left no fingerprint to match.
        via_ai = came_from_ai(user, brief.get('brand'), brief.get('name'), declared=declared)
        try:
            with transaction.atomic():
                row = MasterProduct.objects.create(
                    name=brief['name'],
                    # The filed maker's own spelling when the word exists, so two sheets that typed it two
                    # ways still point at one maker the whole vertical filters on. Typed text otherwise — a
                    # row waiting on a lead rather than a maker, since ``brand_ref`` is what makes it one.
                    brand=(maker.name if maker else brief.get('brand', ''))[:100],
                    brand_ref=maker,
                    category=word,
                    barcode=brief.get('barcode', ''),
                    image_url='',
                    default_warranty=brief.get('warranty', ''),
                    warranty_months=brief.get('warrantyMonths'),
                    # Derived from the shelf word, never read from a column: a sheet that files a bag of
                    # flour with an IMEI box on it is a sheet that will be wrong 150 times.
                    requires_imei=unit_tracked(brief.get('section', ''), word.name),
                    size_options=brief.get('sizes', []),
                    colour_options=brief.get('colours', []),
                    attributes=coerce_answers(fields_of(word), brief.get('attributes') or {}),
                    is_active=False, review_status='pending',
                    # Nobody has held this box: a price list says what a typist was sent. A lead's publish is
                    # what sets ``is_verified``, exactly as it is for the CLI importer's rows.
                    is_verified=False,
                    submitted_by=str(user.pk), submitted_by_email=user.email or user.username or '',
                    submitted_at=timezone.now(),
                    filed_via_ai=via_ai,
                )
                claimed = [nodes[pk] for pk in brief.get('fitPks', ()) if pk in nodes]
                if claimed:
                    set_row_fitments(row, claimed)
                for ask in verdict['asks']:
                    if (ask['kind'], ask['foldedKey']) in ticked['allowed']:
                        if request_vocabulary(ask['kind'], ask['value'], row, user) is not None:
                            counts['asksWritten'] += 1
                # After the fits, so the one ``created`` entry carries the claims the sheet filed with it —
                # the same bargain every other door makes, and what keeps a 150-line sheet off the daily cap
                # twice over.
                log_catalog_edit(row, user, 'created', {}, catalog_snapshot(row))
        except IntegrityError:
            # Judged clean a moment ago, so this line collided with a row somebody filed while the submit was
            # running. Named and skipped rather than raised: a traceback stops the run and leaves the desk
            # guessing how much of the sheet landed, and re-running files the rest.
            outcome = _line(verdict, outcome='already-filed')
            outcome['note'] = ('filed at the desk while this sheet ran, so this copy was skipped — it is '
                               'already in the catalogue')
            counts['alreadyFiled'] += 1
            return outcome
        counts['filed'] += 1
        counts['filedFromPhoto' if via_ai else 'filedByHand'] += 1
        if verdict['status'] == 'waiting':
            counts['waitingOnLead'] += 1
        outcome = _line(verdict, outcome='filed')
        outcome['pk'] = str(row.pk)
        outcome['filedViaAi'] = via_ai
        return outcome


def _ticked_asks(request, candidates) -> dict:
    """Which ask candidates the desk ticked, and which ticks it cannot honour.

    A tick that no longer matches a re-judged line is *ignored and reported*, never quietly honoured: the
    desk may have sat open while a lead filed the maker, and an ask written for a word nothing on the sheet
    is missing would sit in the queue as a question nobody asked.
    """
    allowed = {(ask['kind'], ask['foldedKey']) for ask in candidates if ask['sendable']}
    sent = first_param(request.data, 'asks', 'askRequests') if isinstance(request.data, dict) else None
    if not sent:
        return {'allowed': set(), 'ignored': []}
    if not isinstance(sent, (list, tuple)):
        raise DRFValidationError({'asks': (
            'Send the ticked asks as a list of {"kind": "brand", "value": "Sunco"} — words from this '
            'sheet\'s own ask candidates, nothing else.'
        )})
    chosen, ignored = set(), []
    for item in sent:
        kind = str((item.get('kind') if isinstance(item, dict) else item) or '').strip().lower()
        value = ' '.join(str((item.get('value') if isinstance(item, dict) else '') or '').split())
        if not kind or not value:
            continue
        if kind not in catalog_sheet.ASK_KINDS:
            raise DRFValidationError({'asks': (
                f'Nothing a sheet may ask a lead for is called "{kind}". A shelf word has no filing door '
                'yet, so an unknown one is refused and exported rather than asked.'
            )})
        handle = (kind, ask_fold(kind, value))
        if handle in allowed:
            chosen.add(handle)
        else:
            ignored.append((kind, value))
    return {'allowed': chosen, 'ignored': sorted(set(ignored))}
