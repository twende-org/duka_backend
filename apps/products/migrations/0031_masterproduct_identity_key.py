"""Write the folded identity onto every catalogue row, then let the database hold it.

``catalog_name_clash`` answered "is this product already filed?" by scanning names for a
shared word and folding each one it found. Correct, and unmaintainable at scale: it reads
every row whose name might match, so a filing at the desk costs a scan of the whole
catalogue and grows with it. This stores the folded answer in ``identity_key``, which the
guard then reads from an index.

The rule arrives after the data, in this order, because the failure mode is a deploy that
stops halfway: a unique constraint added over rows that already collide fails inside
``migrate``, with the app containers not yet started. ``audit_catalog_duplicates`` read
clean on production (222 rows, 0 clashes) before this was written, and the constraint is
partial — a rejected row does not hold a product hostage, the same way the guard has always
let a curator re-file one a lead turned down.
"""
from django.db import migrations, models
from django.db.models import Q


def backfill_identity(apps, schema_editor):
    # Imported here rather than at module height: a migration must not import a model, which
    # would load the app registry before this very migration has run.
    from apps.products.catalog_fields import catalog_identity

    MasterProduct = apps.get_model('products', 'MasterProduct')
    rows = list(MasterProduct.objects.all())
    for row in rows:
        row.identity_key = catalog_identity(row.brand, row.name)
    if rows:
        MasterProduct.objects.bulk_update(rows, ['identity_key'], batch_size=500)


def clear_identity(apps, schema_editor):
    apps.get_model('products', 'MasterProduct').objects.all().update(identity_key='')


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0030_alter_catalogedit_action'),
    ]

    operations = [
        migrations.AddField(
            model_name='masterproduct',
            name='identity_key',
            field=models.CharField(blank=True, db_index=True, default='', max_length=400),
        ),
        migrations.RunPython(backfill_identity, clear_identity),
        migrations.AddConstraint(
            model_name='masterproduct',
            constraint=models.UniqueConstraint(
                fields=['identity_key'],
                condition=~Q(review_status='rejected') & ~Q(identity_key=''),
                name='uniq_master_identity_while_not_rejected',
            ),
        ),
    ]
