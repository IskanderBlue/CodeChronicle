"""Migration 0070 renames a stored value, not only the list of choices."""

from importlib import import_module

import pytest
from django.apps import apps

from core.models import Code, CodeEdition, Regulation

migration = import_module("core.migrations.0070_source_kind_archive_org")


@pytest.mark.django_db
def test_the_stored_rows_get_the_new_value_and_the_reverse() -> None:
    code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
    edition = CodeEdition.objects.create(
        code=code, edition_id="1997", year=1997, effective_date="1998-04-06",
    )
    for reg_id, kind in (("403/97", "archive_gazette"), ("22/98", "elaws")):
        Regulation.objects.create(
            edition=edition, reg_id=reg_id, role="amendment",
            effective_date="1998-04-06", source_kind=kind,
        )

    def kinds() -> set[str]:
        return set(Regulation.objects.values_list("source_kind", flat=True))

    migration.forwards(apps, None)
    assert kinds() == {"archive_org", "elaws"}
    migration.backwards(apps, None)
    assert kinds() == {"archive_gazette", "elaws"}
