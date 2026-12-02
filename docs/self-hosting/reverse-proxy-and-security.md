# Reverse proxy, security, and access control

Expose Paladio safely behind **Caddy**, **Nginx**, or **Traefik** with WebSocket upgrade support for `/api/ws/*`, enforce production cryptographic keys and container hardening, manage trip access control, and reset locked-out passwords from the server CLI.

## Production security checklist

Running Paladio on a LAN or public domain with `ENVIRONMENT=production` activates strict startup and encryption invariants across `backend/app/core/`.

1. **Generate dedicated secrets**: Set high-entropy values for `POSTGRES_PASSWORD`, `JWT_SECRET_KEY` (`openssl rand -hex 32`), and `WALLET_ENCRYPTION_KEY` (valid 32-byte URL-safe base64 Fernet key generated via `openssl rand 32 | openssl base64 -A | tr '+/' '-_'`). `scripts/install/install.sh` generates these automatically and writes `.env` with `chmod 600`. If `JWT_SECRET_KEY` or `WALLET_ENCRYPTION_KEY` is omitted, Paladio auto-generates and persists `0600` keys in `/data/.jwt_secret` and `/data/.wallet_key` when `/data` is writable, and fails fast in `ENVIRONMENT=production` if `/data` is not writable. `WALLET_ENCRYPTION_KEY` encrypts Bookings Wallet `access_code` and `barcode_value` fields; optional LLM, embedding, and integration keys are stored in PostgreSQL `system_config` and masked in API responses.
2. **Restrict CORS origins & configure public API URL**: When exposing Paladio at a public domain behind TLS, set `ALLOWED_ORIGINS=https://paladio.example.com` on `api` and `PALADIO_PUBLIC_API_URL=https://paladio.example.com/api` on `frontend`.
3. **Keep public registration closed**: Leave `ALLOW_PUBLIC_REGISTRATION=false` (the default) and create household or team accounts from **Settings** (`/config` under **Authorized Users**).
4. **Harden containers and keep internal services off the host**: `docker-compose.yml` sets `security_opt: [no-new-privileges:true]`, runs app and Valhalla services as non-root UID `10001` (with `migrate` dropping privileges via `setpriv`), and keeps PostgreSQL (`5432`), Redis (`6379`), and Valhalla (`8002`) strictly on the internal Docker network so only `frontend` (`3000`) and `api` (`8000`) bind host ports (add `docker-compose.dev.yml` only when you need localhost DB/Redis/Valhalla ports for local development).

## Reverse proxy configurations (with WebSockets)

Route `/api/*` to `127.0.0.1:8000` (backend FastAPI) and all remaining traffic to `127.0.0.1:3000` (Next.js frontend), preserving `Upgrade` and `Connection` headers for `/api/ws/stream` and `/api/ws/trip-agent/{trip_id}`.

!!! warning "Keep `/mcp` local unless `MCP_ALLOWED_HOSTS` is set"
    By default, `verify_origin_and_host` (`backend/app/mcp/auth.py`) and FastMCP transport security restrict `/mcp` `Host` and `Origin` headers to `localhost`, `127.0.0.1`, `0.0.0.0`, and `::1` to block DNS rebinding. If you expose `/mcp` behind a TLS reverse proxy, set `MCP_ALLOWED_HOSTS=paladio.example.com` on the `api` service and forward `/mcp` with `Host $host` (otherwise connect locally, over `stdio` with `PALADIO_API_TOKEN`, or via an SSH tunnel / private VPN).

=== "Caddy"

    ```caddyfile
    paladio.example.com {
        handle /api/* {
            reverse_proxy 127.0.0.1:8000
        }
        handle {
            reverse_proxy 127.0.0.1:3000
        }
    }
    ```

=== "Nginx"

    ```nginx
    server {
        listen 443 ssl http2;
        server_name paladio.example.com;

        location /api/ {
            proxy_pass http://127.0.0.1:8000;
            proxy_http_version 1.1;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection "upgrade";
            proxy_set_header Host $host;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_read_timeout 3600s;
        }

        location / {
            proxy_pass http://127.0.0.1:3000;
            proxy_http_version 1.1;
            proxy_set_header Host $host;
            proxy_set_header X-Forwarded-Proto $scheme;
        }
    }
    ```

=== "Traefik (Docker labels)"

    ```yaml
    # Add these labels to your api and frontend services when routing via Traefik:
    # api:
    #   - "traefik.http.routers.paladio-api.rule=Host(`paladio.example.com`) && PathPrefix(`/api`)"
    #   - "traefik.http.services.paladio-api.loadbalancer.server.port=8000"
    # frontend:
    #   - "traefik.http.routers.paladio-ui.rule=Host(`paladio.example.com`)"
    #   - "traefik.http.services.paladio-ui.loadbalancer.server.port=3000"
    ```

## Authentication, trip RBAC, and password resets

Paladio protects user credentials with `PBKDF2-HMAC-SHA256` (100,000 iterations, 32-byte random salt, constant-time `hmac.compare_digest`), HS256 JWTs, and per-trip access control (`backend/app/core/access.py`).

- **Trip access levels**: `OWNER` (`trip.user_id == user.id`) and `EDITOR` (any `TripParticipantModel` linked to that user account), with `VIEWER` enforced as the minimum read-only threshold in `assert_trip_access`. Unowned local trips (`trip.user_id IS NULL`) grant local `OWNER` access automatically in single-user self-hosted deployments.
- **Sovereign CLI password reset**: If an administrator loses their password, reset it interactively on the host so the new password never appears in shell history or process listings:

```bash
docker compose exec -it api python scripts/reset_password.py admin
```

- **Reporting vulnerabilities**: Report security bugs privately via [GitHub Security Advisories](https://github.com/Leandro-Juan/paladio/security/advisories/new) following [SECURITY.md](https://github.com/Leandro-Juan/paladio/blob/main/.github/SECURITY.md), never in a public issue or PR.
