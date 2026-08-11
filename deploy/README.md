# Deploy — v1 (VM, TLS, bearer auth)

Per `PLAN.md` §6: move the connector from local-only plain HTTP to the VM already hosting
Anmol's site, in front of nginx for TLS termination, gated by a bearer token.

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

3. **Seed the bearer token:**
   ```bash
   sudo mkdir -p /etc/nginx/secrets
   openssl rand -hex 32   # copy the output
   sudo cp deploy/secrets/mcp_token.conf.example /etc/nginx/secrets/mcp_token.conf
   sudo $EDITOR /etc/nginx/secrets/mcp_token.conf   # paste the token after "Bearer "
   sudo chmod 600 /etc/nginx/secrets/mcp_token.conf
   ```
   Keep the raw token value somewhere safe — you'll paste it into Claude's connector
   settings as the bearer token when registering the connector (never typed in chat,
   never in the URL — per PLAN.md §6).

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
   never exposed to the internet without going through the bearer-token check first.

## Registering the connector in Claude

Point Claude's connector settings at:
```
https://assistant.anmol-gorakshakar.com/mcp
```
with the bearer token generated in step 3. Requests without a matching
`Authorization: Bearer <token>` header get a `401` before ever reaching the connector.

## Rotating the token

Edit `/etc/nginx/secrets/mcp_token.conf` with the new value, `nginx -t`, then
`systemctl reload nginx` — no connector restart needed. Update the token in Claude's
connector settings to match.

## Notes

- The token is checked entirely at the nginx layer via a plain string comparison
  against the `Authorization` header — no per-token hashing/revocation (the `tokens`
  table in the schema is unused by this scheme). Fine for a single-user v1; would need
  real per-token storage (the `tokens` table exists for this) if this ever became
  multi-user.
- `deploy/secrets/mcp_token.conf` is gitignored — never commit the real token.
