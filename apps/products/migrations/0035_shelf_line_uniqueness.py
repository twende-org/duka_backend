"""Refuse a shop holding one bucket twice, in the database rather than by good intentions.

The tap has aimed at the shelf it should restock since sizes landed, and the folded keys added one
migration ago made that aim a query instead of a walk. Aiming is not promising: two reps tapping the
same bucket a second apart both find nothing, both start a line, and the shop now has two rows of
stock for one product. The till says 4 where there are 6, and neither row looks wrong on its own.
So the rule goes in the table, where a second writer cannot talk its way past it.

The condition is the interesting part. ``is_active`` keeps the rule off retired lines, because
re-tapping after a soft delete is meant to start a fresh shelf — the behaviour the merchant sees
today. A missing ``master_product`` keeps it off a shop's hand-typed rows, which have no catalogue
line to duplicate. And deliberately nothing keeps it off a shelf with no size and no colour: a shop
carrying one family twice is the same mistake whether or not anybody named the variant, and the
blank keys are how a row that predates this package reads.

Before it, a check that says what it found. A ``UniqueConstraint`` added over rows that already
collide fails inside ``migrate`` with the containers not yet started, and the database's own message
names four columns and no product. This prints the pairs instead, so a deploy that has to be held is
held with an instruction in it rather than a stack trace.
"""
from django.db import migrations, models
from django.db.models import Count, Q


def assert_no_split_shelves(apps, schema_editor):
    """Stop the migration, out loud, on any shop already holding one bucket twice."""
    Product = apps.get_model('products', 'Product')
    # Grouped on the ids and named in the same read. ``Min('pk')`` to pick a line to name would be
    # one aggregate shorter, but a shelf's pk is a UUID and Postgres has no ``min(uuid)`` — the
    # SQLite the suite runs on does, so that version passes here and aborts the deploy there.
    split = list(Product.objects.filter(
        is_active=True,
    ).exclude(master_product__isnull=True).values(
        'shop', 'master_product', 'size_key', 'colour_key',
        'shop__name', 'master_product__name',
    ).annotate(held=Count('pk')).filter(held__gt=1).order_by('-held'))
    if not split:
        return
    # The columns the rule reads are a uuid and a folded key, which is nobody's idea of an
    # instruction. One line is named from the shop and the catalogue row a merchant would say.
    named = '; '.join(
        f"{group['shop__name']} holds {group['master_product__name']} "
        f'as "{group["size_key"] or group["colour_key"] or "unnamed"}" on {group["held"]} live lines'
        for group in split[:5])
    raise RuntimeError(
        f'{len(split)} shop/row/variant combination{"s are" if len(split) > 1 else " is"} held on '
        f'more than one live shelf, so the uniqueness rule cannot land yet: {named}. Merge each pair '
        'onto one line (the stock moves with it) or retire the extra with is_active=False, then run '
        'migrate again. `python manage.py audit_catalog_duplicates --coverage` lists them.')


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0034_shelf_variant_keys'),
    ]

    operations = [
        migrations.RunPython(assert_no_split_shelves, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='product',
            constraint=models.UniqueConstraint(
                fields=['shop', 'master_product', 'size_key', 'colour_key'],
                condition=Q(is_active=True) & ~Q(master_product__isnull=True),
                name='uniq_shelf_line_per_shop_row_and_variant',
            ),
        ),
    ]
