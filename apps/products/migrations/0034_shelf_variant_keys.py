"""Write a shelf's variant as a key, so a tap can be answered from an index.

``Product.size`` and ``Product.color`` hold the rep's own spelling, which is what a receipt and a
picker should show. It is a poor thing to match on: the tap that restocks a shelf folds every size
and colour of that family in Python to decide whether "20 Litres" and the "20L" being tapped are one
bucket. Correct, and a walk over the shop's rows per line of a bulk tap — and it left the answer with
no shape a database rule could hold, so nothing anywhere refused a shop that ended up with two rows
of stock for one bucket.

These two columns are that folded answer, kept fresh by the row's own ``save()``. The uniqueness rule
that wants to sit on them arrives in the migration after this one, and deliberately so: a constraint
added over shops that already split a shelf fails inside ``migrate`` with the containers not yet
started, so ``audit_catalog_duplicates --coverage`` now counts the splits first and says the number
out loud.
"""
from django.db import migrations, models


def backfill_variant_keys(apps, schema_editor):
    # Imported here rather than at module height: a migration must not import a model, which would
    # load the app registry before this very migration has run. This one is a plain function over
    # values, so a shelf is keyed exactly the way the tap will read it.
    from apps.products.catalog_fields import variant_key_part

    Product = apps.get_model('products', 'Product')
    # One pass over the merchants' own product table, reading only the columns this writes: a
    # warehouse's shelves carry prices and images nobody here needs, and the pass runs inside a
    # deploy. Rows already keyed are skipped, so the migration is safe to re-run.
    rows = []
    for product in Product.objects.only(
            'id', 'size', 'color', 'size_key', 'colour_key').iterator(chunk_size=500):
        size_key = variant_key_part(product.size or '')
        colour_key = variant_key_part(product.color or '')
        if (product.size_key, product.colour_key) == (size_key, colour_key):
            continue
        product.size_key, product.colour_key = size_key, colour_key
        rows.append(product)
    if rows:
        Product.objects.bulk_update(rows, ['size_key', 'colour_key'], batch_size=500)


def clear_variant_keys(apps, schema_editor):
    apps.get_model('products', 'Product').objects.all().update(size_key='', colour_key='')


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0033_masterproduct_codes'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='colour_key',
            field=models.CharField(blank=True, db_index=True, default='', max_length=100),
        ),
        migrations.AddField(
            model_name='product',
            name='size_key',
            field=models.CharField(blank=True, db_index=True, default='', max_length=100),
        ),
        migrations.RunPython(backfill_variant_keys, clear_variant_keys),
    ]
