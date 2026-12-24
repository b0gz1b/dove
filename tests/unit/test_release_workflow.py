from pathlib import Path

WORKFLOW = Path(__file__).parents[2] / ".github" / "workflows" / "release.yml"


def test_version_tags_do_not_move_latest():
    """Production follows `latest`, which only `main` may move (#202)."""
    lines = [line.strip() for line in WORKFLOW.read_text(encoding="utf-8").splitlines()]
    assert "flavor: latest=false" in lines
    assert "type=raw,value=latest,enable={{is_default_branch}}" in lines
