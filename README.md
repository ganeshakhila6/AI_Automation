# Job Application Assistant

Backend API (FastAPI) and minimal React interface for reviewing a resume and preparing job applications. Playwright opens each HTTPS job page in a visible Chromium window and fills only clearly matched, empty fields from the reviewed profile. It does not upload files, answer unknown questions, bypass login/CAPTCHA, or submit forms.

## Start

1. Install Python 3.12+, MongoDB, Redis, and Node.js.
2. `Copy-Item .env.example .env` and set a long random `API_TOKEN`.
3. `python -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r backend/requirements.txt`
4. `playwright install chromium`
5. Install Ollama and download the local model with `ollama pull qwen2.5:3b`.
6. Start Ollama, MongoDB, and Redis services.
7. `python -m uvicorn backend.main:app --host 127.0.0.1 --port 8001` (API at localhost:8001; do not use `--reload` on Windows because Playwright needs subprocess support)
8. In another terminal: `cd frontend; npm install; npm run dev` (UI at localhost:5173)

Use the demo login shown on the login page: `demo@example.com` / `DemoPass123!`. These public demo credentials are for local testing only and are not suitable for deployment. The UI proxies `/api` requests to localhost:8001; keep both development servers running. API docs: `http://localhost:8001/docs`. Page 1 lets you edit the candidate name, upload a resume and add HTTPS job links. Page 2 shows sent, pending and successful counts; after submitting manually on the job site, confirm it in the application progress card to update the counts. The app never submits forms on your behalf. The local Ollama model maps resume facts to visible form fields; answers without exact resume evidence and sensitive or consent fields are left blank. Resume data is sent only to the local Ollama endpoint, which must be a loopback address. Job URLs must resolve to public IP addresses. `ALLOWED_DOMAINS` is empty by default for local development; set it to comma-separated domain suffixes (for example, `greenhouse.io,lever.co`) to restrict destinations in deployment.

Celery worker entry point: `celery -A backend.workers.celery_app.celery worker --loglevel=INFO`. Batch requests currently use FastAPI background tasks; production wiring to Celery and LangGraph checkpoints remains incomplete. CAPTCHA/MFA and auth barriers require manual handling. Do not use with real candidate data until multi-user auth, rate limiting, isolated storage and audit retention are deployed.
