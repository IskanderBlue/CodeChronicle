from datetime import date
from unittest.mock import patch

import pytest

from core.models import (
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    ProvinceCode,
)
from search.engine import execute_search
from search.llm.llm_parser import ParserUnavailableError
from search.service import run_search


def _create_obc_fixtures():
    """Create OBC system with provisions for ON province."""
    obc = Code.objects.create(code="OBC", display_name="Ontario Building Code")
    ProvinceCode.objects.create(province="ON", code=obc)

    obc_edition = CodeEdition.objects.create(
        code=obc,
        edition_id="2024",
        year=2024,
        effective_date=date(2024, 1, 1),
    )

    obc_provision = CodeEditionProvision.objects.create(
        edition=obc_edition,
        provision_id="3.1.1.1",
        level=CodeEditionProvision.Level.ARTICLE,
        division="B",
    )
    CodeEditionProvisionVersion.objects.create(
        provision=obc_provision,
        version=0,
        effective_date=date(2024, 1, 1),
        title="Fire Safety",
        html="<p>OBC content</p>",
        keyword_counts={"fire": 1},
    )

    return obc, obc_edition


@pytest.mark.django_db
def test_execute_search_basic():
    """Test search resolution with real DB fixtures."""
    _create_obc_fixtures()

    params = {"date": "2024-01-01", "keywords": ["fire"], "province": "ON"}
    response = execute_search(params)

    assert "OBC_2024" in response["applicable_codes"]
    assert len(response["results"]) > 0
    assert response["results"][0]["id"] == "3.1.1.1"

    obc_result = next(r for r in response["results"] if r["code_edition"] == "OBC_2024")
    assert obc_result["html_content"] == "<p>OBC content</p>"


@pytest.mark.django_db
def test_execute_search_doors_fire_safety():
    """Test that a realistic query for doors/fire/safety in ON finds OBC results."""
    obc = Code.objects.create(code="OBC", display_name="Ontario Building Code")
    ProvinceCode.objects.create(province="ON", code=obc)

    obc_edition = CodeEdition.objects.create(
        code=obc,
        edition_id="2024",
        year=2024,
        effective_date=date(2024, 1, 1),
    )

    # OBC provisions
    obc_p1 = CodeEditionProvision.objects.create(
        edition=obc_edition,
        provision_id="3.1.8.1",
        level=CodeEditionProvision.Level.ARTICLE,
        division="B",
    )
    CodeEditionProvisionVersion.objects.create(
        provision=obc_p1,
        version=0,
        effective_date=date(2024, 1, 1),
        title="Fire Separations",
        keyword_counts={"fire": 1, "separations": 1},
    )
    obc_p2 = CodeEditionProvision.objects.create(
        edition=obc_edition,
        provision_id="3.1.8.5",
        level=CodeEditionProvision.Level.ARTICLE,
        division="B",
    )
    CodeEditionProvisionVersion.objects.create(
        provision=obc_p2,
        version=0,
        effective_date=date(2024, 1, 1),
        title="Fire-Rated Doors",
        keyword_counts={"fire": 1, "doors": 1},
    )

    params = {
        "date": "2026-02-05",
        "keywords": ["doors", "fire", "safety"],
        "province": "ON",
    }
    response = execute_search(params)

    assert response["result_count"] > 0
    assert len(response["results"]) > 0
    assert "OBC_2024" in response["applicable_codes"]


@pytest.mark.django_db
def test_execute_search_no_codes():
    """Test when no codes are found — province has no ProvinceCode mapping."""
    params = {"date": "1950-01-01", "keywords": ["fire"], "province": "XX"}

    response = execute_search(params)

    assert response["results"] == []
    assert response["result_count"] == 0


class TestRunSearchErrorSanitization:
    @patch("search.service.parse_user_query")
    def test_parser_unavailable_error_is_sanitized(self, mock_parse):
        mock_parse.side_effect = ParserUnavailableError(
            "ANTHROPIC_API_KEY rejected: sk-ant-secret-key"
        )
        result = run_search("fire separation")

        assert result["success"] is False
        assert result["not_charged"] is True
        assert result["error"] == "Search is temporarily unavailable. Please try again."
        assert "sk-ant-secret-key" not in result["error"]
        assert "ANTHROPIC_API_KEY" not in result["error"]

    @patch("search.service.parse_user_query")
    def test_unexpected_exception_is_sanitized_and_charged(self, mock_parse):
        mock_parse.side_effect = RuntimeError("db connection failed on 10.0.0.5")
        result = run_search("fire separation")

        assert result["success"] is False
        assert result["not_charged"] is False
        assert (
            result["error"]
            == "An unexpected error occurred while searching. Please try again."
        )
        assert "10.0.0.5" not in result["error"]

    @patch("search.service.parse_user_query")
    def test_nul_character_is_refused_before_parse(self, mock_parse):
        result = run_search("fire\x00separation")

        mock_parse.assert_not_called()
        assert result["success"] is False
        assert result["not_charged"] is True
        assert "control character" in result["error"]

    @patch("search.service.execute_search")
    @patch("search.service.parse_user_query")
    def test_post_parse_unexpected_exception_is_charged(self, mock_parse, mock_execute):
        mock_parse.return_value = {"date": "2020-01-01", "keywords": ["fire"], "province": "ON"}
        mock_execute.side_effect = RuntimeError("post-parse failure")
        result = run_search("fire separation")

        assert result["success"] is False
        assert result["not_charged"] is False

    @patch("search.service.parse_user_query")
    def test_user_facing_value_error_is_preserved(self, mock_parse):
        mock_parse.side_effect = ValueError("Could not identify building code keywords.")
        result = run_search("asdfghjkl")

        assert result["success"] is False
        assert result["not_charged"] is False
        assert "Could not identify building code keywords." in result["error"]
