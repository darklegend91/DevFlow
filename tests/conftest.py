import pytest


@pytest.fixture(autouse=True)
def stdio_for_unit_tests(monkeypatch):
    monkeypatch.setenv("DEVFLOW_TRANSPORT", "stdio")
