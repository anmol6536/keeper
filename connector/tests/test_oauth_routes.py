import pytest

from oauth.provider import KeeperOAuthProvider
from oauth.routes import approve_post, render_approve_form

APPROVAL_SECRET = "test-secret-value"


class _FakeForm(dict):
    """Minimal stand-in for starlette's FormData — .get() behaves the same."""


class _FakeRequest:
    def __init__(self, form_data: dict):
        self._form_data = _FakeForm(form_data)

    async def form(self):
        return self._form_data


class _FakeProvider:
    """Stands in for KeeperOAuthProvider in approve_post tests that don't need real DB access."""

    def __init__(self, secret_ok=True, secret_raises=False, known_client=True):
        self._secret_ok = secret_ok
        self._secret_raises = secret_raises
        self._known_client = known_client
        self.minted = False

    def check_approval_secret(self, provided):
        if self._secret_raises:
            raise TypeError("compare_digest needs str, not UploadFile")
        return self._secret_ok

    async def get_client(self, client_id):
        return object() if self._known_client else None

    async def mint_authorization_code(self, **kwargs):
        self.minted = True
        return "fake-code"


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


def _base_form(**overrides):
    form = {
        "client_id": "abc123",
        "redirect_uri": "https://claude.example.test/callback",
        "code_challenge": "chal",
        "state": "xyz",
        "scope": "keeper",
        "secret": APPROVAL_SECRET,
    }
    form.update(overrides)
    return form


@pytest.mark.anyio
async def test_approve_post_mints_code_and_redirects_on_success():
    provider = _FakeProvider(secret_ok=True, known_client=True)
    request = _FakeRequest(_base_form())

    response = await approve_post(provider, request)

    assert response.status_code == 302
    assert provider.minted is True
    assert response.headers["location"].startswith("https://claude.example.test/callback?")


@pytest.mark.anyio
async def test_approve_post_rejects_wrong_secret():
    provider = _FakeProvider(secret_ok=False)
    request = _FakeRequest(_base_form())

    response = await approve_post(provider, request)

    assert response.status_code == 401
    assert provider.minted is False


@pytest.mark.anyio
async def test_approve_post_handles_type_error_from_secret_check_as_incorrect():
    provider = _FakeProvider(secret_raises=True)
    request = _FakeRequest(_base_form())

    response = await approve_post(provider, request)

    assert response.status_code == 401
    assert provider.minted is False


@pytest.mark.anyio
async def test_approve_post_rejects_unknown_client():
    provider = _FakeProvider(secret_ok=True, known_client=False)
    request = _FakeRequest(_base_form())

    response = await approve_post(provider, request)

    assert response.status_code == 400
    assert provider.minted is False
    assert "Unknown client" in response.body.decode()
