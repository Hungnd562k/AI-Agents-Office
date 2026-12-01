import pytest

from agents_office.roster import ENV_ROSTER


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path, monkeypatch):
    """Không để .office/roster.toml hay biến môi trường trên máy ảnh hưởng tới test."""
    monkeypatch.chdir(tmp_path)
    for var in (ENV_ROSTER, "AGENTS_OFFICE_EVENTS", "AGENTS_OFFICE_AGENT", "AGENTS_OFFICE_TICKET",
                "AGENTS_OFFICE_SESSION_TICKET"):
        monkeypatch.delenv(var, raising=False)
