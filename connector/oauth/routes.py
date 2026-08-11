import html

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from mcp.server.auth.provider import construct_redirect_uri


def render_approve_form(
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    state: str,
    scope: str,
    explicit: str = "1",
    error: str | None = None,
) -> str:
    error_html = f'<p style="color:red">{html.escape(error)}</p>' if error else ""
    return f"""
    <html>
      <body>
        <h1>Approve access?</h1>
        <p>A client is requesting access to your keeper data.</p>
        {error_html}
        <form method="POST" action="/oauth/approve">
          <input type="hidden" name="client_id" value="{html.escape(client_id)}">
          <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}">
          <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}">
          <input type="hidden" name="state" value="{html.escape(state)}">
          <input type="hidden" name="scope" value="{html.escape(scope)}">
          <input type="hidden" name="explicit" value="{html.escape(explicit)}">
          <label>Secret: <input type="password" name="secret" autofocus></label>
          <button type="submit">Approve</button>
        </form>
      </body>
    </html>
    """


async def approve_get(provider, request: Request) -> HTMLResponse:
    params = request.query_params
    html_body = render_approve_form(
        client_id=params.get("client_id", ""),
        redirect_uri=params.get("redirect_uri", ""),
        code_challenge=params.get("code_challenge", ""),
        state=params.get("state", ""),
        scope=params.get("scope", ""),
        explicit=params.get("explicit", "1"),
    )
    return HTMLResponse(html_body)


async def approve_post(provider, request: Request) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    client_id = str(form.get("client_id", "") or "")
    redirect_uri = str(form.get("redirect_uri", "") or "")
    code_challenge = str(form.get("code_challenge", "") or "")
    state = str(form.get("state", "") or "")
    scope = str(form.get("scope", "") or "")
    explicit = str(form.get("explicit", "1") or "1")
    secret = str(form.get("secret", "") or "")

    try:
        secret_ok = provider.check_approval_secret(secret)
    except TypeError:
        secret_ok = False

    if not secret_ok:
        html_body = render_approve_form(
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_challenge=code_challenge,
            state=state,
            scope=scope,
            explicit=explicit,
            error="Incorrect secret",
        )
        return HTMLResponse(html_body, status_code=401)

    if await provider.get_client(client_id) is None:
        html_body = render_approve_form(
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_challenge=code_challenge,
            state=state,
            scope=scope,
            explicit=explicit,
            error="Unknown client",
        )
        return HTMLResponse(html_body, status_code=400)

    scopes = scope.split() if scope else []
    code = await provider.mint_authorization_code(
        client_id=client_id,
        code_challenge=code_challenge,
        redirect_uri=redirect_uri,
        scopes=scopes,
        redirect_uri_provided_explicitly=(explicit != "0"),
    )
    final_url = construct_redirect_uri(redirect_uri, code=code, state=state or None)
    return RedirectResponse(url=final_url, status_code=302)
