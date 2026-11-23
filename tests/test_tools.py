"""Subject 74's action tools: changing what she knows about you, making artifacts and PDFs, and the
owner-only host tools (browser, GitHub, MCP)."""

import json

import pytest
from conftest import chat

from subject74.adapters.llm import ToolError
from subject74.host_tools import check_gh_args
from subject74.mcp_hub import load_config, tool_name


async def test_she_can_change_your_name_right_away(client, container, account):
    _, h = account
    done, text, events = await chat(client, h, "From now on call me Ree.")
    assert ("status", {"stage": "tool", "tool": "update_user_profile", "label": "Updating what I know about you"}) in events
    assert text == "On it. Done!"
    profile = (await client.get("/api/profile", headers=h)).json()
    assert profile["name"] == "Ree" and "Likes nicknames." in profile["facts"]
    assert "Profile updated: name: Ree" in container.llm.calls[-1]["tool_result"]

    # The safe tools are there for everyone; tools that act on the host machine are not.
    tools = container.llm.calls[-1]["tools"]
    assert {"update_user_profile", "create_artifact", "create_pdf"} <= set(tools)
    assert "open_in_browser" not in tools and "github" not in tools


async def test_she_makes_a_pdf_you_can_open_and_download(client, container, account):
    _, h = account
    done, _, events = await chat(client, h, "Make me a PDF about photosynthesis.")
    made = [d for e, d in events if e == "artifact"]
    assert len(made) == 1 and made[0]["kind"] == "pdf" and made[0]["filename"] == "Photosynthesis.pdf"
    assert done["artifacts"] == made

    art = (await client.get(f"/api/artifacts/{made[0]['id']}", headers=h)).json()
    assert art["title"] == "Photosynthesis" and "content" not in art
    r = await client.get(art["url"])
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF") and r.headers["content-disposition"].startswith("inline")
    assert (await client.get(art["url"] + "&download=true")).headers["content-disposition"].startswith("attachment")

    # The chat keeps it with the message that made it.
    msgs = (await client.get(f"/api/conversations/{done['conversation_id']}/messages", headers=h)).json()
    assert msgs[-1]["artifacts"] == made


async def test_html_artifacts_are_returned_as_content_and_only_ever_downloaded(client, container, account):
    _, h = account
    _, _, events = await chat(client, h, "Make me a page about cats.")
    made = next(d for e, d in events if e == "artifact")
    art = (await client.get(f"/api/artifacts/{made['id']}", headers=h)).json()
    assert art["kind"] == "html" and art["content"] == "<h1>cats</h1>"
    r = await client.get(art["url"])
    # Model-written HTML never renders on the API's origin (the UI shows it in a sandboxed iframe).
    assert r.headers["content-disposition"].startswith("attachment") and r.text == "<h1>cats</h1>"
    assert (await client.get(art["url"].replace("sig=", "sig=0"))).status_code == 403


async def test_other_users_cant_read_your_artifacts(client, container, account):
    _, h = account
    _, _, events = await chat(client, h, "Make me a page about secrets.")
    made = next(d for e, d in events if e == "artifact")
    from conftest import new_user

    _, other_key = await new_user(container, "test-other-artifacts", "other@example.com")
    r = await client.get(f"/api/artifacts/{made['id']}", headers={"Authorization": f"Bearer {other_key}"})
    assert r.status_code == 404


async def test_host_tools_are_for_the_owner_only(container, account):
    user, _ = account
    assert container.host_tools_for(user) == []
    container._host_users.add(user.email.lower())
    try:
        names = {t.name for t in container.host_tools_for(user)}
        assert "open_in_browser" in names
    finally:
        container._host_users.discard(user.email.lower())


def test_github_tool_blocks_credentials_and_destructive_commands():
    check_gh_args(["repo", "list", "--limit", "20"])
    check_gh_args(["issue", "create", "-R", "o/r", "--title", "x", "--body", "y"])
    check_gh_args(["api", "repos/o/r/contents/README.md"])
    for bad in (
        ["auth", "token"],
        ["secret", "list"],
        ["repo", "delete", "o/r", "--yes"],
        ["-R", "o/r", "repo", "delete"],
        ["api", "-X", "DELETE", "repos/o/r"],
        ["api", "--method=DELETE", "repos/o/r"],
        [],
    ):
        with pytest.raises(ToolError):
            check_gh_args(bad)


def test_mcp_config_and_tool_names(tmp_path):
    cfg = tmp_path / "mcp.json"
    assert load_config(cfg) == {}
    cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "playwright": {"command": "npx", "args": ["-y", "@playwright/mcp@0.0.86"]},
                    "off": {"command": "x", "disabled": True},
                    "broken": {"args": []},
                }
            }
        )
    )
    assert list(load_config(cfg)) == ["playwright"]
    assert tool_name("playwright", "browser_navigate") == "playwright_browser_navigate"
    assert tool_name("my server", "do.thing") == "my_server_do_thing"
