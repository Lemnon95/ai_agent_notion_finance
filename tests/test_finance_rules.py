from pathlib import Path

from app.finance_rules import load_poker_hints


def test_missing_rules_file_gives_no_hints(tmp_path: Path) -> None:
    assert load_poker_hints(tmp_path / "missing.toml") == ()


def test_poker_hints_are_read_from_checks_section(tmp_path: Path) -> None:
    path = tmp_path / "rules.toml"
    path.write_text('[checks]\npoker_hints = ["sito poker", "torneo"]\n', encoding="utf-8")

    assert load_poker_hints(path) == ("sito poker", "torneo")


def test_rules_file_without_checks_gives_no_hints(tmp_path: Path) -> None:
    path = tmp_path / "rules.toml"
    path.write_text('[savings]\nmonthly_goal = "300.00"\n', encoding="utf-8")

    assert load_poker_hints(path) == ()


def test_review_excludes_are_read_from_checks_section(tmp_path: Path) -> None:
    from app.finance_rules import load_review_excludes

    path = tmp_path / "rules.toml"
    path.write_text('[checks]\nreview_exclude = ["corso", "vacanza"]\n', encoding="utf-8")

    assert load_review_excludes(path) == ("corso", "vacanza")
    assert load_review_excludes(tmp_path / "missing.toml") == ()
