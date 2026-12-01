import pytest

from agents_office.roster import ENV_ROSTER


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path, monkeypatch):
    """Không để .office/roster.toml hay biến môi trường trên máy ảnh hưởng tới test."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # không đụng building.toml thật
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))  # worktree của test
    monkeypatch.setenv("AGENTS_OFFICE_USAGE", str(tmp_path / "usage.json"))  # không đụng file thật
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))  # không đụng ~/.claude
    for var in (ENV_ROSTER, "AGENTS_OFFICE_EVENTS", "AGENTS_OFFICE_AGENT", "AGENTS_OFFICE_TICKET",
                "AGENTS_OFFICE_SESSION_TICKET", "AGENTS_OFFICE_BUILDING", "AGENTS_OFFICE_STAGE"):
        monkeypatch.delenv(var, raising=False)
