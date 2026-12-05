"""Rename Regulation.source_pdf to source_doc (matching CCM contract).

The field also holds an e-Laws filing (``<filing>.html``), not only a
gazette PDF.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0061_rename_provisionversiontable_caption_title"),
    ]

    operations = [
        migrations.RenameField(
            model_name="regulation",
            old_name="source_pdf",
            new_name="source_doc",
        ),
    ]
