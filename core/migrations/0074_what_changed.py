from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0073_saved_permit'),
    ]

    operations = [
        migrations.AddField(
            model_name='codeeditionprovisionversion',
            name='changed',
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='codeeditionprovisionversion',
            name='changed_unknown',
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='provisionmapping',
            name='changed',
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='provisionmapping',
            name='changed_unknown',
            field=models.JSONField(blank=True, null=True),
        ),
    ]
