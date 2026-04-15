# CM-AI API (Module 8 Bootstrap)

## Run

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
alembic upgrade head
python -m app.scripts.migrate_all_tenants
uvicorn app.main:app --reload --port 8000
``` 

Architecture notes:

- The central DB stores the superadmin user, tenant registry, and `user_tenant_mappings`.
- Each tenant has its own tenant DB for tenant users, invitations, projects, folders, documents, and tenant refresh tokens.
- The API provisions the demo tenant database during bootstrap when the backing database supports tenant provisioning.
- Tenant schema changes must also be applied to all registered tenant databases.

If dependencies were already installed before recent changes, run `pip install -e .` again to refresh the environment.

Apply tenant migrations to every registered tenant:

```bash
python -m app.scripts.migrate_all_tenants
```

Install test dependencies:

```bash
pip install -e .[dev]
```

Run tests:

```bash
python -m pytest tests -q
```

For local web integration, CORS is enabled for:

- `http://localhost:3000`
- `http://127.0.0.1:3000`

`DATABASE_URL` can be set in `.env` for PostgreSQL, for example:

Worker/service integration uses a shared token:

```env
WORKER_SERVICE_TOKEN=replace-with-a-long-random-token
```

Document uploads use AWS S3. Set these in `.env`:

```env
AWS_ACCESS_KEY_ID=your-access-key
AWS_SECRET_ACCESS_KEY=your-secret-key
AWS_DEFAULT_REGION=ap-southeast-1
AWS_BUCKET=your-s3-bucket
```

## Seed Users

- `superadmin@cm-ai.local` / `SuperAdmin123!`
- `admin@cm-ai.local` / `Admin123!`
- `engineer@cm-ai.local` / `Engineer123!`

Login flow:

- Superadmin login uses `POST /api/v1/auth/login` without `X-Tenant-ID`.
- Tenant users should call `POST /api/v1/auth/lookup` first, then pass the returned tenant in `X-Tenant-ID` to `POST /api/v1/auth/login`.
- Tenant-scoped API routes and worker routes require a valid `X-Tenant-ID`.

## Endpoints

- `GET /health`
- `POST /api/v1/auth/login`
- `POST /api/v1/auth/lookup`
- `POST /api/v1/auth/refresh`
- `POST /api/v1/auth/logout`
- `GET /api/v1/auth/me`
- `GET /api/v1/auth/users`
- `GET /api/v1/auth/users/{user_id}` (admin)
- `POST /api/v1/auth/users` (admin)
- `PATCH /api/v1/auth/users/{user_id}` (admin)
- `DELETE /api/v1/auth/users/{user_id}` (admin)
- `POST /api/v1/auth/invitations` (admin)
- `GET /api/v1/auth/invitations` (admin)
- `GET /api/v1/auth/invitations/{token}`
- `POST /api/v1/auth/invitations/{token}/accept`
- `GET /api/v1/projects` (auth)
- `POST /api/v1/projects` (admin)
- `GET /api/v1/projects/{project_id}/management` (admin)
- `PATCH /api/v1/projects/{project_id}` (admin)
- `DELETE /api/v1/projects/{project_id}` (admin)
- `GET /api/v1/projects/{project_id}` (project access required)
- `GET /api/v1/projects/{project_id}/access-check` (project access required)
- `GET /api/v1/projects/{project_id}/folders` (project access required)
- `GET /api/v1/projects/{project_id}/documents` (project access required)
- `GET /api/v1/projects/{project_id}/documents/{document_id}` (project access required)
- `POST /api/v1/projects/{project_id}/documents` (project access required)
- `POST /api/v1/projects/{project_id}/documents/upload` (project access required, multipart upload to S3)
- `PATCH /api/v1/projects/{project_id}/documents/{document_id}/status` (project access required)
- `GET /api/v1/worker/documents` (worker token)
- `POST /api/v1/worker/documents/claim` (worker token)
- `GET /api/v1/worker/documents/{document_id}` (worker token)
- `GET /api/v1/worker/documents/{document_id}/access` (worker token)
- `PATCH /api/v1/worker/documents/{document_id}/status` (worker token)

## AI Worker Handoff

The app now exposes a worker-facing document handoff layer for the AI team.

Auth:
- send `X-Worker-Token: <WORKER_SERVICE_TOKEN>`
- send `X-Tenant-ID: <tenant_id>` for the tenant queue you want the worker to operate on

Typical worker flow:
1. `GET /api/v1/worker/documents?status=uploaded`
2. `POST /api/v1/worker/documents/claim`
3. `GET /api/v1/worker/documents/{document_id}`
4. `GET /api/v1/worker/documents/{document_id}/access`
5. Fetch file from signed S3 URL
6. `PATCH /api/v1/worker/documents/{document_id}/status`

Current intended statuses:
- `uploaded`
- `parsing`
- `indexed`
- `failed`

Leasing behavior:
- claimed documents are hidden from the available worker queue until the lease expires
- moving a document to a new status clears the active lease
