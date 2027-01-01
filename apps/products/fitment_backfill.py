"""The fitment words a lead approved moving, and the branch each one belongs to.

Prompt 7 read every ``size_options`` entry, every bracketed product name and every free-text
attribute on the catalogue (279 rows) and wrote the judgement down in
``docs/FITMENT-BACKFILL-AUDIT.md``. The lead approved that table on **2027-01-01** with four
corrections, which are the reason this file exists instead of a general classifier: ``Canter`` is a
Mitsubishi Fuso and not an Isuzu, ``Boxer`` is a Bajaj and not a TVS, ``Ax100`` is a Suzuki, and the
Apple branch is filed for a person to claim by hand. A word moves because a named decision says it
moves, so the decisions are written here in full and no rule reads a value's shape and guesses.

Three tables, and one matcher that decides which one speaks:

``APPROVED_TREE``
    the branches that exist. ``seed_fitment_targets`` files these and nothing else, so a make nobody
    approved cannot reach a picker through a backfill.
``MOVES``
    a filed value and the node it is a claim for. This is the only list allowed to write a
    ``MasterProductCompatibility``, and the only one allowed to take a word out of ``size_options``.
``REFUSALS`` and ``KEEP_AS_SIZE``
    values the audit found and the lead turned down or confirmed. They are in code rather than left
    unstated because a backfill that is silent about ``Fieldviz`` looks exactly like one that never
    saw it: these two lists are what make a run's arithmetic checkable.

Why a table per value and not a rule per shape: ``2L`` is a Toyota engine on a water pump and two
litres on a jerrycan, ``Spark`` is a Tecno and a Chevrolet, ``Note`` is a Nissan and an Infinix — and
the difference is the product the word sits on, not anything inside the word. A classifier cannot see
that. A lead can, once, which is what happened here.

Why the move list is matched more tightly than the other two: a refusal and a confirmed size only cost
a line on a report, so a broad word matching them is harmless. A move files a claim and deletes a chip,
so the chip has to say the approved model and nothing else. ``Tecno Spark 20`` is ``Spark 20`` with the
maker named, and ``Hiace 2.8`` is ``Hiace`` with a displacement — both move. ``Hot 40 Pro`` is a
different handset than ``Hot 40``, and a case for one is not a case for the other, so it is reported by
:func:`partial_move` and left to a person. The words a chip may add without changing what it names are
the words the branch already carries and measures; anything else stops the move.
"""
import re
from collections import namedtuple

from apps.products.catalog_fields import measure_word

#: Stamped on every claim, and the lead's approval date for the tables below. Production is a month or
#: more behind this dev rehearsal, so the day names the decision the mapping records rather than the day
#: a command ran: a curator reading the ledger sees when the table was approved, not when it was copied.
AUDIT_DAY = '2027-01-01'

VEHICLES = 'vehicles'
DEVICES = 'electronics'

#: The attribute keys a sheet uses for "what does this fit". None of them exist in the audited
#: database — that was the finding — and a sheet filed next month may use them.
FITMENT_ATTRIBUTE_KEYS = ('fitment', 'compatibility', 'fits', 'fits_models', 'model_fit')

Node = namedtuple('Node', 'lane path kind')
Rule = namedtuple('Rule', 'kind lane value path reason')

# --------------------------------------------------------------------------- the approved tree

APPROVED_TREE = (
    # vehicles. The deepest branch is ``make > model > engine``, which is also the deepest the curator
    # desk's own read can name — it walks three parent joins — so a narrower fact than "a 2L in a Hiace"
    # belongs in ``fit_note`` rather than in a fourth node nothing can address.
    Node(VEHICLES, ('Toyota',), 'make'),
    Node(VEHICLES, ('Toyota', 'Hiace'), 'model'),
    Node(VEHICLES, ('Toyota', 'Hiace', '2L'), 'engine'),
    Node(VEHICLES, ('Toyota', 'Hiace', 'D4D'), 'engine'),
    Node(VEHICLES, ('Toyota', 'Prado'), 'model'),
    Node(VEHICLES, ('Toyota', 'Vitz'), 'model'),
    Node(VEHICLES, ('Toyota', 'Ipsum'), 'model'),
    Node(VEHICLES, ('Toyota', 'Noah'), 'model'),
    Node(VEHICLES, ('Mitsubishi Fuso',), 'make'),
    Node(VEHICLES, ('Mitsubishi Fuso', 'Canter'), 'model'),
    Node(VEHICLES, ('Bajaj',), 'make'),
    Node(VEHICLES, ('Bajaj', 'Boxer'), 'model'),
    Node(VEHICLES, ('Suzuki',), 'make'),
    Node(VEHICLES, ('Suzuki', 'Ax100'), 'model'),
    Node(VEHICLES, ('Mazda',), 'make'),
    Node(VEHICLES, ('Nissan',), 'make'),

    # electronics. Devices, not models: a handset row is a thing a case fits, and the picker prints the
    # type so a curator filing the next branch can tell a van from a phone.
    Node(DEVICES, ('Samsung',), 'make'),
    Node(DEVICES, ('Samsung', 'Galaxy A15'), 'device'),
    Node(DEVICES, ('Samsung', 'Galaxy A25'), 'device'),
    Node(DEVICES, ('Samsung', 'Galaxy A54'), 'device'),
    Node(DEVICES, ('Tecno',), 'make'),
    Node(DEVICES, ('Tecno', 'Spark 20'), 'device'),
    Node(DEVICES, ('Infinix',), 'make'),
    Node(DEVICES, ('Infinix', 'Hot 40'), 'device'),
    # Tree only. The lead filed the Apple branch so a glass can be claimed against one named handset
    # after a person measures it; nothing in here claims an iPhone on a typist's word.
    Node(DEVICES, ('Apple',), 'make'),
    Node(DEVICES, ('Apple', 'iPhone 11'), 'device'),
    Node(DEVICES, ('Apple', 'iPhone 12'), 'device'),
    Node(DEVICES, ('Apple', 'iPhone 13'), 'device'),
    Node(DEVICES, ('Apple', 'iPhone 15'), 'device'),
)

# --------------------------------------------------------------------------- what moves

#: ``(lane, value as filed, approved node, why the word is not what its column says)``. The paths are
#: spelled out rather than resolved to ids, so a lead re-checking this table never has to open the app.
MOVES = (
    Rule('move', VEHICLES, 'Hiace', 'Toyota > Hiace', 'a van model filed as a size'),
    Rule('move', VEHICLES, 'Prado', 'Toyota > Prado', 'a model, not a bucket'),
    Rule('move', VEHICLES, 'Vitz', 'Toyota > Vitz', 'a model, not a bucket'),
    Rule('move', VEHICLES, 'Ipsum', 'Toyota > Ipsum', 'a model, not a bucket'),
    Rule('move', VEHICLES, 'Noah', 'Toyota > Noah', 'a model, not a bucket'),
    # ``Hiace 2L`` is one chip naming two things. It claims the engine node, which is the honest half:
    # the desk answers a tap on Hiace, and on Toyota, from a claim filed below them, and one chip
    # cannot become two sizes.
    Rule('move', VEHICLES, 'Hiace 2L', 'Toyota > Hiace > 2L', 'a model and its engine written as one size'),
    Rule('move', VEHICLES, 'Hiace D4D', 'Toyota > Hiace > D4D', 'a model and its engine family, written as one size'),
    Rule('move', VEHICLES, '2.5 D4D', 'Toyota > Hiace > D4D', 'D4D is a Toyota engine family; the litre figure is how it is sized'),
    Rule('move', VEHICLES, 'Canter', 'Mitsubishi Fuso > Canter',
         'a truck model — the lead moved it off Isuzu, which never made it'),
    Rule('move', VEHICLES, 'Boxer', 'Bajaj > Boxer', 'a motorcycle model — the lead moved it off TVS'),
    Rule('move', VEHICLES, 'Ax100', 'Suzuki > Ax100', 'a motorcycle model — the lead moved it off TVS'),
    # Against the make and no further: four rows carry ``Mazda`` as a size and none of them ever named
    # which Mazda, so the claim stops where the evidence does.
    Rule('move', VEHICLES, 'Mazda', 'Mazda', 'a maker written where a size goes; no model was named'),
    Rule('move', VEHICLES, 'Nissan', 'Nissan', 'a maker written where a size goes; no model was named'),
    Rule('move', DEVICES, 'A15', 'Samsung > Galaxy A15', 'a handset model inside an accessory name'),
    Rule('move', DEVICES, 'A25', 'Samsung > Galaxy A25', 'a handset model inside an accessory name'),
    Rule('move', DEVICES, 'A54', 'Samsung > Galaxy A54', 'a handset model inside an accessory name'),
    Rule('move', DEVICES, 'Spark 20', 'Tecno > Spark 20', 'one named handset, filed as a case size'),
    Rule('move', DEVICES, 'Hot 40', 'Infinix > Hot 40', 'one named handset, filed as a glass size'),
)

# --------------------------------------------------------------------------- what does not

#: Words the audit reported and the lead refused to claim. The reason prints on the run, because the
#: next curator otherwise has to work out whether the value was seen and turned down or missed.
REFUSALS = (
    Rule('refuse', VEHICLES, 'Fieldviz', '', 'the parent make is undecided — no branch approved, so nothing claimed'),
    Rule('refuse', VEHICLES, 'Super Series', '', 'a range (Super 100, Super MX) rather than one bike — lead decision pending'),
    Rule('refuse', VEHICLES, 'Super Custom', '', 'a grade or a model of its own — lead decision pending'),
    Rule('refuse', VEHICLES, 'Isuzu', '', 'the approved tree files Canter under Mitsubishi Fuso; Isuzu has no branch'),
    Rule('refuse', VEHICLES, '1.4', '', 'a litre figure names no vehicle'),
    Rule('refuse', VEHICLES, '2.2', '', 'a litre figure names no vehicle'),
    Rule('refuse', VEHICLES, '3.0', '', 'a litre figure names no vehicle'),
    Rule('refuse', DEVICES, 'iPhone 11', '', 'the Apple branch is tree-only: no backfilled claim was approved'),
    Rule('refuse', DEVICES, 'iPhone 12', '', 'the Apple branch is tree-only: no backfilled claim was approved'),
    Rule('refuse', DEVICES, 'iPhone 13', '', 'the Apple branch is tree-only: no backfilled claim was approved'),
    Rule('refuse', DEVICES, 'iPhone 15', '', 'the Apple branch is tree-only: no backfilled claim was approved'),
    Rule('refuse', DEVICES, 'iPhone 16', '', 'not in the approved tree, and a claim needs a person'),
    Rule('refuse', DEVICES, 'iPhone 11-15', '', 'a range is not a target, and the Apple branch is tree-only'),
    Rule('refuse', DEVICES, 'A-Series', '', 'one word would claim roughly fifteen handsets'),
    Rule('refuse', DEVICES, 'Tecno', '', 'a maker with no model: nothing a customer can be promised'),
    Rule('refuse', DEVICES, 'Infinix', '', 'a maker with no model: nothing a customer can be promised'),
)

#: Confirmed sizes and codes. Listed so a run can report "kept" with a reason beside each value, and so
#: the day someone widens ``MOVES`` the diff shows exactly what was being protected.
KEEP_AS_SIZE = (
    Rule('keep', '', 'XL', '', 'a garment size'),
    Rule('keep', '', 'S', '', 'a garment size'),
    Rule('keep', '', 'M', '', 'a garment size'),
    Rule('keep', '', 'L', '', 'a garment size'),
    Rule('keep', '', '38T', '', 'a tyre or rim designation'),
    Rule('keep', '', '41T', '', 'a tyre or rim designation'),
    Rule('keep', '', 'STD', '', 'a trim level'),
    Rule('keep', '', '0.25', '', 'a measure'),
    Rule('keep', '', '30L', '', 'a bucket volume'),
    Rule('keep', '', 'A-32', '', 'a belt section code'),
    Rule('keep', '', 'A-34', '', 'a belt section code'),
    Rule('keep', '', 'A-38', '', 'a belt section code'),
    Rule('keep', '', 'A-42', '', 'a belt section code'),
    Rule('keep', '', 'A-46', '', 'a belt section code'),
    Rule('keep', '', '275-19', '', 'a tyre designation'),
    Rule('keep', '', '185/65 R15', '', 'a tyre designation'),
    Rule('keep', '', 'Single DIN', '', 'what the head unit accepts, not what vehicle it goes in'),
    Rule('keep', '', 'Double DIN', '', 'what the head unit accepts, not what vehicle it goes in'),
    Rule('keep', '', 'Universal', '', 'it names nothing, and that is the honest answer'),
    Rule('keep', '', 'Car', '', 'a vehicle class, not a fitment'),
    Rule('keep', '', 'Motorcycle', '', 'a vehicle class, not a fitment'),
    Rule('keep', '', 'Bicycle', '', 'a vehicle class, not a fitment'),
    # A second-hand engine is sold *by* its code, so on that row the code is the size. The same string
    # on a filter would be a fitment — which is why ``2.5 D4D`` moves and a bare code does not.
    Rule('keep', '', '2KD', '', 'an engine code, and the item on sale'),
    Rule('keep', '', '1KD', '', 'an engine code, and the item on sale'),
    Rule('keep', '', '2C', '', 'an engine code, and the item on sale'),
    Rule('keep', '', '3Y', '', 'an engine code, and the item on sale'),
    Rule('keep', '', '7A', '', 'an engine code, and the item on sale'),
    Rule('keep', '', '4A', '', 'an engine code, and the item on sale'),
    Rule('keep', '', '2L', '', 'two litres or a Toyota engine, and the word alone cannot say which'),
    Rule('keep', '', 'D4D', '', 'an engine family with no model named around it'),
)

TABLE = MOVES + REFUSALS + KEEP_AS_SIZE
#: move first, so a value the lead approved is never swallowed by a broader word sitting in the
#: refusal or the keep list, and refuse before keep: a pending decision reads better than a verdict.
PRECEDENCE = {'move': 0, 'refuse': 1, 'keep': 2}


def words(text):
    """A value's words, lower-cased, with a slash read as a space: ``185/65`` is two words."""
    return {part for part in re.sub(r'[/|,;·]+', ' ', str(text or '').lower()).split() if part}


def _applies(rule, lane):
    return not rule.lane or rule.lane == lane


def maximal(lane, value):
    """The table entries naming this value, narrowed to the ones nothing broader explains.

    ``Hiace 2L`` is answered by its own two-word entry and not by ``Hiace``, because the longer entry
    contains the shorter one. What survives the narrowing is what the value actually says.
    """
    found = words(value)
    if not found:
        return []
    hits = [rule for rule in TABLE
            if _applies(rule, lane) and words(rule.value) and words(rule.value) <= found]
    return [rule for rule in hits
            if not any(words(rule.value) < words(other.value) for other in hits)]


def _addition(word):
    """Whether a word a chip adds around a model leaves which model it is alone.

    A count or a unit is a size detail written beside a name — ``Hiace 2.8``, ``Prado 120``,
    ``A54 128GB`` — and the vocabulary decides it rather than a list kept here, so a displacement cannot
    quietly be read as a qualifier.
    """
    return word.replace('.', '').replace('-', '').isdigit() or bool(measure_word(word))


def _naming(rule, value, beside):
    """Whether this chip says the approved model and nothing that could be another one.

    The branch's own words count as said: the path is where the lead already wrote which maker and which
    family the model belongs to, so ``Samsung A15`` moves on the strength of a word the table contains,
    while a chip naming some other maker does not.
    """
    carried = words(rule.value) | words(rule.path) | set(beside)
    return all(_addition(word) or word in carried for word in words(value) - carried)


def _move_rules(lane, value):
    """The approved branches this chip names outright — one for a claim, two for a merged chip."""
    hits = [rule for rule in maximal(lane, value) if rule.kind == 'move']
    kept = []
    for rule in hits:
        # A merged chip explains itself: once ``Prado`` is on the table too, the ``prado`` left over from
        # ``Hiace/Prado`` is not a word the entry failed to account for. ``Hiace Patrol`` keeps one.
        beside = set()
        if len(hits) > 1:
            for other in hits:
                if other is not rule:
                    beside |= words(other.value) | words(other.path)
        if _naming(rule, value, beside):
            kept.append(rule)
    return kept


def move_for(lane, value):
    """The approved claim this value is a fitment for, or ``None``.

    Lane-scoped by design: ``Spark`` is a Tecno handset and a Chevrolet, and an unscoped table would
    answer a vehicle search with a phone case.
    """
    hits = _move_rules(lane, value)
    return hits[0] if len(hits) == 1 else None


def near_move(lane, value):
    """The single approved branch a chip names, even beside other words — ``move_for`` without the test.

    :func:`split_chips` and :func:`partial_move` read the same chips with opposite needs: two branches in
    one entry must be reported together and one branch plus an unknown qualifier must be reported apart,
    so both need the unexplained list and neither should widen ``move_for`` by accident.
    """
    hits = [rule for rule in maximal(lane, value) if rule.kind == 'move']
    return hits[0] if len(hits) == 1 else None


def split_chips(lane, value):
    """The branches one filed value names at once, or ``[]`` when it names at most one.

    ``Hiace/Prado`` in a single chip is two claims and a typist's shorthand, not a decision. Neither
    :func:`move_for` nor ``backfill_variants``' guard acts on it: claiming one half and deleting the chip
    would lose the other, and blocking the variant backfill on a value no command will ever move is a
    deadlock a person has to break at the desk by splitting the entry.
    """
    hits = [rule for rule in maximal(lane, value) if rule.kind == 'move']
    return [rule.path for rule in hits] if len(hits) > 1 else []


def partial_move(lane, value):
    """``(approved branch, the extra words)`` when a chip names one model and something else too.

    ``Hot 40 Pro`` holds the approved ``Hot 40`` plus a word that changes which handset is on the shelf,
    and ``Boxer BM150`` holds an approved motorcycle plus an engine nobody has filed. Neither is a move
    and neither is nothing, so the command reports the branch it declined to claim: the difference
    between a table a curator can trust and one that is silent about the chips it could not use.
    """
    rule = near_move(lane, value)
    if rule is None or rule in _move_rules(lane, value):
        return None
    return rule, sorted(words(value) - words(rule.value) - words(rule.path))


def flag_for(lane, value):
    """The refusal or the confirmed size naming this value — a line on the report, never a write.

    A refusal is answered before a keep so a pending decision is not hidden behind a verdict, and
    ambiguity is fine here: nothing is written either way.
    """
    hits = [rule for rule in maximal(lane, value) if rule.kind != 'move']
    return min(hits, key=lambda rule: PRECEDENCE[rule.kind], default=None)


def fits_itself(row, value):
    """Whether the word names what this row *is* rather than what it fits.

    The catalogue sells the handsets and the engines too: ``Galaxy A15`` and ``Hot 40 Pro`` are rows in
    their own right, so a table matched wherever a word appears would claim a phone fits a phone. A model
    written outside the brackets is the product's own name, and only a person can tell that row from a
    case for one, so the value is left where it is and said out loud.

    It is a same-class comparison and not a proof. A chip reading ``Hiace`` on a row whose own name is
    ``Hiace`` would be an engine sold as a part for one — the row is a vehicle part or an accessory, and
    the vehicle itself is a shop product, not a catalogue row — so the guard answers the overlap that
    actually exists without pretending to read a mechanic's mind about the rest.
    """
    outside = re.sub(r'\([^)]*\)', ' ', str(row.name or ''))
    held = words(outside)
    wanted = words(value)
    return bool(wanted) and wanted <= held


def bracketed_words(name):
    """What a typist wrote inside brackets — where a fit list goes, and the only part of a name read.

    The plain half of a name is the product, not a promise about another product, so it is never a
    source. ``/`` and ``,`` split the bracket because that is how a price list writes a range:
    ``(Samsung A15/A25/A54)`` is three claims filed as one string.
    """
    out = []
    for span in re.findall(r'\(([^)]*)\)', str(name or '')):
        for part in re.split(r'[,;/|·]+', span):
            part = ' '.join(part.split()).strip(' -')
            if part:
                out.append(part)
    return out


def fit_note(source):
    """The note every backfilled claim carries, naming where the value was filed.

    Kept on the claim rather than inferred later: the day a curator wonders whether a fit came from a
    lead's tap or from a backfill, this is the only place that answer survives.
    """
    return f'backfill audit {AUDIT_DAY}, source {source}'


def tree_paths():
    """The approved branch labels, for a report line and for a test that checks nothing else grew."""
    return [' > '.join(node.path) for node in APPROVED_TREE]


def unmatched_moves():
    """``MOVES`` entries naming a branch the approved tree lacks — a typo in this file, caught here.

    Worth a function rather than a comment: a path that names no node makes ``--apply`` skip quietly,
    and the only symptom would be a fitment list that never grew.
    """
    approved = set(tree_paths())
    return [rule for rule in MOVES if rule.path not in approved]
