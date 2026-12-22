"""Change the clause keys and values in the stored JSON, so the pages stay correct before the next load.

This is a migration of its own because PostgreSQL refuses to alter a table in
a transaction that has changed its rows.
"""

from typing import Any

from django.db import migrations
from django.db.models import Q

_KEYS = {
    "clause": "reg_clause",
    "commencement_clause": "commencement_reg_clause",
    "resolved_clauses": "resolved_reg_clauses",
    "clause_id": "reg_clause_id",
    "clause_text": "reg_clause_text",
    "clauses": "reg_clauses",
}
_SCOPES = ("strike_scope", "add_scope", "add_anchor")


def _convert(value: Any, keys: dict[str, str], old: str, new: str) -> Any:
    if isinstance(value, list):
        return [_convert(v, keys, old, new) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for key, item in value.items():
        if key == "target_level" and item == old:
            item = new
        elif key in _SCOPES and isinstance(item, str):
            for head in ("before_", "at_end_of_", "replace_", "last_"):
                if item.startswith(f"{head}{old}"):
                    item = f"{head}{new}{item[len(head) + len(old):]}"
        else:
            item = _convert(item, keys, old, new)
        out[keys.get(key, key)] = item
    return out


def _rewrite(apps: Any, keys: dict[str, str], old: str, new: str) -> None:
    reg_clause = apps.get_model("core", "RegClause")
    reg_clause.objects.filter(target_level=old).update(target_level=new)
    apps.get_model("core", "CodeEditionProvision").objects.filter(level=old).update(level=new)
    for model, fields in (
        (reg_clause, ("directives", "amended_by", "commencement")),
        (apps.get_model("core", "Regulation"), ("commencement",)),
    ):
        for field in fields:
            rows = []
            for row in model.objects.exclude(Q(**{f"{field}__isnull": True})).iterator():
                value = getattr(row, field)
                converted = _convert(value, keys, old, new)
                if converted != value:
                    setattr(row, field, converted)
                    rows.append(row)
            model.objects.bulk_update(rows, [field], batch_size=500)


def forwards(apps: Any, schema_editor: Any) -> None:
    _rewrite(apps, _KEYS, "clause", "code_clause")


def backwards(apps: Any, schema_editor: Any) -> None:
    _rewrite(apps, {new: old for old, new in _KEYS.items()}, "code_clause", "clause")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0064_say_which_clause"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
