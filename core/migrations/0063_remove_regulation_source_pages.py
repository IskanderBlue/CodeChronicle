"""Remove Regulation.source_pages (matching CCM contract).

CCM never wrote ``regulations[].source_pages``, so every row holds null.
The page of a clause is ``RegulationClause.page``.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0062_rename_regulation_source_pdf_source_doc"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="regulation",
            name="source_pages",
        ),
    ]
