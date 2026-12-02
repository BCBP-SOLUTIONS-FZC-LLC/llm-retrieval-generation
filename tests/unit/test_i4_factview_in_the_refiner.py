"""The Worker Pool passes ``load_facts`` results (``FactView``) to ``refine_instruction``
(its FC-18): the refiner reads ``superseded_at`` and ``established_by_section_id``."""

from __future__ import annotations

from uuid import uuid4

from llm_models.workers import FactView
from rag.domain.generation import instruction


def test_a_conflict_against_a_fact_view_names_the_section_that_established_it() -> None:
    section = uuid4()
    facts = [FactView("client", "Acme Ltd", section)]
    found = instruction.validate_conflict(
        {"fact_key": "client", "instruction_value": "Beta Corp"}, facts
    )
    assert found is not None
    assert found.established_by_section_id == section
    assert found.established_value == "Acme Ltd"


def test_a_fact_view_is_always_current_and_an_equal_value_is_no_conflict() -> None:
    f = FactView("year", "2027", uuid4())
    assert f.superseded_at is None
    assert (
        instruction.validate_conflict({"fact_key": "year", "instruction_value": " 2027 "}, [f])
        is None
    )
