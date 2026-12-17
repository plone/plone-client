from .. import MULTI
from .. import PLAIN
from .. import SITE_URL
from . import check_request

import pytest


CASES = [
    (lambda c: c.workflow.get("/doc"), "GET", "/doc/@workflow", [], None),
    (
        lambda c: c.workflow.transition("/doc", "publish"),
        "POST",
        "/doc/@workflow/publish",
        [],
        None,
    ),
    (
        lambda c: c.workflow.transition(
            "/folder",
            "publish",
            comment="Publishing",
            effective="2026-01-21T08:00:00",
            expires="2027-01-21T08:00:00",
            include_children=True,
        ),
        "POST",
        "/folder/@workflow/publish",
        [],
        {
            "comment": "Publishing",
            "effective": "2026-01-21T08:00:00",
            "expires": "2027-01-21T08:00:00",
            "include_children": True,
        },
    ),
    (lambda c: c.history.list("/doc"), "GET", "/doc/@history", [], None),
    (lambda c: c.history.get("/doc", 0), "GET", "/doc/@history/0", [], None),
    (
        lambda c: c.history.revert("/doc", 1),
        "PATCH",
        "/doc/@history",
        [],
        {"version": 1},
    ),
    (lambda c: c.working_copy.get("/doc"), "GET", "/doc/@workingcopy", [], None),
    (lambda c: c.working_copy.create("/doc"), "POST", "/doc/@workingcopy", [], None),
    (
        lambda c: c.working_copy.check_in("/copy_of_doc"),
        "PATCH",
        "/copy_of_doc/@workingcopy",
        [],
        None,
    ),
    (
        lambda c: c.working_copy.delete("/copy_of_doc"),
        "DELETE",
        "/copy_of_doc/@workingcopy",
        [],
        None,
    ),
]


@pytest.mark.parametrize("call,method,path,params,body", CASES)
def test_requests(client, site, call, method, path, params, body):
    call(client)
    check_request(site, method, path, params, body)


def test_chain_reads_workflow(client, site):
    site.add("GET", "/doc/@workflow", PLAIN)
    client.workflow.chain("/doc")
    check_request(site, "GET", "/doc/@workflow", [], None)


def test_chain_with_additional_workflows(client, site):
    site.add("GET", "/member-profile/@workflow", MULTI)
    assert client.workflow.chain("/member-profile") == MULTI["chain"]


def test_chain_without_additional_workflows(client, site):
    site.add("GET", "/plain-doc/@workflow", PLAIN)
    assert client.workflow.chain("/plain-doc") == [
        {
            "workflow_id": None,
            "title": None,
            "state_variable": "review_state",
            "state": PLAIN["state"],
            "transitions": PLAIN["transitions"],
            "history": PLAIN["history"],
        }
    ]


def test_chain_same_shape_on_both_sites(client, site):
    site.add("GET", "/plain-doc/@workflow", PLAIN)
    site.add("GET", "/member-profile/@workflow", MULTI)
    plain = client.workflow.chain("/plain-doc")
    multi = client.workflow.chain("/member-profile")
    assert {frozenset(entry) for entry in plain + multi} == {frozenset(plain[0])}


#: ``@workflow`` of an Image on Plone 6.1, which follows no workflow.
NO_WORKFLOW = {
    "@id": f"{SITE_URL}/image/@workflow",
    "history": [],
    "state": {"id": "", "title": ""},
    "transitions": [],
}


@pytest.mark.parametrize("answer", [NO_WORKFLOW, {}, {"state": None}])
def test_chain_without_workflow(client, site, answer):
    site.add("GET", "/image/@workflow", answer)
    assert client.workflow.chain("/image") == []
