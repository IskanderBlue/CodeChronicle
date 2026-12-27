"""Smoke tests for refresh_corpus_currency and scripts/extract_keywords.py."""

import json
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command

from core.models import CorpusCurrency
from scripts.extract_keywords import extract_keywords


@pytest.mark.django_db
def test_refresh_corpus_currency_smoke() -> None:
    out = StringIO()
    call_command("refresh_corpus_currency", stdout=out)

    assert "CorpusCurrency refreshed:" in out.getvalue()
    assert CorpusCurrency.objects.count() == 1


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
