import pytest

from guarded_tools.domain import local, seeded_clinic
from guarded_tools.ledger import TurnFacts
from guarded_tools.orchestrator import new_session
from guarded_tools.tools import ToolContext


@pytest.fixture
def clinic():
    return seeded_clinic()


@pytest.fixture
def session():
    return new_session("sess-test", "cust-1001")


@pytest.fixture
def facts(clinic):
    return TurnFacts(now=clinic.clock.now())


@pytest.fixture
def ctx(clinic, session, facts):
    return ToolContext(clinic=clinic, session=session, facts=facts)


TUE = "2026-03-03"
TUE_10 = local(2026, 3, 3, 10, 0)
