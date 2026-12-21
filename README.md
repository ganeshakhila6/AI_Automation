# Job Application Assistant

Backend API (FastAPI) and minimal React interface for reviewing a resume and preparing job applications. Playwright opens each HTTPS job page in a visible Chromium window and fills clearly matched, empty fields from the reviewed profile and can attach the uploaded resume to resume/CV file inputs. It does not answer unknown questions, bypass CAPTCHA, or submit forms. When a sign-in page is detected, it can fill the login email from the resume and wait for the user to enter any password or verification code manually. Passwords and verification codes are never collected by the app or stored in PostgreSQL.

## Start

Run the complete local stack from Windows:

```bat
start-dev.bat
```

This starts PostgreSQL, Redis, Ollama, the FastAPI backend, and the Vite frontend in separate terminals.

1. Install Python 3.12+, PostgreSQL, Redis, and Node.js.
2. `Copy-Item .env.example .env`; set `API_TOKEN` and `POSTGRES_URI` for the `AI_Automation_DB` database.
3. `python -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r backend/requirements.txt`
4. `playwright install chromium`
5. Install Ollama and download the text model with `ollama pull qwen2.5:3b`. Screenshot-guided filling requires `ollama pull qwen2.5vl:7b`; set `OLLAMA_VISION_MODEL=qwen2.5vl:7b` in `.env`.
Set `OLLAMA_NUM_CTX=32768` to give vision/text requests enough context.
6. Start Ollama, PostgreSQL, and Redis services.
7. `python -m uvicorn backend.main:app --host 127.0.0.1 --port 8001` (API at localhost:8001; do not use `--reload` on Windows because Playwright needs subprocess support)
8. In another terminal: `cd frontend; npm install; npm run dev` (UI at localhost:5173)

Use the demo login shown on the login page: `demo@example.com` / `DemoPass123!`. These public demo credentials are for local testing only and are not suitable for deployment. The UI proxies `/api` requests to localhost:8001; keep both development servers running. API docs: `http://localhost:8001/docs`. Page 1 lets you edit the candidate name, upload a resume and add HTTPS job links. Each Start click creates a fresh application attempt and opens a new Playwright page for each distinct URL in that request. If the URL is a job details page, the browser follows a recognized Apply link or a non-submit Apply button and waits for the application fields. If the company requires sign-in, the resume email is filled when available; the user must enter passwords or verification codes directly in the Playwright window. The automation resumes after sign-in, but credentials are never stored. Page 2 shows sent, pending and successful counts; after submitting manually on the job site, confirm it in the application progress card to update the counts. The app never submits forms on your behalf. The local Ollama model compares field labels, names, placeholders and accessible form context with resume facts semantically, including aliases such as e-mail/contact email and most-recent-employer/company. It selects a recent employer only when the resume chronology supports it. Every filled value must have exact resume evidence; sensitive, consent, ambiguous or unsupported fields remain blank. Resume data is sent only to the local Ollama endpoint, which must be a loopback address. Job URLs must resolve to public IP addresses. `ALLOWED_DOMAINS` is empty by default for local development; set it to comma-separated domain suffixes (for example, `greenhouse.io,lever.co`) to restrict destinations in deployment.

Celery worker entry point: `celery -A backend.workers.celery_app.celery worker --loglevel=INFO`. Batch requests currently use FastAPI background tasks; production wiring to Celery and LangGraph checkpoints remains incomplete. CAPTCHA/MFA and auth barriers require manual handling. Do not use with real candidate data until multi-user auth, rate limiting, isolated storage and audit retention are deployed.
