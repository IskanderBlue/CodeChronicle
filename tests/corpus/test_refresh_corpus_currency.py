"""Tests for ``manage.py refresh_corpus_currency`` and ``scripts/extract_keywords.py``."""

import json
from datetime import date
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command

from core.models import Code, CodeEdition, CorpusCurrency, Regulation
from scripts.extract_keywords import extract_keywords


@pytest.mark.django_db
class TestRefreshCorpusCurrencyCommand:
    def test_creates_corpus_currency_row_and_writes_output(self) -> None:
        CorpusCurrency.objects.all().delete()
        out = StringIO()

        call_command("refresh_corpus_currency", stdout=out)

        assert CorpusCurrency.objects.count() == 1
        assert "CorpusCurrency refreshed:" in out.getvalue()

    def test_updates_existing_row_after_corpus_changes(self) -> None:
        CorpusCurrency.objects.all().delete()
        call_command("refresh_corpus_currency", stdout=StringIO())
        before = CorpusCurrency.objects.get()
        assert before.data_current_to is None

        code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
        edition = CodeEdition.objects.create(
            code=code,
            edition_id="2024",
            year=2024,
            effective_date=date(2024, 1, 1),
        )
        Regulation.objects.create(
            edition=edition,
            reg_id="163/24",
            role=Regulation.Role.BASE,
            effective_date=date(2024, 1, 1),
        )
        Regulation.objects.create(
            edition=edition,
            reg_id="200/26",
            role=Regulation.Role.AMENDMENT,
            effective_date=date(2026, 6, 15),
        )

        out = StringIO()
        call_command("refresh_corpus_currency", stdout=out)

        after = CorpusCurrency.objects.get()
        assert after.pk == before.pk
        assert after.data_current_to == date(2026, 6, 15)
        assert "2026-06-15" in out.getvalue()


def test_extract_keywords_fails_loudly_on_empty_dir(tmp_path: Path) -> None:
    output = tmp_path / "keywords.py"
    with pytest.raises(FileNotFoundError, match="No edition map JSON files"):
        extract_keywords(maps_dir=str(tmp_path), output_path=str(output))
    assert not output.exists()


def test_extract_keywords_fails_loudly_on_corrupt_json_without_overwriting(
    tmp_path: Path,
) -> None:
    maps_dir = tmp_path / "maps"
    maps_dir.mkdir()
    (maps_dir / "good.json").write_text(
        json.dumps({"provisions": [{"versions": [{"keyword_counts": {"fire": 1}}]}]}),
        encoding="utf-8",
    )
    (maps_dir / "bad.json").write_text("{not valid json", encoding="utf-8")

    output = tmp_path / "keywords.py"
    output.write_text("VALID_KEYWORDS = ['sentinel']\n", encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        extract_keywords(maps_dir=str(maps_dir), output_path=str(output))

    assert output.read_text(encoding="utf-8") == "VALID_KEYWORDS = ['sentinel']\n"
