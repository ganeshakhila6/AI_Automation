# Job Application Assistant

Backend API (FastAPI) and minimal React interface for reviewing a resume and preparing job applications. Playwright opens each HTTPS job page in a visible Chromium window and fills only clearly matched, empty fields from the reviewed profile. It does not upload files, answer unknown questions, bypass login/CAPTCHA, or submit forms.

## Start

1. Install Python 3.12+, MongoDB, Redis, and Node.js.
2. `Copy-Item .env.example .env` and set a long random `API_TOKEN`.
3. `python -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r backend/requirements.txt`
4. `playwright install chromium`
5. Install Ollama and download the local model with `ollama pull qwen2.5:3b`.
6. Start Ollama, MongoDB, and Redis services.
7. `uvicorn backend.main:app --reload --port 8001` (API at localhost:8001)
8. In another terminal: `cd frontend; npm install; npm run dev` (UI at localhost:5173)

Bearer token is sent by the UI. Current auth is a single local operator token, not multi-user identity. API docs: `http://localhost:8001/docs`. Upload PDF/DOCX, review and save the parsed profile, then start with HTTPS job links. The local Ollama model maps resume facts to visible form fields; answers without exact resume evidence and sensitive or consent fields are left blank. Review and finish the form manually in the opened browser; nothing is submitted. Resume data is sent only to the local Ollama endpoint, which must be a loopback address. Job URLs must resolve to public IP addresses. `ALLOWED_DOMAINS` is empty by default for local development; set it to comma-separated domain suffixes (for example, `greenhouse.io,lever.co`) to restrict destinations in deployment.

Celery worker entry point: `celery -A backend.workers.celery_app.celery worker --loglevel=INFO`. Batch requests currently use FastAPI background tasks; production wiring to Celery and LangGraph checkpoints remains incomplete. CAPTCHA/MFA and auth barriers require manual handling. Do not use with real candidate data until multi-user auth, rate limiting, isolated storage and audit retention are deployed.
