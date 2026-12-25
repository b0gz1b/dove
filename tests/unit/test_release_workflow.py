from pathlib import Path

WORKFLOW = Path(__file__).parents[2] / ".github" / "workflows" / "release.yml"


def test_version_tags_do_not_move_latest():
    """Production follows `latest`, which only `main` may move (#202)."""
    lines = [line.strip() for line in WORKFLOW.read_text(encoding="utf-8").splitlines()]
    assert "flavor: latest=false" in lines
    assert "type=raw,value=latest,enable={{is_default_branch}}" in lines


def test_every_build_of_main_can_be_downloaded_again():
    """Without its own tag, a build is hard to find once `latest` has moved (#203)."""
    lines = [line.strip() for line in WORKFLOW.read_text(encoding="utf-8").splitlines()]
    assert "type=sha,format=long,enable={{is_default_branch}}" in lines
