"""Add the HTML form of a table title.

The rows already loaded get their plain title, escaped, so no title is blank
before the next load of the edition.
"""

from html import escape

from django.db import migrations, models


def fill_title_html(apps, schema_editor):
    table_model = apps.get_model("core", "ProvisionVersionTable")
    batch = []
    for table in table_model.objects.exclude(title="").only("pk", "title").iterator(2000):
        table.title_html = escape(table.title, quote=False)
        batch.append(table)
    table_model.objects.bulk_update(batch, ["title_html"], batch_size=1000)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0068_regulation_revision"),
    ]

    operations = [
        migrations.AddField(
            model_name="provisionversiontable",
            name="title_html",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.RunPython(fill_title_html, migrations.RunPython.noop),
    ]
