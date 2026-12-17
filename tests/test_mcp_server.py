from . import MULTI
from . import PLAIN
from . import SITE_URL
from mcp.server.mcpserver.exceptions import ToolError
from pathlib import Path
from plone_client import mcp_server
from plone_client import PloneClient
from plone_client.exceptions import PloneConfigurationError
from plone_client.profiles import Profile
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

import asyncio
import httpx
import json
import pytest
import threading
import time


READ_TOOLS = {
    "block_types",
    "call_service",
    "content_types",
    "get_content",
    "get_navigation",
    "get_translations",
    "get_vocabulary",
    "get_workflow",
    "get_working_copy",
    "list_blocks",
    "list_children",
    "search",
    "site_info",
}
WRITE_TOOLS = {
    "add_blocks",
    "cancel_working_copy",
    "check_in",
    "check_out",
    "copy_content",
    "create_content",
    "create_content_with_files",
    "edit_blocks",
    "delete_content",
    "link_translation",
    "move_content",
    "remove_blocks",
    "run_transition",
    "set_blocks",
    "unlink_translation",
    "update_block",
    "update_content",
    "upload_tree",
}
if mcp_server.has_html2blocks():
    WRITE_TOOLS.add("create_page")


def tools(server):
    return {tool.name: tool for tool in asyncio.run(server.list_tools())}


def call(server, name, **arguments):
    """Call a tool and return its structured result, or its text."""
    result = asyncio.run(server.call_tool(name, arguments))
    assert not result.is_error
    if result.structured_content is not None:
        if set(result.structured_content) == {"result"}:
            return result.structured_content["result"]
        return result.structured_content
    return result.content[0].text


def tool_error(server, name, **arguments):
    """Call a tool that fails and return the JSON of its error."""
    with pytest.raises(ToolError) as info:
        asyncio.run(server.call_tool(name, arguments))
    return json.loads(str(info.value).split(": ", 1)[1])


def test_tools(client):
    found = tools(mcp_server.build_server(client))
    assert set(found) == READ_TOOLS | WRITE_TOOLS
    assert found["get_content"].annotations.read_only_hint is True
    assert found["delete_content"].annotations.destructive_hint is True
    assert found["create_content"].annotations.destructive_hint is False
    assert all(tool.description for tool in found.values())


@pytest.mark.parametrize(
    "name,idempotent",
    [
        ("update_content", True),
        ("run_transition", False),
        ("move_content", False),
        ("call_service", False),
    ],
)
def test_idempotent_hint(client, name, idempotent):
    annotations = tools(mcp_server.build_server(client))[name].annotations
    assert annotations.idempotent_hint is idempotent


def test_read_only_server_has_no_write_tools(client_factory):
    server = mcp_server.build_server(client_factory(read_only=True))
    assert set(tools(server)) == READ_TOOLS
    assert "This server is read-only." in server.instructions


def test_only_some_tools(client):
    server = mcp_server.build_server(client, tools=["search", "add_blocks"])
    assert set(tools(server)) == {"search", "add_blocks"}


def test_list_sites_is_always_offered(sites):
    server = mcp_server.build_server(sites(), tools=["search"])
    assert set(tools(server)) == {"list_sites", "search"}


@pytest.mark.parametrize("read_only,name", [(False, "nope"), (True, "add_blocks")])
def test_tools_the_server_does_not_offer(client_factory, read_only, name):
    client = client_factory(read_only=read_only)
    with pytest.raises(PloneConfigurationError, match=f"does not offer {name} "):
        mcp_server.build_server(client, tools=["search", name])


def test_serve_refuses_unknown_tools_before_connecting(client, site, monkeypatch):
    monkeypatch.setattr(mcp_server.MCPServer, "run", lambda self, transport: None)
    with pytest.raises(PloneConfigurationError, match="does not offer nope"):
        mcp_server.serve(client, ["nope"])
    assert site.requests == []


def test_tools_on_one_site_run_one_at_a_time(client, site):
    busy, most = [0], [0]
    guard = threading.Lock()

    def slow(request):
        with guard:
            busy[0] += 1
            most[0] = max(most[0], busy[0])
        time.sleep(0.2)
        with guard:
            busy[0] -= 1
        return httpx.Response(200, json={"@id": f"{SITE_URL}/news"})

    site.add_callable("GET", "/news", slow)
    server = mcp_server.build_server(client)

    async def both():
        await asyncio.gather(
            server.call_tool("get_content", {"path": "/news"}),
            server.call_tool("get_content", {"path": "/news"}),
        )

    asyncio.run(both())
    assert len(site.requests) == 2
    assert most == [1]


def test_dry_run_is_announced(client_factory):
    server = mcp_server.build_server(client_factory(dry_run=True))
    assert "This server is in a dry run." in server.instructions


def test_create_page_needs_html2blocks(client, monkeypatch):
    monkeypatch.setattr(mcp_server, "find_spec", lambda name: None)
    assert "create_page" not in tools(mcp_server.build_server(client))


def test_create_page_needs_the_collective_package(client, monkeypatch):
    def find_spec(name):
        raise ModuleNotFoundError("No module named 'collective'")

    monkeypatch.setattr(mcp_server, "find_spec", find_spec)
    assert not mcp_server.has_html2blocks()
    assert "create_page" not in tools(mcp_server.build_server(client))


def test_arguments_have_descriptions(client):
    schema = tools(mcp_server.build_server(client))["get_content"].input_schema
    assert "Site path" in schema["properties"]["path"]["description"]


def test_get_content(client, site):
    site.add("GET", "/news", {"@id": f"{SITE_URL}/news", "title": "News", "x": 1})
    server = mcp_server.build_server(client)
    assert call(server, "get_content", path="/news", fields=["title"]) == {
        "title": "News"
    }
    assert site.params() == [("include_items", "false")]


def test_errors_reach_the_model_as_json(client, site):
    site.add("GET", "/gone", {"type": "NotFound", "message": "Gone"}, status=404)
    error = tool_error(mcp_server.build_server(client), "get_content", path="/gone")
    assert error["error"]["status_code"] == 404
    assert error["error"]["message"] == "Gone"


def test_value_errors_reach_the_model(client):
    error = tool_error(
        mcp_server.build_server(client),
        "upload_tree",
        local_path="/nonexistent/folder",
        parent="/",
    )
    missing = Path("/nonexistent/folder")
    assert error == {
        "error": {"type": "ValueError", "message": f"Not a folder: {missing}"}
    }


def test_operation_errors_carry_the_result(client, site, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    site.add("GET", "/docs", {"is_folderish": True})
    site.add("POST", "/docs", {"message": "Not allowed"}, status=400)
    error = tool_error(
        mcp_server.build_server(client),
        "upload_tree",
        local_path=str(tmp_path),
        parent="/docs",
    )
    assert error["error"]["status_code"] == 400
    assert error["result"]["operation"] == "upload_tree"
    assert [r["status"] for r in error["result"]["requests"]] == [200, 400]


def test_list_children_and_search(client, site):
    site.add("GET", "/news/@search", {"items": [{"@id": "a"}], "items_total": 1})
    site.add("GET", "/@search", {"items": [{"@id": "b"}], "items_total": 1})
    server = mcp_server.build_server(client)
    assert call(server, "list_children", path="/news") == {
        "items": [{"@id": "a"}],
        "items_count": 1,
    }
    found = call(
        server,
        "search",
        text="plone",
        portal_type=["News Item"],
        query={"Subject": "x"},
        sort_on="modified",
        descending=True,
        limit=5,
    )
    assert found["items"] == [{"@id": "b"}]
    params = dict(site.params())
    assert params["SearchableText"] == "plone"
    assert params["sort_order"] == "descending"
    assert params["Subject"] == "x"


def test_content_types(client, site):
    site.add(
        "GET",
        "/@types",
        [
            {"@id": f"{SITE_URL}/@types/Document", "title": "Page", "addable": True},
            {"@id": f"{SITE_URL}/@types/Image", "title": "Image", "addable": False},
        ],
    )
    site.add(
        "GET",
        "/news/@types",
        [
            {"@id": f"{SITE_URL}/@types/Document", "title": "Page", "addable": True},
            {"@id": f"{SITE_URL}/@types/Image", "title": "Image", "addable": False},
        ],
    )
    site.add("GET", "/@types/Document", {"properties": {"title": {}}})
    server = mcp_server.build_server(client)
    assert [t["id"] for t in call(server, "content_types")["items"]] == [
        "Document",
        "Image",
    ]
    addable = call(server, "content_types", addable_in="/news")["items"]
    assert [t["id"] for t in addable] == ["Document"]
    assert call(server, "content_types", portal_type="Document") == {
        "properties": {"title": {}}
    }


def test_block_types_falls_back_to_markdown(client, site):
    site.add("POST", "/@login", {"token": "t"})
    site.add("GET", "/Plone/@blocks-schema", status=404)
    text = call(mcp_server.build_server(client), "block_types")
    assert "(`slate`)" in text


def test_call_service(client, site):
    site.add("GET", "/@registry/plone.site_title", "Site")
    server = mcp_server.build_server(client)
    assert call(
        server, "call_service", method="GET", path="/@registry/plone.site_title"
    ) == {"status": 200, "body": "Site"}


def test_call_service_follows_read_only(client_factory, site):
    server = mcp_server.build_server(client_factory(read_only=True))
    error = tool_error(server, "call_service", method="DELETE", path="/news")
    assert error["error"]["type"] == "PloneReadOnlyError"
    assert site.requests == []


def test_create_content_and_publish(client, site):
    site.add("POST", "/news", {"@id": f"{SITE_URL}/news/hi", "title": "Hi"})
    site.add(
        "GET",
        "/news/hi",
        {"@id": f"{SITE_URL}/news/hi", "review_state": "published", "blocks": {}},
    )
    server = mcp_server.build_server(client)
    result = call(
        server,
        "create_content",
        parent="/news",
        portal_type="News Item",
        data={"title": "Hi"},
        publish="publish",
    )
    assert result == {"@id": f"{SITE_URL}/news/hi", "review_state": "published"}
    assert [r.method for r in site.requests] == ["POST", "POST", "GET"]


def test_create_content_dry_run(client_factory, site):
    server = mcp_server.build_server(client_factory(dry_run=True))
    result = call(
        server,
        "create_content",
        parent="/news",
        portal_type="Document",
        publish="publish",
    )
    assert result["dry_run"] is True
    assert {r.method for r in site.requests} <= {"GET"}


def test_create_content_takes_a_list_of_blocks(client, site):
    site.add("POST", "/", {"@id": f"{SITE_URL}/hi", "title": "Hi"})
    server = mcp_server.build_server(client)
    call(
        server,
        "create_content",
        parent="/",
        portal_type="Document",
        data={
            "title": "Hi",
            "blocks": [{"@type": "title"}, {"@type": "teaser", "href": "/news"}],
        },
    )
    body = json.loads(site.requests[0].content)
    ids = body["blocks_layout"]["items"]
    assert [body["blocks"][i]["@type"] for i in ids] == ["title", "teaser"]
    assert body["blocks"][ids[1]]["href"] == [{"@id": "/news"}]


def test_update_content_refuses_blocks_without_type(client, site):
    server = mcp_server.build_server(client)
    error = tool_error(server, "update_content", path="/page", data={"blocks": [{}]})
    assert error["error"]["type"] == "ValueError"
    assert site.requests == []


def page_with_blocks():
    return {
        "@id": f"{SITE_URL}/page",
        "title": "Page",
        "blocks": {"t": {"@type": "title"}, "a": {"@type": "slate", "plaintext": "Hi"}},
        "blocks_layout": {"items": ["t", "a"]},
    }


def test_list_blocks(client, site):
    site.add("GET", "/page", page_with_blocks())
    server = mcp_server.build_server(client)
    assert call(server, "list_blocks", path="/page") == {
        "@id": f"{SITE_URL}/page",
        "blocks": [
            {"id": "t", "@type": "title"},
            {"id": "a", "@type": "slate", "text": "Hi"},
        ],
    }


def test_block_tools(client, site):
    site.add("GET", "/page", page_with_blocks())
    server = mcp_server.build_server(client)

    added = call(
        server, "add_blocks", path="/page", items=[{"@type": "image"}], after="t"
    )
    (new,) = added["changed"][0]["added"]
    assert [entry["id"] for entry in added["item"]["blocks"]] == ["t", new, "a"]

    updated = call(
        server, "update_block", path="/page", block_id="a", data={"plaintext": "Yo"}
    )
    assert updated["changed"][0]["updated"] == ["a"]

    removed = call(server, "remove_blocks", path="/page", block_ids=["a"])
    assert removed["item"]["blocks"] == [{"id": "t", "@type": "title"}]

    replaced = call(server, "set_blocks", path="/page", items=[{"@type": "slate"}])
    assert [entry["@type"] for entry in replaced["item"]["blocks"]] == [
        "title",
        "slate",
    ]
    assert [r.method for r in site.requests].count("PATCH") == 4


def test_block_tool_errors_reach_the_model(client, site):
    site.add("GET", "/page", page_with_blocks())
    server = mcp_server.build_server(client)
    error = tool_error(server, "remove_blocks", path="/page", block_ids=["nope"])
    assert error["error"] == {
        "type": "ValueError",
        "message": "No block 'nope' in the item",
    }


def test_get_workflow(client, site):
    site.add(
        "GET",
        "/news/@workflow",
        {
            "state": {"id": "private", "title": "Private"},
            "history": [{"action": None}],
            "transitions": [
                {"@id": f"{SITE_URL}/news/@workflow/publish", "title": "Publish"},
                {"@id": f"{SITE_URL}/news/@workflow/submit", "title": "Submit"},
            ],
        },
    )
    server = mcp_server.build_server(client)
    assert call(server, "get_workflow", path="/news") == {
        "state": {"id": "private", "title": "Private"},
        "transitions": [
            {"id": "publish", "title": "Publish"},
            {"id": "submit", "title": "Submit"},
        ],
    }


def test_get_workflow_without_additional_workflows(client, site):
    site.add("GET", "/plain-doc/@workflow", PLAIN)
    server = mcp_server.build_server(client)
    assert "workflows" not in call(server, "get_workflow", path="/plain-doc")


def test_get_workflow_with_additional_workflows(client, site):
    site.add("GET", "/member-profile/@workflow", MULTI)
    server = mcp_server.build_server(client)
    found = call(server, "get_workflow", path="/member-profile")
    publication = [
        {"id": "publish", "title": "Publish"},
        {"id": "submit", "title": "Submit for publication"},
    ]
    assert found == {
        "state": {"id": "private", "title": "Private"},
        "transitions": publication,
        "workflows": [
            {
                "workflow_id": "simple_publication_workflow",
                "title": "Simple Publication Workflow",
                "state": {"id": "private", "title": "Private"},
                "transitions": publication,
            },
            {
                "workflow_id": "foundation_member_workflow",
                "title": "Membership",
                "state": {"id": "pending", "title": "Pending"},
                "transitions": [{"id": "activate", "title": "Activate"}],
            },
        ],
    }
    call(server, "run_transition", path="/member-profile", transition="activate")
    assert site.site_path(site.last) == "/member-profile/@workflow/activate"


def test_get_vocabulary(client, site):
    site.add("GET", "/@vocabularies", [{"@id": "x", "title": "Keywords"}])
    site.add(
        "GET",
        "/@vocabularies/plone.app.vocabularies.Keywords",
        {"items": [{"token": "a", "title": "A"}], "items_total": 1, "batching": {}},
    )
    server = mcp_server.build_server(client)
    assert call(server, "get_vocabulary") == {
        "items": [{"@id": "x", "title": "Keywords"}]
    }
    found = call(
        server,
        "get_vocabulary",
        vocabulary="plone.app.vocabularies.Keywords",
        title="a",
        limit=10,
    )
    assert found == {"items": [{"token": "a", "title": "A"}], "items_total": 1}
    params = site.requests[-1].url.params
    assert (params["title"], params["b_size"]) == ("a", "10")


def test_translation_tools(client, site):
    site.add("GET", "/en/page/@translations", {"items": [{"language": "de"}]})
    site.add("POST", "/en/page/@translations", {"@id": f"{SITE_URL}/de/seite"})
    server = mcp_server.build_server(client)
    assert call(server, "get_translations", path="/en/page") == {
        "items": [{"language": "de"}]
    }
    assert call(
        server, "link_translation", path="/en/page", translation="/de/seite"
    ) == {"@id": f"{SITE_URL}/de/seite"}
    assert json.loads(site.requests[-1].content) == {"id": "/de/seite"}
    assert call(server, "unlink_translation", path="/en/page", language="de") == {
        "unlinked": "de",
        "dry_run": False,
    }
    last = site.requests[-1]
    assert (last.method, json.loads(last.content)) == ("DELETE", {"language": "de"})


def test_working_copy_tools(client, site):
    site.add("GET", "/page/@workingcopy", {"working_copy": None})
    site.add("POST", "/page/@workingcopy", {"@id": f"{SITE_URL}/copy_of_page"})
    server = mcp_server.build_server(client)
    assert call(server, "get_working_copy", path="/page") == {"working_copy": None}
    assert call(server, "check_out", path="/page") == {
        "@id": f"{SITE_URL}/copy_of_page"
    }
    assert call(server, "check_in", path="/copy_of_page") == {
        "checked_in": "/copy_of_page",
        "dry_run": False,
    }
    assert call(server, "cancel_working_copy", path="/copy_of_page") == {
        "cancelled": "/copy_of_page",
        "dry_run": False,
    }
    assert [(r.method, site.site_path(r)) for r in site.requests[-2:]] == [
        ("PATCH", "/copy_of_page/@workingcopy"),
        ("DELETE", "/copy_of_page/@workingcopy"),
    ]


def test_update_transition_delete(client, site):
    site.add("PATCH", "/news", {"@id": f"{SITE_URL}/news", "title": "New"})
    site.add("POST", "/news/@workflow/publish", {"review_state": "published"})
    server = mcp_server.build_server(client)
    assert call(server, "update_content", path="/news", data={"title": "New"}) == {
        "@id": f"{SITE_URL}/news",
        "title": "New",
    }
    assert call(server, "run_transition", path="/news", transition="publish") == {
        "review_state": "published"
    }
    assert call(server, "delete_content", paths=["/news", "/events"]) == {
        "deleted": ["/news", "/events"],
        "dry_run": False,
    }


def test_operation_tools(client, site, tmp_path):
    site.add("GET", "/archive", {"is_folderish": True})
    site.add(
        "POST",
        "/archive/@copy",
        [{"source": f"{SITE_URL}/news", "target": f"{SITE_URL}/archive/news"}],
    )
    site.add(
        "POST",
        "/archive/@move",
        [{"source": f"{SITE_URL}/events", "target": f"{SITE_URL}/archive/events"}],
    )
    site.add("GET", "/@types/News Item", {"properties": {}})
    site.add("POST", "/news", {"@id": f"{SITE_URL}/news/x", "title": "X"})
    site.add("GET", "/news/x", {"@id": f"{SITE_URL}/news/x", "title": "X"})
    server = mcp_server.build_server(client)
    assert (
        call(server, "copy_content", sources=["/news"], target="/archive")["operation"]
        == "copy"
    )
    assert (
        call(server, "move_content", sources=["/events"], target="/archive")[
            "operation"
        ]
        == "move"
    )
    result = call(
        server,
        "create_content_with_files",
        parent="/news",
        portal_type="News Item",
        files=[],
        data={"title": "X"},
    )
    assert result["item"]["@id"] == f"{SITE_URL}/news/x"
    (tmp_path / "a.txt").write_text("a")
    site.add("GET", "/docs", {})
    site.add("POST", "/docs", {"@id": f"{SITE_URL}/docs/a.txt"})
    result = call(server, "upload_tree", local_path=str(tmp_path), parent="/docs")
    assert result["created"][0]["@id"] == f"{SITE_URL}/docs/a.txt"


@pytest.mark.skipif(
    not mcp_server.has_html2blocks(),
    reason="collective.html2blocks is not installed",
)
def test_create_page_tool(client, site):
    site.add("POST", "/docs", {"@id": f"{SITE_URL}/docs/hello", "title": "Hello"})
    result = call(
        mcp_server.build_server(client),
        "create_page",
        parent="/docs",
        source="# Hello\n\nText.",
    )
    assert result["item"]["@id"] == f"{SITE_URL}/docs/hello"
    assert site.body()["title"] == "Hello"


@pytest.mark.skipif(
    not mcp_server.has_html2blocks(),
    reason="collective.html2blocks is not installed",
)
def test_create_page_tool_takes_a_document_model(client, site):
    site.add("POST", "/wiki", {"@id": f"{SITE_URL}/wiki/hello", "title": "Hello"})
    call(
        mcp_server.build_server(client),
        "create_page",
        parent="/wiki",
        source="# Hello\n\nText.",
        document_model="plone.plate",
    )
    assert site.body()["blocks"]["main"]["@type"] == "plate"


@pytest.mark.skipif(
    not mcp_server.has_html2blocks(),
    reason="collective.html2blocks is not installed",
)
def test_create_page_tool_takes_a_type_and_files(client, site, tmp_path):
    photo = tmp_path / "lead.png"
    photo.write_bytes(b"\x89PNG\r\n\x1a\n")
    site.add(
        "GET",
        "/@types/Post",
        {"properties": {"blocks": {}, "blocks_layout": {}, "preview_image_link": {}}},
    )
    site.add("POST", "/docs", {"@id": f"{SITE_URL}/docs/hello", "title": "Hello"})
    site.add(
        "POST", "/docs/hello", {"@id": f"{SITE_URL}/docs/hello/lead.png", "UID": "u1"}
    )
    site.add("PATCH", "/docs/hello", {})
    result = call(
        mcp_server.build_server(client),
        "create_page",
        parent="/docs",
        source="# Hello\n\nText.",
        portal_type="Post",
        files=[str(photo)],
    )
    assert result["item"]["@id"] == f"{SITE_URL}/docs/hello"
    assert site.body(site.sent[1])["@type"] == "Post"
    assert site.body(site.sent[3]) == {"preview_image_link": "u1"}
    assert result["changed"][0]["fields"] == {
        "preview_image_link": f"{SITE_URL}/docs/hello/lead.png"
    }


@pytest.mark.skipif(
    not mcp_server.has_html2blocks(),
    reason="collective.html2blocks is not installed",
)
def test_create_page_tool_describes_the_type(client):
    schema = tools(mcp_server.build_server(client))["create_page"].input_schema
    assert "blocks" in schema["properties"]["portal_type"]["description"]
    assert "files" in schema["properties"]
    assert "lead_image" in schema["properties"]


@pytest.mark.skipif(
    not mcp_server.has_html2blocks(),
    reason="collective.html2blocks is not installed",
)
def test_create_page_tool_blocks_setting(client_factory, site):
    server = mcp_server.build_server(client_factory(blocks={"codeBlock": True}))
    site.add("POST", "/docs", {"@id": f"{SITE_URL}/docs/code", "title": "Code"})
    source = "# Code\n\n```sh\nls\n```\n"
    call(server, "create_page", parent="/docs", source=source)
    code = [b for b in site.body()["blocks"].values() if b["@type"] == "codeBlock"]
    assert code[0]["code"] == "ls"
    call(
        server,
        "create_page",
        parent="/docs",
        source=source,
        blocks={"codeBlock": {"style": "light"}},
    )
    code = [b for b in site.body()["blocks"].values() if b["@type"] == "codeBlock"]
    assert code[0]["style"] == "light"
    error = tool_error(
        server, "create_page", parent="/docs", source=source, blocks={"nope": True}
    )
    assert "Unknown block type nope" in error["error"]["message"]
    assert len(site.sent) == 2


def test_tools_offer_a_blocks_setting(client):
    found = tools(mcp_server.build_server(client))
    assert "blocks" in found["upload_tree"].input_schema["properties"]
    if "create_page" in found:
        assert "blocks" in found["create_page"].input_schema["properties"]


def test_instructions_state_the_blocks_setting(client_factory):
    server = mcp_server.build_server(client_factory(blocks={"slateTable": False}))
    assert '{"slateTable": false}' in server.instructions
    assert "`blocks` argument extends" in server.instructions
    assert (
        "`blocks` argument"
        not in mcp_server.build_server(client_factory()).instructions
    )


def test_site_info(client, site):
    site.add("GET", "/@actions", {"user": [{"id": "logout"}]})
    site.add("GET", "/@system", {"plone_version": "6.1.3"})
    info = call(mcp_server.build_server(client), "site_info")
    assert info["authenticated"] is True
    assert info["plone_version"] == "6.1.3"
    assert info["frontend_url"] == SITE_URL
    assert info["dry_run"] is False


def test_get_navigation(client, site):
    site.add("GET", "/@navigation", {"items": []})
    assert call(mcp_server.build_server(client), "get_navigation", depth=3) == {
        "items": []
    }
    assert ("expand.navigation.depth", "3") in site.params()


OTHER_URL = "http://other.test/Plone"


@pytest.fixture
def sites(site):
    """Build the sites of two anonymous profiles, recording each client made."""
    made = []

    def build(read_only=False, dry_run=False, docs_read_only=False, transitions=()):
        def factory(**settings):
            made.append(settings["url"])
            return PloneClient(**{
                **settings,
                "transport": site.transport,
                "retries": 0,
            })

        profiles = [
            Profile(
                name="blog",
                url=SITE_URL,
                description="The blog",
                transitions=list(transitions),
            ),
            Profile(name="docs", url=OTHER_URL, read_only=docs_read_only),
        ]
        return mcp_server.Sites.from_profiles(
            profiles, read_only=read_only, dry_run=dry_run, factory=factory
        )

    build.made = made
    return build


def test_one_site_has_no_site_argument(client):
    found = tools(mcp_server.build_server(client))
    assert "list_sites" not in found
    assert "site" not in found["get_content"].input_schema["properties"]


def test_several_sites_take_a_site_argument(sites):
    server = mcp_server.build_server(sites())
    found = tools(server)
    assert set(found) == READ_TOOLS | WRITE_TOOLS | {"list_sites"}
    for name, tool in found.items():
        if name == "list_sites":
            continue
        schema = tool.input_schema
        assert schema["properties"]["site"]["enum"] == ["blog", "docs"], name
        assert "site" in schema["required"], name
        assert "client" not in schema["properties"], name
    assert "- `blog`, http://plone.test/Plone: The blog" in server.instructions
    assert server.title == "Plone sites blog, docs"


def test_list_sites(sites):
    server = mcp_server.build_server(sites())
    assert call(server, "list_sites")["items"] == [
        {
            "name": "blog",
            "url": SITE_URL,
            "description": "The blog",
            "read_only": False,
            "blocks": {},
        },
        {
            "name": "docs",
            "url": OTHER_URL,
            "description": "",
            "read_only": False,
            "blocks": {},
        },
    ]


def test_tools_go_to_the_site_asked_for(sites, site):
    built = sites()
    server = mcp_server.build_server(built)
    assert sites.made == []
    site.add("GET", "/news", {"title": "News"})
    call(server, "get_content", site="docs", path="/news")
    assert site.last.url.host == "other.test"
    assert sites.made == [OTHER_URL]
    call(server, "get_content", site="blog", path="/news")
    call(server, "get_content", site="docs", path="/news")
    assert site.last.url.host == "other.test"
    assert sites.made == [OTHER_URL, SITE_URL]
    built.close()
    assert built.client("docs") is not None
    assert sites.made == [OTHER_URL, SITE_URL, OTHER_URL]


def test_unknown_site_is_refused(sites):
    with pytest.raises(ToolError):
        asyncio.run(
            mcp_server.build_server(sites()).call_tool(
                "get_content", {"site": "nope", "path": "/"}
            )
        )
    with pytest.raises(PloneConfigurationError, match="Unknown site 'nope'"):
        sites().client("nope")


def test_read_only_site_refuses_changes(sites, site):
    built = sites(docs_read_only=True)
    server = mcp_server.build_server(built)
    assert set(tools(server)) >= WRITE_TOOLS
    assert "`docs`, http://other.test/Plone (read-only)" in server.instructions
    error = tool_error(server, "delete_content", site="docs", paths=["/news"])
    assert error["error"]["type"] == "PloneReadOnlyError"
    assert site.requests == []
    call(server, "delete_content", site="blog", paths=["/news"])
    assert site.last.url.host == "plone.test"


def test_site_with_transitions_refuses_others(sites, site):
    server = mcp_server.build_server(sites(transitions=["submit"]))
    listed = call(server, "list_sites")["items"]
    assert listed[0]["transitions"] == ["submit"]
    assert "transitions" not in listed[1]
    error = tool_error(
        server, "run_transition", site="blog", path="/news", transition="publish"
    )
    assert error["error"]["type"] == "PloneTransitionError"
    assert site.requests == []
    call(server, "run_transition", site="blog", path="/news", transition="submit")
    assert site.site_path(site.last) == "/news/@workflow/submit"


def test_read_only_flag_covers_every_site(sites):
    built = sites(read_only=True)
    assert [s.read_only for s in built] == [True, True]
    assert set(tools(mcp_server.build_server(built))) == READ_TOOLS | {"list_sites"}


def test_dry_run_covers_every_site(sites, site):
    server = mcp_server.build_server(sites(dry_run=True))
    assert "This server is in a dry run." in server.instructions
    result = call(server, "delete_content", site="docs", paths=["/news"])
    assert result["dry_run"] is True
    assert site.requests == []


def test_sites_validation(client):
    with pytest.raises(ValueError, match="at least one site"):
        mcp_server.Sites([])
    site = mcp_server.Site("a", SITE_URL, client=client)
    with pytest.raises(ValueError, match="'a' is given twice"):
        mcp_server.Sites([site, site])


def test_serve_closes_the_clients(sites, monkeypatch):
    built = sites()
    built.client("blog")
    monkeypatch.setattr(mcp_server.MCPServer, "run", lambda self, transport: None)
    mcp_server.serve(built)
    assert all(s.client is None for s in built)


def test_site_info_reports_rejected_credentials(client, site):
    site.add("GET", "/@actions", {"user": [{"id": "login"}]})
    info = call(mcp_server.build_server(client), "site_info")
    assert info["authenticated"] is False
    assert info["credentials_rejected"] is True


def test_site_info_anonymous_client_is_not_rejected(client_factory, site):
    site.add("GET", "/@actions", {"user": [{"id": "login"}]})
    anonymous = client_factory(username="", password="")
    info = call(mcp_server.build_server(anonymous), "site_info")
    assert info["credentials_rejected"] is False


def test_instructions_warn_about_rejected_credentials(client):
    server = mcp_server.build_server(client, rejected=("blog",))
    assert "credentials of `blog` were rejected" in server.instructions
    assert "plone-client profile set-secret blog" in server.instructions
    assert "were rejected" not in mcp_server.build_server(client).instructions


def test_rejected_sites_names_only_the_rejected(client_factory, site):
    site.add("GET", "/@actions", {"user": [{"id": "login"}]})
    sites = mcp_server.Sites([
        mcp_server.Site("blog", SITE_URL, client=client_factory()),
        mcp_server.Site(
            "docs", SITE_URL, client=client_factory(username="", password="")
        ),
    ])
    assert mcp_server.rejected_sites(sites) == ["blog"]


def test_serve_warns_on_stderr_and_still_starts(
    client_factory, site, monkeypatch, capsys
):
    site.add("GET", "/@actions", {"user": [{"id": "login"}]})
    built, started = [], []

    class FakeServer:
        def run(self, transport: str) -> None:
            started.append(transport)

    def fake_build(target, rejected=(), tools=None, **options):
        built.append(rejected)
        return FakeServer()

    monkeypatch.setattr(mcp_server, "build_server", fake_build)
    mcp_server.serve(client_factory())
    err = capsys.readouterr().err
    assert "plone-client: warning: Credentials were rejected" in err
    assert "profile set-secret site" in err
    assert built == [("site",)]
    assert started == ["stdio"]


def test_serve_is_quiet_without_credentials(client_factory, site, monkeypatch, capsys):
    site.add("GET", "/@actions", {"user": [{"id": "login"}]})
    built = []

    class FakeServer:
        def run(self, transport: str) -> None:
            pass

    def fake_build(target, rejected=(), tools=None, **options):
        built.append(rejected)
        return FakeServer()

    monkeypatch.setattr(mcp_server, "build_server", fake_build)
    mcp_server.serve(client_factory(username="", password=""))
    assert capsys.readouterr().err == ""
    assert built == [()]


TOKEN = "t" * 32
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


async def _ok(scope, receive, send):
    await JSONResponse({"ok": True})(scope, receive, send)


def _guarded():
    """A client of a bare app behind the token; no lifespan, which _ok lacks."""
    return TestClient(mcp_server.BearerToken(_ok, TOKEN))


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": f"Bearer {TOKEN}x"},
        {"Authorization": "Bearer"},
    ],
)
def test_bearer_token_refuses(headers):
    response = _guarded().get("/", headers=headers)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == 'Bearer realm="plone-client"'
    assert response.json() == {"error": "A valid bearer token is required"}


@pytest.mark.parametrize("scheme", ["Bearer", "bearer"])
def test_bearer_token_accepts(scheme):
    response = _guarded().get("/", headers={"Authorization": f"{scheme} {TOKEN}"})
    assert response.json() == {"ok": True}


def test_http_app_needs_the_token(client):
    settings = mcp_server.HTTPSettings(TOKEN)
    app = mcp_server.http_app(mcp_server.build_server(client), settings)
    with TestClient(app, base_url="http://127.0.0.1:8000") as http:
        refused = http.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        answered = http.post(
            "/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": f"Bearer {TOKEN}"},
        )
    assert refused.status_code == 401
    assert answered.status_code == 200
    assert "plone-client" in answered.text


def test_serve_over_http(client, site, monkeypatch, capsys):
    ran = []

    def fake_run(app, **options):
        ran.append((app, options))

    monkeypatch.setattr("uvicorn.run", fake_run)
    settings = mcp_server.HTTPSettings(TOKEN, host="192.0.2.10", port=9000)
    mcp_server.serve(client, http=settings)
    ((app, options),) = ran
    assert isinstance(app, mcp_server.BearerToken)
    assert options == {"host": "192.0.2.10", "port": 9000, "log_level": "warning"}
    assert "serving MCP at http://192.0.2.10:9000/mcp" in capsys.readouterr().err


def _last_patch(site):
    """The body of the last PATCH the site received."""
    request = [r for r in site.requests if r.method == "PATCH"][-1]
    return json.loads(request.content)


def test_block_tools_take_a_change_note(client, site):
    site.add("GET", "/page", page_with_blocks())
    server = mcp_server.build_server(client)
    for name in ("add_blocks", "update_block", "remove_blocks", "set_blocks"):
        assert "change_note" in tools(server)[name].input_schema["properties"], name
    call(
        server,
        "update_block",
        path="/page",
        block_id="a",
        data={"plaintext": "Yo"},
        change_note="Fixed a typo",
    )
    assert _last_patch(site)["changeNote"] == "Fixed a typo"
    call(server, "remove_blocks", path="/page", block_ids=["a"], change_note="Gone")
    assert _last_patch(site)["changeNote"] == "Gone"


def test_edit_blocks_tool(client, site):
    site.add("GET", "/page", page_with_blocks())
    server = mcp_server.build_server(client)
    result = call(
        server,
        "edit_blocks",
        path="/page",
        changes=[
            {"op": "update", "block_id": "a", "data": {"plaintext": "Yo"}},
            {"op": "add", "items": [{"@type": "image"}], "after": "t"},
        ],
        change_note="Two edits",
    )
    assert [r.method for r in site.requests].count("PATCH") == 1
    assert result["changed"][0]["updated"] == ["a"]
    (new,) = result["changed"][0]["added"]
    assert [entry["id"] for entry in result["item"]["blocks"]] == ["t", new, "a"]
    assert _last_patch(site)["changeNote"] == "Two edits"


def test_update_content_reads_a_json_file(client, site, tmp_path):
    site.add("PATCH", "/news", {"@id": f"{SITE_URL}/news", "title": "From file"})
    source = tmp_path / "data.json"
    source.write_text(json.dumps({"title": "From file"}), encoding="utf-8")
    server = mcp_server.build_server(client)
    call(server, "update_content", path="/news", data_file=str(source))
    assert _last_patch(site) == {"title": "From file"}


def test_set_blocks_reads_a_json_file(client, site, tmp_path):
    site.add("GET", "/page", page_with_blocks())
    source = tmp_path / "blocks.json"
    source.write_text(
        json.dumps([{"@type": "slate", "plaintext": "From file"}]), encoding="utf-8"
    )
    server = mcp_server.build_server(client)
    replaced = call(server, "set_blocks", path="/page", blocks_file=str(source))
    assert [entry["@type"] for entry in replaced["item"]["blocks"]] == [
        "title",
        "slate",
    ]
    body = _last_patch(site)
    (block,) = [b for b in body["blocks"].values() if b["@type"] == "slate"]
    assert block["plaintext"] == "From file"


@pytest.mark.parametrize(
    "tool,arguments,message",
    [
        (
            "update_content",
            {"data": {"title": "x"}, "data_file": "data.json"},
            "Give data or data_file, not both",
        ),
        (
            "set_blocks",
            {"items": [{"@type": "slate"}], "blocks_file": "blocks.json"},
            "Give items or blocks_file, one of them",
        ),
        ("set_blocks", {}, "Give items or blocks_file, one of them"),
    ],
)
def test_file_and_inline_data_are_exclusive(client, site, tool, arguments, message):
    server = mcp_server.build_server(client)
    error = tool_error(server, tool, path="/page", **arguments)
    assert error["error"]["message"] == message
    assert site.requests == []


def test_only_json_files_are_read(client, site, tmp_path):
    source = tmp_path / "data.txt"
    source.write_text(json.dumps({"title": "x"}), encoding="utf-8")
    server = mcp_server.build_server(client)
    error = tool_error(server, "update_content", path="/news", data_file=str(source))
    assert error["error"]["message"].startswith("Only .json files are read")
    assert site.requests == []


def test_json_file_must_hold_the_kind_of_data(client, site, tmp_path):
    source = tmp_path / "blocks.json"
    source.write_text(json.dumps({"@type": "slate"}), encoding="utf-8")
    server = mcp_server.build_server(client)
    error = tool_error(server, "set_blocks", path="/page", blocks_file=str(source))
    assert error["error"]["message"].endswith("must hold a list of blocks")
    assert site.requests == []


def test_files_are_refused_over_http(client, site, tmp_path):
    source = tmp_path / "data.json"
    source.write_text(json.dumps({"title": "x"}), encoding="utf-8")
    server = mcp_server.build_server(client, local_files=False)
    error = tool_error(server, "update_content", path="/news", data_file=str(source))
    assert "cannot read a local file" in error["error"]["message"]
    assert site.requests == []
