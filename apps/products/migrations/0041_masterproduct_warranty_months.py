"""Give a warranty a number beside its sentence.

``default_warranty`` holds prose — "12 months warranty", "1 year", "mwaka 1" — which is what a
merchant repeats to a customer, and what a filter cannot read. Ask a curator which rows carry at
least a year and the only answer is a text search for digits, and the day the desk starts filing the
maker and the fit from a spreadsheet it needs to know how long the promise runs without a person
reading every cell.

Nullable rather than ``0`` by default: a sack of cement has no warranty, and a zero on its row would
be a claim that it has one and that it is worthless. The prose stays, so nothing a shop already
carries changes wording.

The ``requested`` label widens in the same step because the entry it names no longer describes only
a shop's size question — the filing desk asks here too, for a maker and for a fit — and a choice list
that misdescribes its own rows is how the next person files the new kind somewhere else.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0040_fitment'),
    ]

    operations = [
        migrations.AddField(
            model_name='masterproduct',
            name='warranty_months',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='catalogedit',
            name='action',
            field=models.CharField(
                choices=[
                    ('created', 'Created'), ('edited', 'Edited'), ('published', 'Published'),
                    ('rejected', 'Rejected'), ('retired', 'Switched off'), ('restored', 'Restored'),
                    ('requested', 'Asked for a word the catalogue lacks'),
                ],
                max_length=12,
            ),
        ),
    ]
