# Job Application Assistant

FastAPI backend and React interface for preparing job applications with separate employee and candidate accounts. The local employee demo login remains available. Candidates can create and sign into their own account with an email and password, then manage their own resume, supporting documents, application history, and optional Gmail/Microsoft mailbox connections. Candidate records share normalized PostgreSQL tables keyed by candidate ID; API authorization scopes reads and writes to the candidate or assigned employee rather than creating a physical table per candidate.

## Start

Run the complete local stack from Windows:

```bat
start-dev.bat
```

This starts PostgreSQL, Redis, the FastAPI backend, and the Vite frontend in separate terminals.

1. Install Python 3.12+, PostgreSQL, Memurai, and Node.js.
2. `Copy-Item .env.example .env`; set `API_TOKEN`, `POSTGRES_URI`, and `OPENAI_API_KEY` for the application.
3. `python -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r backend/requirements.txt`
4. `playwright install chromium`
5. Set `OPENAI_MODEL` and `OPENAI_VISION_MODEL` in `.env`; both default to `gpt-4o-mini`.
6. Start PostgreSQL and Memurai. `start-dev.bat` can start Memurai when it is installed.
7. `python -m uvicorn backend.main:app --host 127.0.0.1 --port 8001` (API at localhost:8001; do not use `--reload` on Windows because Playwright needs subprocess support)
8. In another terminal: `cd frontend; npm install; npm run dev` (UI at localhost:5173)

### Redis-compatible service on Windows

Install Memurai Developer from an Administrator terminal:

```powershell
winget install --id Memurai.MemuraiDeveloper --exact
```

Memurai installs as a Windows service on port `6379`. Check or start it, then verify:

```powershell
net start Memurai
memurai-cli ping
```

The CLI should print `PONG`. The app uses the Redis protocol at `localhost:6379`.

For local testing only, the employee demo login is `demo@example.com` / `DemoPass123!`. Candidate accounts must be registered normally or created by an employee; no candidate demo account is included.

### Multi-user setup

1. Configure a long random `API_TOKEN`, the PostgreSQL connection, and a generated Fernet key for `CREDENTIALS_ENCRYPTION_KEY` in `.env`. Never commit `.env`.
2. To provision the first administrator, set `BOOTSTRAP_SUPER_ADMIN_EMAIL` and a unique `BOOTSTRAP_SUPER_ADMIN_PASSWORD` (at least 6 characters) before starting the backend. Startup creates the account only if that email does not already exist; remove the bootstrap values after provisioning.
3. Sign in as the super-admin to create employee/admin accounts and assign candidates. Candidates register independently from the Candidate login screen. Employees only select from their assigned candidates in the application workflow.
4. Configure candidate Google OAuth with `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET` (or `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`), the mailbox callback URI (`GOOGLE_MAILBOX_REDIRECT_URI` or `GOOGLE_REDIRECT_URI`), and only the Gmail read-only scope. Configure Microsoft OAuth for its redirect URI and delegated `User.Read` / `Mail.Read` permissions. The separate platform Gmail sender and redirect URI are only needed for the optional invitation API, not candidate self-registration. No live provider credentials are included in this repository.
5. Candidates upload their resume and optional supporting document once from the candidate dashboard. The latest uploads are reused automatically for later applications; uploading another file replaces the current version while keeping prior versions available to view or download. Candidates can manage these documents and connect or disconnect mailbox access from their dashboard. OAuth state is short-lived and single-use; mailbox tokens are encrypted at rest and the connected address must match the candidate account email. Matching mailbox consent marks the candidate email as verified; it is optional and not required for candidate sign-in.

The UI proxies `/api` requests to localhost:8001; keep both development servers running. API docs: `http://localhost:8001/docs`. When a login page presents a recognized OTP field, the application checks the candidate's connected Google mailbox for a recent, unique code addressed to that candidate and correlated with the job/login domain. The code is entered only in a recognized OTP field; ambiguous, unavailable, Microsoft, CAPTCHA, password-change, or unsupported login steps remain manual. OTP values are not stored or logged. Passwords from the supporting document may be entered on the application host and exact external authentication hosts listed in `EXTERNAL_AUTH_HOSTS` (default: `accounts.google.com`); configure this comma-separated allowlist only with trusted sign-in hosts. Passkeys, MFA, and CAPTCHA remain manual. Gmail OTP retrieval uses the connected read-only OAuth mailbox; it does not use the external-login password flow. `OTP_WAIT_SECONDS` and `OTP_POLL_INTERVAL_SECONDS` configure the bounded Gmail polling window. The app never submits job applications on your behalf; users must review and submit manually on the job site. Batch requests still use FastAPI background tasks; Celery/Redis is configured but is not yet the application dispatcher. The configured OpenAI model compares form fields with resume and supporting-document facts. When a supporting document is attached, eligible unanswered narrative questions may receive grounded drafts; successfully filled drafts are appended to that existing PDF/DOCX for future applications. Unsupported, legal, eligibility, demographic, consent, or attestation questions remain blank. The supporting document is retained in the app and only the resume is uploaded to the job portal. Resume/supporting-document text and form screenshots are sent to the configured OpenAI API for field matching and drafting. Job URLs must resolve to public IP addresses. `ALLOWED_DOMAINS` is empty by default for local development; set it to comma-separated domain suffixes (for example, `greenhouse.io,lever.co`) to restrict destinations in deployment.

Celery worker entry point: `celery -A backend.workers.celery_app.celery worker --loglevel=INFO`. Batch requests currently use FastAPI background tasks; production wiring to Celery and LangGraph checkpoints remains incomplete. CAPTCHA/MFA and auth barriers require manual handling. Before production use, add deployment-grade rate limiting, secure secret management, retention controls, and security review.
