"""Give every product code one owner in the catalogue.

A manufacturer's barcode is unique on the box, so the catalogue should hold it once. Nothing could
say that before: ``MasterProduct.barcode`` is a plain non-unique column guarded by a read-then-write
check, and the code printed on a *size* or a *colour* lives inside a JSON option list, where no index,
no constraint and no lookup reaches it at all — so two rows can each file one box as their own "30L",
and the day a till scans it the answer is a coin toss.

Uniqueness holds from the moment the table exists, so the backfill walks live rows first and lets the
first claim stand rather than colliding with itself; a code two rows already share stays with the row
a merchant can reach, and the other keeps it in its own columns, which is what
``audit_catalog_duplicates --coverage`` counts as a code no claim answers for.
"""
import uuid

import django.db.models.deletion
from django.db import migrations, models


def backfill_codes(apps, schema_editor):
    # Imported here rather than at module height: a migration must not import a model, which would
    # load the app registry before this very migration has run. Both are plain functions over values,
    # so the backfill gathers and folds codes exactly the way the row itself does.
    from apps.products.catalog_fields import catalog_code_key, code_entries_for

    MasterProduct = apps.get_model('products', 'MasterProduct')
    MasterProductCode = apps.get_model('products', 'MasterProductCode')

    taken = set(MasterProductCode.objects.values_list('code_key', flat=True))
    claims = []
    # Live rows claim before switched-off ones, then oldest first: where two rows already share a
    # box, the code has to land on the one a merchant can actually add, or a till scanning it is
    # answered by a row that no shop may see.
    for row in MasterProduct.objects.order_by('-is_active', 'created_at'):
        for code, scope, option in code_entries_for(row.barcode, row.size_options,
                                                    row.colour_options):
            key = catalog_code_key(code)
            if not key or key in taken:
                continue
            taken.add(key)
            claims.append(MasterProductCode(master=row, code=str(code).strip(), code_key=key,
                                           scope=scope, option_value=option))
    if claims:
        MasterProductCode.objects.bulk_create(claims, batch_size=500)


def drop_codes(apps, schema_editor):
    apps.get_model('products', 'MasterProductCode').objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0032_masterproduct_category_link'),
    ]

    operations = [
        migrations.CreateModel(
            name='MasterProductCode',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True,
                                         serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('code', models.CharField(max_length=100)),
                ('code_key', models.CharField(max_length=100, unique=True)),
                ('scope', models.CharField(
                    choices=[('row', 'The product itself'), ('size', 'One size'),
                             ('colour', 'One colour')], default='row', max_length=8)),
                ('option_value', models.CharField(blank=True, default='', max_length=100)),
                ('master', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name='codes',
                    to='products.masterproduct')),
            ],
            options={
                'verbose_name_plural': 'catalogue codes',
                'ordering': ['code'],
            },
        ),
        migrations.RunPython(backfill_codes, drop_codes),
    ]
