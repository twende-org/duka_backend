"""Give a fit an address, so "what fits a Hiace" becomes a question the database can answer.

Nothing holds that pair today. The rehearsal database carries 26 size entries that are not sizes,
under 14 distinct model names — Masuma files ``Hiace``, ``Prado`` and ``Canter`` inside
``size_options``, TVS files ``Boxer``, ``Super Series`` and ``Ax100`` there — and no product name or
attribute answer names a model at all. So a till or a picker can filter a row by its size text while
nothing can list the products for a bike: searching "Hiace" returns the rows that happen to spell it,
and a ``Brake Shoe Front`` is invisible to it however exactly it fits.

Additive: no existing column is touched, ``size_options`` keeps every entry it holds today, and no
fit is inferred from it. That list carries ``XL``, ``38T`` and ``A-32`` beside genuine model codes,
which is why pulling fits out of it needs a person reading each lane rather than a migration. What
lands here is the tree (make → model → engine, or make → device) and the join pointing catalogue rows
at it.

Uniqueness is per parent, plus a separate rule for the roots: Postgres and SQLite both treat a NULL
parent as distinct, so without it the top of the tree — the makes typed most — would be filed twice.
"""

import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0039_brands'),
    ]

    operations = [
        migrations.CreateModel(
            name='FitmentTarget',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('target_type', models.CharField(choices=[('make', 'Make'), ('model', 'Model'), ('engine', 'Engine'), ('device', 'Device'), ('other', 'Other')], default='other', max_length=8)),
                ('name', models.CharField(max_length=120)),
                ('name_key', models.CharField(db_index=True, max_length=240)),
                ('is_active', models.BooleanField(default=True)),
                ('sort_order', models.IntegerField(default=0)),
                ('parent', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='children', to='products.fitmenttarget')),
                ('section', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='fitment_targets', to='products.catalogsection')),
            ],
            options={
                'verbose_name': 'fitment target',
                'verbose_name_plural': 'fitment targets',
                'ordering': ['sort_order', 'name'],
            },
        ),
        migrations.CreateModel(
            name='MasterProductCompatibility',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('fit_note', models.TextField(blank=True)),
                ('is_verified', models.BooleanField(default=False)),
                ('fitment_target', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='compatible_products', to='products.fitmenttarget')),
                ('master_product', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='fitments', to='products.masterproduct')),
            ],
            options={
                'verbose_name': 'product fit',
                'verbose_name_plural': 'product fits',
                'ordering': ['-created_at'],
            },
        ),
        migrations.AddConstraint(
            model_name='fitmenttarget',
            constraint=models.UniqueConstraint(fields=('parent', 'target_type', 'name_key'), name='uniq_fitment_child_per_parent'),
        ),
        migrations.AddConstraint(
            model_name='fitmenttarget',
            constraint=models.UniqueConstraint(condition=models.Q(('parent__isnull', True)), fields=('target_type', 'name_key'), name='uniq_fitment_root_per_type'),
        ),
        migrations.AddConstraint(
            model_name='masterproductcompatibility',
            constraint=models.UniqueConstraint(fields=('master_product', 'fitment_target'), name='uniq_fit_product_target'),
        ),
    ]
