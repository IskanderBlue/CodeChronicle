"""Say which clause each name means: a reg-clause or a code-clause (matching the CCM contract).

A reg-clause is a numbered unit of an amending regulation.  A code-clause is a
lettered unit of the building code.  0065 changes the stored rows.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0063_remove_regulation_source_pages"),
    ]

    operations = [
        # A constraint or an index on a renamed column goes first and comes back
        # under its new name: ``RenameField`` does not change its field list.
        migrations.RemoveConstraint("regulationclause", "clause_regulation_clause_id_unique"),
        migrations.RemoveConstraint("codeeditionprovisionversionclause", "version_clause_unique"),
        migrations.RemoveIndex("codeeditionprovisionversionclause", "code_editio_clause__47a4d3_idx"),
        migrations.RenameModel("RegulationClause", "RegClause"),
        migrations.RenameModel("CodeEditionProvisionVersionClause", "CodeEditionProvisionVersionRegClause"),
        migrations.AlterModelTable("regclause", "reg_clauses"),
        migrations.AlterModelTable("codeeditionprovisionversionregclause", "code_edition_provision_version_reg_clauses"),
        migrations.RenameField("regclause", "clause_id", "reg_clause_id"),
        migrations.RenameField("regclause", "clause_text", "reg_clause_text"),
        migrations.RenameField("regclause", "parent_clause", "parent_reg_clause"),
        migrations.RenameField("codeeditionprovisionversionregclause", "clause", "reg_clause"),
        migrations.RenameField("codeeditionprovisionversion", "contributing_clauses", "contributing_reg_clauses"),
        migrations.AlterField(
            model_name="regclause",
            name="regulation",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="reg_clauses",
                to="core.regulation",
            ),
        ),
        migrations.RenameIndex(
            "regclause", new_name="reg_clauses_regulat_1621f0_idx", old_name="regulation__regulat_569b65_idx",
        ),
        migrations.RenameIndex(
            "regclause", new_name="reg_clauses_target__e952e0_idx", old_name="regulation__target__e9fb7f_idx",
        ),
        migrations.AddIndex(
            "codeeditionprovisionversionregclause",
            models.Index(fields=["reg_clause"], name="code_editio_reg_cla_c8a52c_idx"),
        ),
        migrations.AddConstraint(
            "regclause",
            models.UniqueConstraint(fields=("regulation", "reg_clause_id"), name="reg_clause_id_unique"),
        ),
        migrations.AddConstraint(
            "codeeditionprovisionversionregclause",
            models.UniqueConstraint(fields=("version", "reg_clause"), name="version_reg_clause_unique"),
        ),
    ]
