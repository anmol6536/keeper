from oauth.provider import KeeperOAuthProvider
from oauth.routes import render_approve_form

APPROVAL_SECRET = "test-secret-value"


def test_render_approve_form_includes_client_and_hidden_fields():
    html = render_approve_form(
        client_id="abc123",
        redirect_uri="https://claude.example.test/callback",
        code_challenge="chal",
        state="xyz",
        scope="keeper",
    )
    assert "abc123" in html
    assert "chal" in html
    assert "xyz" in html
    assert "<form" in html


def test_render_approve_form_shows_error_when_given():
    html = render_approve_form(
        client_id="abc123",
        redirect_uri="https://claude.example.test/callback",
        code_challenge="chal",
        state="xyz",
        scope="keeper",
        error="Incorrect secret",
    )
    assert "Incorrect secret" in html


def test_check_approval_secret_constant_time_match():
    provider = KeeperOAuthProvider(approval_secret=APPROVAL_SECRET, public_url="https://x.test")
    assert provider.check_approval_secret(APPROVAL_SECRET) is True
    assert provider.check_approval_secret("wrong") is False
    assert provider.check_approval_secret("") is False
