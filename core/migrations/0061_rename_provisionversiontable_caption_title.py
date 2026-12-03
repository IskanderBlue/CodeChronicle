"""Rename ProvisionVersionTable.caption to title (matching CCM contract)."""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0060_drop_user_stripe_customer_id"),
    ]

    operations = [
        migrations.RenameField(
            model_name="provisionversiontable",
            old_name="caption",
            new_name="title",
        ),
    ]
