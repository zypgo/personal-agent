"""The document the web page serves so that a provider of an MCP server can learn who the agent is
without the agent registering with it (a client ID metadata document).

网页提供的那份文档：MCP 服务器的提供方可以靠它弄清 agent 是谁，而不需要 agent 去它那里注册（客户端 ID
元数据文档）。
"""

from __future__ import annotations

import json

import pytest
from mcp.shared.auth import OAuthClientInformationFull

from personal_agent.config import Config
from personal_agent.plugins import mcp_auth
from web_fake import Web

SITE = "https://agent.example.com"
URL = f"{SITE}/oauth/client-metadata.json"


def site(make_app, **mcp) -> Web:
    app = make_app(config=Config.model_validate({"mcp": mcp}))
    return Web(app, public_url=SITE)


def test_the_address_a_provider_is_told_to_read_is_the_one_the_page_serves():
    # Written by hand into config.toml and into a provider's allow-list: it must not move.
    # 手写进 config.toml、也写进提供方的允许名单里：它不能动。
    assert mcp_auth.CLIENT_METADATA_PATH == "/oauth/client-metadata.json"


def test_without_a_client_id_in_the_config_the_page_has_no_such_document(make_app):
    found = site(make_app).client.get("/oauth/client-metadata.json")
    assert found.status_code == 404


def test_the_document_is_public_because_a_provider_reads_it_with_no_session(make_app):
    web = site(make_app, client_metadata_url=URL)  # nobody has paired or signed in

    found = web.client.get("/oauth/client-metadata.json")

    assert found.status_code == 200
    assert found.headers["content-type"].startswith("application/json")
    assert "max-age" in found.headers["cache-control"]


def test_the_document_names_itself_as_the_client_and_the_loopback_as_where_to_send_the_owner(
    make_app,
):
    web = site(make_app, client_metadata_url=URL, oauth_port=34567)

    doc = web.client.get("/oauth/client-metadata.json").json()

    assert doc == mcp_auth.client_metadata_document(URL, 34567)
    assert doc["client_id"] == URL
    assert doc["redirect_uris"] == ["http://127.0.0.1:34567/callback"]
    assert doc["token_endpoint_auth_method"] == "none"  # a public client: it holds no secret


def test_the_document_is_one_a_client_library_accepts_as_a_client_record(make_app):
    doc = site(make_app, client_metadata_url=URL).client.get("/oauth/client-metadata.json").json()

    record = OAuthClientInformationFull.model_validate(doc)

    assert str(record.client_id) == URL
    assert [str(u) for u in record.redirect_uris or []] == doc["redirect_uris"]
    assert record.token_endpoint_auth_method == "none" and not record.client_secret


def test_the_document_holds_nothing_about_the_owner_or_the_machine(make_app):
    app = make_app(config=Config.model_validate({"mcp": {"client_metadata_url": URL}}))
    doc = Web(app, public_url=SITE).client.get("/oauth/client-metadata.json").json()
    text = json.dumps(doc)

    assert set(doc) == {
        "client_id",
        "client_name",
        "redirect_uris",
        "grant_types",
        "response_types",
        "token_endpoint_auth_method",
    }
    assert str(app.paths.home) not in text
    assert doc["grant_types"] == ["authorization_code", "refresh_token"]  # nothing for a machine


@pytest.mark.parametrize("method", ["post", "put", "delete"])
def test_the_document_can_only_be_read(make_app, method):
    web = site(make_app, client_metadata_url=URL)

    found = getattr(web.client, method)("/oauth/client-metadata.json", headers=web.write)

    assert found.status_code == 405
