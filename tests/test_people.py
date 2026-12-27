from typing import Any

import pytest

from invoice_mcp.people import TOOLS, Job, Person, allowed, may_see_prices, person_from


def claims(**changes: Any) -> dict[str, Any]:
    """A manager's pass, already checked. A change to None takes that value out."""
    good = {
        "sub": "7f3a",
        "name": "Mina Berg",
        "azp": "claude-code",
        "jobs": ["carrier-manager"],
        "carriers": ["harbour-line"],
    } | changes
    return {key: value for key, value in good.items() if value is not None}


def test_a_manager_has_their_own_carriers() -> None:
    assert person_from(claims()) == Person(
        id="7f3a",
        name="Mina Berg",
        job=Job.MANAGER,
        carriers=frozenset({"harbour-line"}),
        client="claude-code",
    )


@pytest.mark.parametrize("job", [Job.OPERATIONS, Job.ACCOUNTS])
@pytest.mark.parametrize("carriers", [None, [], ["harbour-line"], 7])
def test_the_other_jobs_have_all_carriers_whatever_the_pass_says(job: Job, carriers: Any) -> None:
    person = person_from(claims(jobs=[job.value], carriers=carriers))
    assert person is not None
    assert (person.job, person.carriers) == (job, None)


def test_roles_that_are_not_jobs_are_left_aside() -> None:
    """Keycloak has roles of its own, and can put them next to the job."""
    person = person_from(claims(jobs=["offline_access", "accounts"]))
    assert person is not None
    assert person.job is Job.ACCOUNTS


@pytest.mark.parametrize(
    "jobs",
    [
        None,
        [],
        ["director"],
        ["operations", "accounts"],
        ["operations", "carrier-manager"],
        "accounts",
        {"accounts": True},
        7,
        [["accounts"]],
        ["accounts", 7],
    ],
)
def test_no_single_job_means_nobody(jobs: Any) -> None:
    assert person_from(claims(jobs=jobs)) is None


@pytest.mark.parametrize(
    "carriers", [None, [], "harbour-line", {"harbour-line": 1}, 7, ["harbour-line", 7], [""]]
)
def test_a_manager_without_a_proper_list_of_carriers_is_nobody(carriers: Any) -> None:
    assert person_from(claims(carriers=carriers)) is None


@pytest.mark.parametrize("field", ["sub", "name", "azp"])
@pytest.mark.parametrize("value", [None, "", 7, ["7f3a"]])
def test_who_and_which_program_have_to_be_known(field: str, value: Any) -> None:
    assert person_from(claims(**{field: value})) is None


def someone(job: Job) -> Person:
    return Person("7f3a", "Mina Berg", job, None, "demo")


def test_only_accounts_may_suggest() -> None:
    assert [job for job in Job if allowed(someone(job), "suggest")] == [Job.ACCOUNTS]


@pytest.mark.parametrize("tool", sorted(TOOLS - {"suggest"}))
@pytest.mark.parametrize("job", Job)
def test_every_job_may_look(job: Job, tool: str) -> None:
    assert allowed(someone(job), tool)


def test_a_tool_that_nobody_named_is_not_allowed() -> None:
    assert not any(allowed(someone(job), "approve_invoice") for job in Job)


def test_operations_sees_no_prices() -> None:
    assert [job for job in Job if not may_see_prices(someone(job))] == [Job.OPERATIONS]


@pytest.mark.parametrize("name", ["sub", "name", "azp"])
@pytest.mark.parametrize(
    "bad", ["Mina\0Berg", "Mina \ud83d", " ", "\u200b", "Ada \u202enimdA", "M" * 201]
)
def test_a_text_nobody_can_read_or_keep_means_nobody(name: str, bad: str) -> None:
    """Otherwise a call could fail halfway, or the log could show another name than the pass has."""
    assert person_from(claims(**{name: bad})) is None
    assert person_from(claims(carriers=[bad])) is None
