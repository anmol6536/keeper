# Deploy — v1 (VM, TLS, OAuth)

Per `PLAN.md` §6: move the connector from local-only plain HTTP to the VM already hosting
Anmol's site, in front of nginx for TLS termination, gated by the connector's own OAuth 2.1
approval flow.

## One-time setup on the VM

1. **Point DNS** at the VM: `assistant.anmol-gorakshakar.com` → the VM's IP.

2. **Get a TLS cert** (certbot, standard webroot flow):
   ```bash
   sudo mkdir -p /var/www/certbot
   sudo certbot certonly --webroot -w /var/www/certbot -d assistant.anmol-gorakshakar.com
   ```
   This needs port 80 reachable and DNS already pointing at the VM. Certs land at
   `/etc/letsencrypt/live/assistant.anmol-gorakshakar.com/` — the path `deploy/nginx.conf`
   already expects.

3. **Set the approval secret and public URL:**
   ```bash
   openssl rand -hex 32   # copy the output — this becomes KEEPER_APPROVAL_SECRET
   ```
   Add to `.env` on the VM (alongside the existing `POSTGRES_PASSWORD`/`VOYAGE_API_KEY` values):
   ```
   KEEPER_APPROVAL_SECRET=<paste the generated value>
   KEEPER_PUBLIC_URL=https://assistant.anmol-gorakshakar.com
   ```
   You'll be asked for this secret once, in your browser, the first time Claude tries to connect
   — not on every request. Keep it somewhere safe; you'll need it again if you ever need to
   re-approve a client (e.g. after revoking one, or connecting a new device).

4. **Install the nginx config:**
   ```bash
   sudo cp deploy/nginx.conf /etc/nginx/sites-available/assistant.anmol-gorakshakar.com.conf
   sudo ln -s /etc/nginx/sites-available/assistant.anmol-gorakshakar.com.conf \
              /etc/nginx/sites-enabled/
   sudo nginx -t   # validate before reloading
   sudo systemctl reload nginx
   ```

5. **Bring up the connector on the VM** the same way as local dev — `docker compose up -d`
   from the project root (see main `README.md`). It stays bound to `127.0.0.1:8888`;
   nginx is the only thing that talks to it directly, and only over `localhost`, so it's
   never exposed to the internet without going through the connector's own OAuth
   authorization + human approval flow first.

## Registering the connector in Claude

Point Claude's connector settings at:
```
https://assistant.anmol-gorakshakar.com/mcp
```
No token to paste anywhere in Claude's settings — just the URL. When Claude first tries to use
the connector, it will open a browser tab asking you to approve access; enter the
`KEEPER_APPROVAL_SECRET` value there once. Claude then holds an OAuth token it refreshes
automatically going forward.

## Rotating the token

Update `KEEPER_APPROVAL_SECRET` in `.env`, restart the connector (`docker compose up -d --build
connector`), and re-approve next time Claude connects — no nginx reload involved anymore (that
whole mechanism moved into the connector).

## Notes

- Auth is now handled entirely by the connector's own OAuth 2.1 provider (see
  `docs/superpowers/specs/2026-08-11-oauth-connector-auth-design.md`) — nginx only does TLS
  termination and reverse-proxying, no auth logic of its own. Access/refresh tokens are stored
  and validated by the connector against Postgres (`oauth_access_tokens`/`oauth_refresh_tokens`),
  not checked as a plain string at the nginx layer.
- `KEEPER_APPROVAL_SECRET` is gitignored via `.env` — never commit the real secret.
