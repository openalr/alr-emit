"""The README says what the Data Health screen shows."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_readme_describes_the_data_health_screen():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    start = text.index("## The dashboard's Data Health screen")
    paragraph = text[start:].split("\n## ", 1)[0]
    assert "ordered by the spend at stake" in " ".join(paragraph.split())
    assert "per basis" in paragraph
    assert "never added" in paragraph
    assert "drill-down" in paragraph
    assert "incomplete" in paragraph
    assert "missing, with its dollars" not in paragraph
    assert "Data health" not in text
