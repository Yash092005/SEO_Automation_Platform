# EC2 backend deployment runbook — issue-wise AI recommendations

Scope: deploy the updated **backend** to the *existing* EC2 instance. No new instance, no Render.

## What changed (and what did not)

| | |
|---|---|
| New endpoints | `GET /api/websites/{id}/ai-assistant/issues`, `GET …/issues/{issue_key}`, `POST …/issues/prioritise` |
| Changed endpoint | `GET /api/websites/{id}/pages` gains an **optional** `issue_key` query param |
| DB schema | **No migration.** AI output is cached inside the existing `website_ai_briefs.payload` JSON |
| Dependencies | **None added** (`groq` already required; needs a version that accepts `reasoning_effort`, i.e. ≥ 0.31) |
| Env vars | **None added.** Uses the existing `GROQ_API_KEY` / `LLM_PROVIDER` / `GROQ_MODEL` |
| Compatibility | Additive. The currently deployed frontend keeps working against the new backend. Deploy the backend **first**, then the frontend (Vercel) — the new "By issue" tab calls the new endpoints. |

Files: `backend/app/services/ai/issue_recommendations.py` (new), `backend/app/api/routes/ai_assistant.py`,
`backend/app/api/routes/pages.py`, `backend/app/services/ai/website_brief.py`, `backend/app/services/ai/providers/*`.

## 0. Access needed

Run these from a machine that can SSH to the instance: the instance's public DNS/IP, the login user
(`ubuntu` / `ec2-user`), and the `.pem` key. Nothing below prints secrets; do not paste `.env` contents anywhere.

```bash
ssh -i /path/to/key.pem <user>@<ec2-host>
```

## 1. Inspect how the backend runs (read-only)

```bash
# What is listening, and who owns it?
sudo ss -ltnp | grep -E ':(80|443|8000|8080)\b'

# Docker?
docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Ports}}' 2>/dev/null
docker compose ls 2>/dev/null

# systemd / pm2 / supervisor?
systemctl list-units --type=service --no-pager | grep -i -E 'seo|uvicorn|gunicorn|api'
pm2 ls 2>/dev/null; sudo supervisorctl status 2>/dev/null

# Reverse proxy
sudo nginx -T 2>/dev/null | grep -E 'server_name|proxy_pass|proxy_read_timeout'

# Where is the app, and is it a git checkout?
ps aux | grep -E 'uvicorn|gunicorn' | grep -v grep
```

Note the app directory (`APP_DIR`, the folder containing `backend/` or `app/`), the runtime
(docker compose / systemd+venv / pm2), and the proxy's `proxy_read_timeout` (the AI run is a background
task, so the default 60 s is fine).

## 2. Back up (before touching anything)

```bash
APP_DIR=/path/to/app            # from step 1
TS=$(date +%Y%m%d-%H%M%S); BK=~/backup-$TS; mkdir -p "$BK"

# code + config (env files stay on the box, mode 600)
cd "$APP_DIR" && git rev-parse HEAD > "$BK/previous-commit.txt" && git status --short > "$BK/git-status.txt"
sudo tar czf "$BK/app-config.tgz" --exclude=node_modules --exclude=.venv --exclude=__pycache__ \
  "$APP_DIR"/.env "$APP_DIR"/backend/.env "$APP_DIR"/docker-compose*.yml 2>/dev/null; chmod 600 "$BK"/app-config.tgz
sudo cp /etc/nginx/sites-enabled/* "$BK"/ 2>/dev/null

# database (no schema change, but take a snapshot anyway). Pick the line that matches your DB:
docker exec <db-container> pg_dump -U <user> <dbname> | gzip > "$BK/db.sql.gz"
# pg_dump "$DATABASE_URL" | gzip > "$BK/db.sql.gz"
```

## 3. Deploy

Get the new code onto the instance (whichever you already use — `git pull` from the repo, or `rsync` of `backend/`).
**Do not overwrite** `.env` / `backend/.env`.

```bash
cd "$APP_DIR" && git fetch origin && git pull --ff-only origin main   # or: rsync -av --exclude '.env' backend/ <host>:$APP_DIR/backend/
```

Then restart using **whatever step 1 found**:

**Docker Compose** (the image is built from `backend/`, so rebuild):
```bash
cd "$APP_DIR" && docker compose build api && docker compose up -d api   # include worker services if they run this code
docker compose logs --tail=50 api
```

**systemd + virtualenv**:
```bash
cd "$APP_DIR/backend" && source .venv/bin/activate && pip install -r requirements.txt   # no new deps; harmless
python -c "import groq; print(groq.__version__)"                                         # must be >= 0.31
sudo systemctl restart <service-name> && sudo systemctl status <service-name> --no-pager
```

**pm2**: `pm2 restart <name> --update-env && pm2 logs <name> --lines 50`

## 4. Verify

```bash
API=https://<your-api-host>             # the base URL the frontend uses
curl -fsS $API/health

# Authenticated checks (use a real login; do not hard-code credentials in shell history):
TOKEN=$(curl -fsS -X POST $API/api/auth/login -H 'Content-Type: application/json' \
        -d '{"email":"<you>","password":"<pw>"}' | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')
H="Authorization: Bearer $TOKEN"

curl -fsS -H "$H" $API/api/websites/1/ai-assistant/issues | python3 -m json.tool | head -40
curl -fsS -H "$H" "$API/api/websites/1/pages?issue_key=orphan_page&limit=1" | python3 -c 'import sys,json; print("orphan_page total:", json.load(sys.stdin)["total"])'
curl -fsS -X POST -H "$H" $API/api/websites/1/ai-assistant/issues/prioritise      # {"status":"pending"}; then re-GET .../issues until status=completed
```

Pass criteria: `/health` is 200; `…/issues` lists issues whose `affected_pages` equals the `total` of
`/pages?issue_key=<key>` for each key; after `prioritise`, `status` becomes `completed` (or `failed` with an
`error` — the list still works either way). Watch logs for `Issue prioritisation failed` lines.

## 5. Rollback

```bash
cd "$APP_DIR" && git checkout $(cat ~/backup-<TS>/previous-commit.txt)
# then restart exactly as in step 3. No DB rollback is needed (no schema change; cached AI output is inert JSON).
```

## Provider note (Groq limits seen in testing)

On the tier used for testing, `openai/gpt-oss-20b` was capped at 8,000 tokens/min and `llama-3.3-70b-versatile`
returned `model_not_found`. The prioritisation call is sized for that (≈3.5k prompt + ≤4.2k completion), retries once
with fewer issues if the provider rejects the request, and records any failure in the brief instead of raising. If the
EC2 environment sets `GROQ_MODEL` to a model the key cannot access, prioritisation will report `failed` with the
provider error while the audit-based list keeps working.
