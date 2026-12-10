import pytest


@pytest.fixture(autouse=True)
def _runs_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("PETRIFLOW_RUNS_DIR", str(tmp_path / "petriflow_runs"))
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "bpmn_runs"))
