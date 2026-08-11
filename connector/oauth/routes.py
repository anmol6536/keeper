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
    )
    return HTMLResponse(html_body)


async def approve_post(provider, request: Request) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    client_id = form.get("client_id", "")
    redirect_uri = form.get("redirect_uri", "")
    code_challenge = form.get("code_challenge", "")
    state = form.get("state", "")
    scope = form.get("scope", "")
    secret = form.get("secret", "")

    if not provider.check_approval_secret(secret):
        html_body = render_approve_form(
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_challenge=code_challenge,
            state=state,
            scope=scope,
            error="Incorrect secret",
        )
        return HTMLResponse(html_body, status_code=401)

    scopes = scope.split() if scope else []
    code = await provider.mint_authorization_code(
        client_id=client_id,
        code_challenge=code_challenge,
        redirect_uri=redirect_uri,
        scopes=scopes,
    )
    final_url = construct_redirect_uri(redirect_uri, code=code, state=state or None)
    return RedirectResponse(url=final_url, status_code=302)
