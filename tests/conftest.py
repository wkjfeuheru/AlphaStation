"""Test process composition; concrete I/O remains controlled by fixtures."""
from finance_multiagent.composition.agents import initialize

initialize()


import pytest

@pytest.fixture(autouse=True)
def configured_process_services():
    # Resource lifecycle tests may shut the process binding down; each test
    # starts at the same explicit composition boundary as a worker or API.
    initialize()

pytest_plugins = ["support.stores"]
