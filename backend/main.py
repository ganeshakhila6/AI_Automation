from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import ipaddress
import logging
import mimetypes
import re
import hashlib
import base64
from urllib.parse import quote, urlparse
from pathlib import Path
from uuid import uuid4
import asyncio, secrets
from fastapi import FastAPI, UploadFile, File, Form, Header, HTTPException, BackgroundTasks, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, HttpUrl
from fastapi.responses import RedirectResponse
from playwright.async_api import Browser, Page, Playwright, async_playwright
from playwright.async_api import Error as PlaywrightError
from backend.config import (
    DEMO_EMAIL,
    DEMO_PASSWORD,
    MIN_PASSWORD_LENGTH,
    settings,
)
from backend.database.postgres import db, initialize
from backend.browser.fill import advance_if_page_valid, fill_safe
from backend.browser.form_inspector import (
    accept_location_permission_prompt,
    accept_data_privacy_agreement,
    dismiss_optional_save_progress_modal,
    fill_portal_credentials,
    fill_signup_profile_fields,
    fill_generic_registration_fields,
    fill_password_recovery_email,
    submit_password_recovery,
    fill_one_time_code,
    has_account_exists_message,
    click_forgot_password_action,
    has_automation_challenge,
    has_captcha_challenge,
    has_unavailable_job_message,
    has_authentication_gate,
    has_login_failure,
    click_account_creation_action,
    click_authentication_submit,
    has_cookie_consent_banner,
    has_navigation_error,
    has_one_time_code_input,
    has_application_fields,
    accept_cookie_consent,
    inspect,
    open_application_form,
    wait_for_authentication_or_application_fields,
    submit_one_time_code,
    wait_for_application_fields,
    wait_for_cookie_consent,
)
from backend.browser.portal_detector import detect
from backend.services.resume_parser import (
    extract,
    extract_portal_password,
    merge_profile,
    profile,
    supporting_profile as supporting_profile_from_text,
)
from backend.services.document_cache import cache_document, get_cached_document
from backend.services.field_mapper import OpenAIError
from backend.services.portal_credentials import encrypt_password
from backend.services.authentication import (
    hash_password,
    hash_session_token,
    verify_password,
)
from backend.services.mail_oauth import (
    OAuthConfigurationError,
    authorization_url,
    exchange_authorization_code,
    get_mailbox_identity,
    refresh_access_token,
    send_gmail_message,
)
from backend.services.gmail_otp import find_candidate_gmail_otp
from backend.utils.url_validation import validate_job_url
from backend.services.portal_credentials import decrypt_secret, encrypt_secret

logger = logging.getLogger(__name__)
browser_sessions: dict[str, tuple[Playwright, Browser, Page]] = {}
queued_application_ids: set[str] = set()
running_application_ids: set[str] = set()
batch_tasks: set[asyncio.Task] = set()
MANUAL_SUBMISSION_STATUSES = {
    "Ready for review",
    "Opened for manual entry",
    "Awaiting final approval",
    "Requires manual intervention",
}
@asynccontextmanager
async def lifespan(app):
    await initialize()
    await db.remove_candidate_demo_account()
    await db.assign_all_active_candidates_to_demo_employee()
    if settings.bootstrap_super_admin_email or settings.bootstrap_super_admin_password:
        if not settings.bootstrap_super_admin_email or not settings.bootstrap_super_admin_password:
            raise RuntimeError(
                "Set both BOOTSTRAP_SUPER_ADMIN_EMAIL and BOOTSTRAP_SUPER_ADMIN_PASSWORD"
            )
        email = settings.bootstrap_super_admin_email.strip().casefold()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise RuntimeError("BOOTSTRAP_SUPER_ADMIN_EMAIL must be a valid email address")
        if len(settings.bootstrap_super_admin_password) < MIN_PASSWORD_LENGTH:
            raise RuntimeError(
                f"BOOTSTRAP_SUPER_ADMIN_PASSWORD must contain at least {MIN_PASSWORD_LENGTH} characters"
            )
        await db.ensure_bootstrap_super_admin(
            email,
            await asyncio.to_thread(hash_password, settings.bootstrap_super_admin_password),
        )
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    await resume_waiting_application_batches()
    try:
        yield
    finally:
        await db.close()
        sessions = list(browser_sessions.values())
        browser_sessions.clear()
        for playwright, browser, _ in sessions:
            if browser.is_connected():
                await browser.close()
            await playwright.stop()
app=FastAPI(title="Job Application Assistant",version="0.1.0",lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type"],
    allow_credentials=True,
)

@app.middleware("http")
async def use_local_api_cookie(request: Request, call_next):
    cookie_token=request.cookies.get("api_token")
    if cookie_token and not request.headers.get("authorization"):
        headers=list(request.scope["headers"])
        headers.append((b"authorization",f"Bearer {cookie_token}".encode()))
        request.scope["headers"]=headers
    return await call_next(request)

async def auth(authorization: str|None):
    principal = await current_principal(authorization)
    return principal.get("candidate_id") or "local-user"

async def current_principal(authorization: str | None):
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(401, "Sign-in required")
    if settings.api_token and secrets.compare_digest(token, settings.api_token):
        return {
            "role": "employee",
            "employee_id": "demo-employee",
            "candidate_id": "local-user",
            "email": DEMO_EMAIL,
            "name": "Demo User",
        }
    principal = await db.get_auth_session(hash_session_token(token))
    if not principal:
        raise HTTPException(401, "Session expired or invalid; sign in again")
    return principal

async def require_employee(authorization: str | None):
    principal = await current_principal(authorization)
    if principal.get("role") not in {"employee", "admin", "super_admin"}:
        raise HTTPException(403, "Employee access required")
    return principal

async def authorize_candidate_access(principal: dict, candidate_id: str) -> None:
    if principal.get("role") in {"admin", "super_admin"}:
        return
    if principal.get("role") == "candidate":
        if principal.get("candidate_id") != candidate_id:
            raise HTTPException(403, "Candidate access denied")
        return
    if principal.get("role") == "employee":
        if candidate_id == "local-user" and principal.get("employee_id") == "demo-employee":
            return
        if await db.is_candidate_assigned(principal["employee_id"], candidate_id):
            return
    raise HTTPException(403, "Candidate is not assigned to this employee")

def set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        "api_token",
        token,
        max_age=settings.session_ttl_hours * 60 * 60,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        path="/api",
    )

def require_local_demo_login(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    try:
        if not ipaddress.ip_address(client_host).is_loopback:
            raise HTTPException(403, "Demo login is available only from this machine")
    except ValueError as error:
        raise HTTPException(403, "Demo login is available only from this machine") from error

class BatchIn(BaseModel):
    candidate_id: str
    resume_id: str
    supporting_document_id: str = ""
    urls: list[str]
class ProfileIn(BaseModel): profile:dict
class AnswersIn(BaseModel): answers:dict[str,str]
class ApprovalIn(BaseModel): approved:bool
class SessionLogin(BaseModel):
    email: str
    password: str
    login_role: str | None = None

class CandidateRegistration(BaseModel):
    email: str
    password: str
    name: str

class EmployeeCandidateIn(BaseModel):
    email: str
    name: str

class StaffAccountIn(BaseModel):
    email: str
    name: str
    password: str
    role: str
    team_leader_id: str | None = None


class TeamLeaderAssignmentIn(BaseModel):
    employee_id: str
    team_leader_id: str

class CandidateAssignmentIn(BaseModel):
    employee_id: str
    candidate_id: str

@app.get('/api/health')
async def health():
    try:
        await db.command("ping")
        postgres = True
    except Exception:
        postgres = False
    return {"status":"ok" if postgres else "degraded","postgres":postgres}
@app.post('/api/session/login')
async def session_login(body:SessionLogin,request:Request,response:Response):
    email = body.email.strip().casefold()
    login_role = (body.login_role or "").strip().casefold()
    if login_role not in {"", "employee", "candidate", "team_leader", "admin"}:
        raise HTTPException(422, "login_role must be employee, team_leader, admin, or candidate")
    if secrets.compare_digest(email, DEMO_EMAIL):
        if login_role == "candidate":
            raise HTTPException(403, "Employee accounts cannot log in through the candidate portal")
        if login_role == "admin":
            raise HTTPException(403, "Administrator login required")
        require_local_demo_login(request)
        if not secrets.compare_digest(body.password.strip(), DEMO_PASSWORD):
            raise HTTPException(401, "Invalid email or password")
        set_session_cookie(response, request, settings.api_token)
        return {
            "name": "Demo User",
            "email": DEMO_EMAIL,
            "role": "employee",
            "candidate_id": "local-user",
        }

    account = await db.get_candidate_account(email)
    if (
        not account
        or not await asyncio.to_thread(
        verify_password,
        body.password,
        account["password_hash"],
        )
    ):
        raise HTTPException(401, "Invalid email or password")
    role = account["role"]
    if login_role == "candidate" and role != "candidate":
        raise HTTPException(403, "Candidate login required")
    if login_role == "admin" and role not in {"admin", "super_admin"}:
        raise HTTPException(403, "Administrator login required")
    if login_role in {"employee", "team_leader"} and role not in {
        "employee",
        "team_leader",
        "admin",
        "super_admin",
    }:
        raise HTTPException(403, "Staff login required")
    token = secrets.token_urlsafe(32)
    await db.create_auth_session(
        hash_session_token(token),
        account["user_id"],
        datetime.now(timezone.utc) + timedelta(hours=settings.session_ttl_hours),
    )
    set_session_cookie(response, request, token)
    return {
        "name": account["display_name"],
        "email": account["normalized_email"],
        "role": role,
        "candidate_id": account["candidate_id"],
        "email_verified": account["email_verified"],
    }

@app.post('/api/session/register')
async def candidate_register(
    body: CandidateRegistration,
    request: Request,
    response: Response,
):
    email = body.email.strip().casefold()
    name = body.name.strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(422, "Enter a valid email address")
    if len(email) > 320:
        raise HTTPException(422, "Email address is too long")
    if len(body.password) < MIN_PASSWORD_LENGTH or len(body.password) > 1024:
        raise HTTPException(
            422,
            f"Password must be between {MIN_PASSWORD_LENGTH} and 1024 characters",
        )
    if not name or len(name) > 120:
        raise HTTPException(422, "Name must be between 1 and 120 characters")
    if secrets.compare_digest(email, DEMO_EMAIL):
        raise HTTPException(409, "That email is reserved for the employee demo account")
    password_hash = await asyncio.to_thread(hash_password, body.password)
    account = await db.create_candidate_account(
        email,
        password_hash,
        name,
    )
    if not account:
        raise HTTPException(409, "An account already exists for that email")
    await db.write_audit_log(
        account["user_id"],
        "candidate.registered",
        account["candidate_id"],
    )
    token = secrets.token_urlsafe(32)
    await db.create_auth_session(
        hash_session_token(token),
        account["user_id"],
        datetime.now(timezone.utc) + timedelta(hours=settings.session_ttl_hours),
    )
    set_session_cookie(response, request, token)
    return {
        "name": account["name"],
        "email": account["email"],
        "role": "candidate",
        "candidate_id": account["candidate_id"],
        "email_verified": False,
        "is_demo_account": False,
    }

@app.get('/api/session/me')
async def session_me(authorization: str | None = Header(None)):
    principal = await current_principal(authorization)
    return {
        "name": principal.get("name", "Demo User"),
        "email": principal.get("email", DEMO_EMAIL),
        "role": principal["role"],
        "candidate_id": principal.get("candidate_id"),
        "email_verified": principal.get("role") == "employee"
        or principal.get("email_verified", False),
    }

def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    return verifier, challenge

async def _begin_oauth(
    provider: str,
    purpose: str,
    principal: dict,
) -> dict:
    state = secrets.token_urlsafe(32)
    verifier, challenge = _pkce_pair()
    try:
        target, redirect_uri = authorization_url(
            provider,
            purpose,
            state,
            challenge,
        )
    except OAuthConfigurationError as error:
        raise HTTPException(503, str(error)) from error
    await db.create_oauth_state(
        hash_session_token(state),
        provider,
        purpose,
        principal.get("user_id"),
        principal.get("employee_id"),
        principal.get("candidate_id"),
        encrypt_secret(verifier),
        datetime.now(timezone.utc)
        + timedelta(minutes=settings.oauth_state_ttl_minutes),
    )
    return {"authorization_url": target, "redirect_uri": redirect_uri}

async def _oauth_callback(
    provider: str,
    purpose: str,
    code: str | None,
    state: str | None,
    error: str | None,
) -> RedirectResponse:
    result_key = "sender" if purpose == "sender" else "mailbox"
    frontend = settings.frontend_base_url.rstrip("/")
    if not state:
        return RedirectResponse(f"{frontend}/?{result_key}=invalid_state", status_code=303)
    state_record = await db.consume_oauth_state(hash_session_token(state))
    if (
        not state_record
        or state_record["provider"] != provider
        or state_record["purpose"] != purpose
    ):
        return RedirectResponse(f"{frontend}/?{result_key}=invalid_state", status_code=303)
    if error or not code:
        return RedirectResponse(f"{frontend}/?{result_key}=cancelled", status_code=303)

    try:
        verifier = decrypt_secret(state_record["pkce_verifier_encrypted"])
        token_data = await exchange_authorization_code(
            provider,
            code,
            verifier,
            (
                settings.google_sender_redirect_uri
                if provider == "google" and purpose == "sender"
                else settings.google_mailbox_redirect_uri
                if provider == "google"
                else settings.microsoft_mailbox_redirect_uri
            ),
        )
        identity = await get_mailbox_identity(provider, token_data["access_token"])
        refresh_token = token_data.get("refresh_token")
        if not refresh_token and purpose == "mailbox":
            existing = await db.get_candidate_mailbox_by_provider(
                state_record["candidate_id"],
                provider,
            )
            if existing:
                refresh_token = decrypt_secret(existing["refresh_token_encrypted"])
        if not refresh_token:
            raise RuntimeError(
                "Provider did not return a refresh token; revoke the old connection and reconnect with consent"
            )
        scopes = str(token_data.get("scope") or "").split()

        if purpose == "mailbox":
            candidate_id = state_record["candidate_id"]
            intended_email = await db.get_candidate_email(candidate_id)
            if not intended_email or identity["email"] != intended_email.strip().casefold():
                return RedirectResponse(
                    f"{frontend}/?mailbox=email_mismatch",
                    status_code=303,
                )
            await db.save_candidate_mailbox(
                str(uuid4()),
                candidate_id,
                provider,
                identity["email"],
                encrypt_secret(refresh_token),
                scopes,
            )
            await db.mark_candidate_email_verified(candidate_id)
        else:
            await db.save_mail_sender_account(
                "google-primary",
                identity["email"],
                encrypt_secret(refresh_token),
                scopes,
            )
        await db.write_audit_log(
            state_record.get("user_id") or state_record.get("employee_id") or "system",
            "mailbox.connected" if purpose == "mailbox" else "mail_sender.connected",
            candidate_id=state_record.get("candidate_id"),
            details={"provider": provider, "email": identity["email"]},
        )
        return RedirectResponse(f"{frontend}/?{result_key}=connected", status_code=303)
    except (OAuthConfigurationError, RuntimeError, ValueError) as exception:
        logger.warning(
            "OAuth callback failed for provider=%s purpose=%s: %s",
            provider,
            purpose,
            exception,
        )
        return RedirectResponse(f"{frontend}/?{result_key}=failed", status_code=303)

@app.get('/api/session/invitation')
async def candidate_invitation(token: str):
    if not token or len(token) > 256:
        raise HTTPException(400, "Invitation is invalid or expired")
    invite = await db.get_candidate_invite(hash_session_token(token))
    if not invite:
        raise HTTPException(400, "Invitation is invalid or expired")
    structured_profile = invite.get("structured_profile") or {}
    return {
        "email": invite["normalized_email"],
        "name": structured_profile.get("full_name", ""),
    }

@app.post('/api/employee/candidates/{candidate_id}/invite')
async def employee_candidate_invite(
    candidate_id: str,
    authorization: str | None = Header(None),
):
    principal = await require_employee(authorization)
    await authorize_candidate_access(principal, candidate_id)
    candidate = await db.candidates.find_one({"candidate_id": candidate_id})
    if not candidate or candidate.get("account_status") != "pending":
        raise HTTPException(409, "Only pending candidates can be invited")
    sender = await db.get_mail_sender_account("google-primary")
    if not sender:
        raise HTTPException(503, "Connect the platform Gmail sender before sending invitations")
    email = (candidate.get("email") or "").strip().casefold()
    if not email:
        raise HTTPException(409, "Candidate email is missing")
    invite_token = secrets.token_urlsafe(32)
    invite_hash = hash_session_token(invite_token)
    await db.create_candidate_invite(
        invite_hash,
        candidate_id,
        email,
        datetime.now(timezone.utc) + timedelta(hours=24),
    )
    invitation_url = (
        f"{settings.frontend_base_url.rstrip('/')}/?invite={invite_token}"
    )
    try:
        await send_gmail_message(
            sender["normalized_email"],
            decrypt_secret(sender["refresh_token_encrypted"]),
            email,
            "Create your candidate account",
            (
                f"Hello {candidate.get('structured_profile', {}).get('full_name', 'Candidate')},\n\n"
                "Your employee invited you to the job application platform. "
                "Use this one-time link within 24 hours to create your candidate account:\n\n"
                f"{invitation_url}\n\n"
                "This link verifies access to this email address. If you did not expect this invitation, ignore it."
            ),
        )
    except RuntimeError as error:
        await db.revoke_candidate_invite(invite_hash)
        logger.warning("Candidate invitation email could not be sent: %s", error)
        raise HTTPException(502, "Could not deliver the invitation email") from error
    await db.write_audit_log(
        principal.get("user_id") or principal["employee_id"],
        "candidate.invited",
        candidate_id,
        details={"email": email},
    )
    return {"status": "sent", "candidate_id": candidate_id, "email": email}

@app.get('/api/employee/mail-sender')
async def employee_mail_sender_status(
    authorization: str | None = Header(None),
):
    await require_employee(authorization)
    sender = await db.get_mail_sender_account("google-primary")
    return {
        "connected": bool(sender),
        "email": sender.get("normalized_email") if sender else None,
    }

@app.post('/api/employee/mail-sender/google/authorize')
async def employee_mail_sender_authorize(
    authorization: str | None = Header(None),
):
    principal = await require_employee(authorization)
    await db.write_audit_log(
        principal.get("user_id") or principal["employee_id"],
        "mail_sender.authorization_started",
    )
    return await _begin_oauth("google", "sender", principal)

@app.post('/api/candidate/mailboxes/{provider}/authorize')
async def candidate_mailbox_authorize(
    provider: str,
    authorization: str | None = Header(None),
):
    principal = await current_principal(authorization)
    if principal.get("role") != "candidate":
        raise HTTPException(403, "Candidate account required")
    if provider not in {"google", "microsoft"}:
        raise HTTPException(422, "Provider must be google or microsoft")
    await db.write_audit_log(
        principal["user_id"],
        "mailbox.authorization_started",
        principal["candidate_id"],
        details={"provider": provider},
    )
    return await _begin_oauth(provider, "mailbox", principal)

@app.get('/api/candidate/mailboxes')
async def candidate_mailboxes(
    authorization: str | None = Header(None),
):
    principal = await current_principal(authorization)
    if principal.get("role") != "candidate":
        raise HTTPException(403, "Candidate account required")
    mailboxes = await db.list_candidate_mailboxes(principal["candidate_id"])
    connected = {
        mailbox["provider"]: mailbox
        for mailbox in mailboxes
        if mailbox["status"] == "connected"
    }
    return {
        "mailboxes": [
            {
                "provider": provider,
                "connected": provider in connected,
                "email": connected[provider]["normalized_email"]
                if provider in connected else None,
                "mailbox_id": connected[provider]["mailbox_id"]
                if provider in connected else None,
                "status": connected[provider]["status"]
                if provider in connected else "not_connected",
            }
            for provider in ("google", "microsoft")
        ]
    }

@app.delete('/api/candidate/mailboxes/{mailbox_id}')
async def candidate_mailbox_disconnect(
    mailbox_id: str,
    authorization: str | None = Header(None),
):
    principal = await current_principal(authorization)
    if principal.get("role") != "candidate":
        raise HTTPException(403, "Candidate account required")
    revoked = await db.disconnect_candidate_mailbox(
        principal["candidate_id"],
        mailbox_id,
    )
    if not revoked:
        raise HTTPException(404, "Mailbox connection not found")
    await db.write_audit_log(
        principal["user_id"],
        "mailbox.disconnected",
        principal["candidate_id"],
        details={"mailbox_id": mailbox_id},
    )
    return {"status": "disconnected"}

@app.get('/api/oauth/google/mailbox/callback')
async def google_mailbox_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    return await _oauth_callback("google", "mailbox", code, state, error)

@app.get('/api/oauth/microsoft/mailbox/callback')
async def microsoft_mailbox_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    return await _oauth_callback("microsoft", "mailbox", code, state, error)

@app.get('/api/oauth/google/sender/callback')
async def google_sender_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    return await _oauth_callback("google", "sender", code, state, error)

@app.post('/api/session/logout')
async def session_logout(request:Request,response:Response):
    token = request.cookies.get("api_token")
    if token and not (
        settings.api_token and secrets.compare_digest(token, settings.api_token)
    ):
        await db.revoke_auth_session(hash_session_token(token))
    response.delete_cookie(
        "api_token",
        httponly=True,
        secure=request.url.scheme=="https",
        samesite="strict",
        path="/api",
    )
    return {"status":"ok"}

@app.get('/api/employee/candidates')
async def employee_candidates(authorization: str | None = Header(None)):
    principal = await require_employee(authorization)
    if principal["employee_id"] == "demo-employee":
        await db.assign_all_active_candidates_to_demo_employee()
    candidates = await db.list_assigned_candidates(principal["employee_id"])
    candidates = [
        candidate
        for candidate in candidates
        if candidate.get("candidate_id") not in {"local-user", "candidate-demo-id"}
        and (candidate.get("email") or "").strip().casefold() != "candidate.demo@example.com"
    ]
    return {
        "candidates": [
            {
                **candidate,
                "name": (candidate.get("structured_profile") or {}).get("full_name")
                or "Unnamed candidate",
            }
            for candidate in candidates
        ],
    }

@app.post('/api/admin/users')
async def admin_create_user(
    body: StaffAccountIn,
    authorization: str | None = Header(None),
):
    principal = await current_principal(authorization)
    if principal.get("role") != "super_admin":
        raise HTTPException(403, "Super-admin access required")
    email = body.email.strip().casefold()
    name = body.name.strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 320:
        raise HTTPException(422, "Enter a valid email address")
    if not name or len(name) > 120:
        raise HTTPException(422, "Name must be between 1 and 120 characters")
    if len(body.password) < MIN_PASSWORD_LENGTH or len(body.password) > 1024:
        raise HTTPException(
            422,
            f"Password must be between {MIN_PASSWORD_LENGTH} and 1024 characters",
        )
    if body.role not in {"employee", "team_leader", "admin"}:
        raise HTTPException(422, "Role must be employee, team_leader, or admin")
    created = await db.create_staff_account(
        email,
        await asyncio.to_thread(hash_password, body.password),
        name,
        body.role,
    )
    if not created:
        raise HTTPException(409, "An account already exists for that email")
    await db.write_audit_log(
        principal["user_id"],
        "staff.created",
        details={"user_id": created["user_id"], "role": created["role"]},
    )
    return {"user_id": created["user_id"], "role": created["role"]}


@app.post('/api/admin/team-leaders/assign')
async def admin_assign_team_leader(
    body: TeamLeaderAssignmentIn,
    authorization: str | None = Header(None),
):
    principal = await current_principal(authorization)
    if principal.get("role") not in {"admin", "super_admin"}:
        raise HTTPException(403, "Admin access required")
    if not await db.assign_team_leader(body.employee_id, body.team_leader_id):
        raise HTTPException(404, "Employee or team leader was not found")
    await db.write_audit_log(
        principal["user_id"],
        "employee.team_leader_assigned",
        details={
            "employee_id": body.employee_id,
            "team_leader_id": body.team_leader_id,
        },
    )
    return {"status": "assigned"}


@app.get('/api/team-leader/dashboard')
async def team_leader_dashboard(authorization: str | None = Header(None)):
    principal = await current_principal(authorization)
    if principal.get("role") != "team_leader":
        raise HTTPException(403, "Team leader access required")
    candidates = await db.list_team_leader_candidates(principal["user_id"])
    applications = await db.list_team_leader_applications(principal["user_id"])
    statuses = {}
    for application in applications:
        status = application.get("application_status") or "Unknown"
        statuses[status] = statuses.get(status, 0) + 1
    return {
        "team_leader": {
            "user_id": principal["user_id"],
            "name": principal.get("name"),
            "email": principal.get("email"),
        },
        "candidates": candidates,
        "applications": applications,
        "status_counts": statuses,
    }

@app.get('/api/admin/users')
async def admin_list_users(authorization: str | None = Header(None)):
    principal = await current_principal(authorization)
    if principal.get("role") not in {"admin", "super_admin"}:
        raise HTTPException(403, "Admin access required")
    return {"users": await db.list_staff_accounts()}

@app.get('/api/admin/candidates')
async def admin_list_candidates(authorization: str | None = Header(None)):
    principal = await current_principal(authorization)
    if principal.get("role") not in {"admin", "super_admin"}:
        raise HTTPException(403, "Admin access required")
    return {"candidates": await db.list_all_candidates()}


@app.get('/api/admin/applications')
async def admin_list_applications(authorization: str | None = Header(None)):
    principal = await current_principal(authorization)
    if principal.get("role") not in {"admin", "super_admin"}:
        raise HTTPException(403, "Admin access required")
    applications = [
        application
        async for application in db.applications.find({}, {
            "application_id": 1,
            "candidate_id": 1,
            "batch_id": 1,
            "job_url": 1,
            "application_status": 1,
            "approval_status": 1,
            "created_at": 1,
            "updated_at": 1,
            "submission_confirmation": 1,
            "data": 1,
        })
    ]
    return {"applications": applications}

@app.post('/api/admin/assignments')
async def admin_assign_candidate(
    body: CandidateAssignmentIn,
    authorization: str | None = Header(None),
):
    principal = await current_principal(authorization)
    if principal.get("role") not in {"admin", "super_admin"}:
        raise HTTPException(403, "Admin access required")
    if not await db.assign_candidate(
        body.employee_id,
        body.candidate_id,
        principal["user_id"],
    ):
        if await db.is_candidate_assigned(body.employee_id, body.candidate_id):
            return {"status": "already_assigned"}
        raise HTTPException(404, "Employee or candidate was not found")
    await db.write_audit_log(
        principal["user_id"],
        "candidate.assigned",
        body.candidate_id,
        details={"employee_id": body.employee_id},
    )
    return {"status": "assigned"}

@app.delete('/api/admin/assignments')
async def admin_unassign_candidate(
    body: CandidateAssignmentIn,
    authorization: str | None = Header(None),
):
    principal = await current_principal(authorization)
    if principal.get("role") not in {"admin", "super_admin"}:
        raise HTTPException(403, "Admin access required")
    if not await db.remove_candidate_assignment(body.employee_id, body.candidate_id):
        raise HTTPException(404, "Candidate assignment not found")
    await db.write_audit_log(
        principal["user_id"],
        "candidate.unassigned",
        body.candidate_id,
        details={"employee_id": body.employee_id},
    )
    return {"status": "unassigned"}

@app.get('/api/admin/audit')
async def admin_audit_logs(
    limit: int = 100,
    authorization: str | None = Header(None),
):
    principal = await current_principal(authorization)
    if principal.get("role") not in {"admin", "super_admin"}:
        raise HTTPException(403, "Admin access required")
    if not 1 <= limit <= 500:
        raise HTTPException(422, "Limit must be between 1 and 500")
    return {"events": await db.list_audit_logs(limit)}

@app.get('/api/employee/candidates/{candidate_id}')
async def employee_candidate_get(
    candidate_id: str,
    authorization: str | None = Header(None),
):
    principal = await require_employee(authorization)
    await authorize_candidate_access(principal, candidate_id)
    candidate = await db.candidates.find_one(
        {"candidate_id": candidate_id},
        {"_id": 0},
    )
    resumes = [
        resume
        async for resume in db.resumes.find({"candidate_id": candidate_id})
    ]
    supporting_documents = [
        document
        async for document in db.supporting_documents.find({"candidate_id": candidate_id})
    ]
    resumes.sort(key=lambda item: str(item.get("upload_timestamp") or ""), reverse=True)
    supporting_documents.sort(
        key=lambda item: str(item.get("upload_timestamp") or ""),
        reverse=True,
    )
    return {
        "candidate": candidate,
        "resume": {
            key: value
            for key, value in resumes[0].items()
            if key not in {"file_data", "file_path", "extracted_text"}
        } if resumes else None,
        "supporting_document": {
            key: value
            for key, value in supporting_documents[0].items()
            if key not in {"file_data", "file_path", "extracted_text"}
        } if supporting_documents else None,
    }

@app.post('/api/resume/upload')
async def upload(
    file: UploadFile = File(...),
    candidate_id: str | None = Form(None),
    authorization: str | None = Header(None),
):
    principal = await current_principal(authorization)
    owner = candidate_id or principal.get("candidate_id") or "local-user"
    await authorize_candidate_access(principal, owner)
    name=Path(file.filename or "resume").name
    if Path(name).suffix.lower() not in {'.pdf','.docx'}: raise HTTPException(415,"PDF or DOCX required")
    data=await file.read(settings.max_upload_mb*1024*1024+1)
    if len(data)>settings.max_upload_mb*1024*1024: raise HTTPException(413,"Resume exceeds size limit")
    rid=str(uuid4()); path=Path(settings.upload_dir)/f"{rid}{Path(name).suffix.lower()}"; path.write_bytes(data)
    try: text=extract(path)
    except Exception as e: path.unlink(missing_ok=True); raise HTTPException(422,f"Could not parse resume: {e}")
    doc={"resume_id":rid,"candidate_id":owner,"original_filename":name,"file_path":str(path),"mime_type":file.content_type,"file_data":data,"extracted_text":text,"parsed_profile":profile(text),"upload_timestamp":datetime.now(timezone.utc)}
    await db.resumes.insert_one(doc)
    await db.write_audit_log(
        principal.get("user_id") or principal.get("employee_id") or "system",
        "resume.uploaded",
        owner,
        details={"resume_id": rid},
    )
    await cache_document("resume", rid, owner, {
        "resume_id": rid,
        "original_filename": name,
        "extracted_text": text,
        "parsed_profile": doc["parsed_profile"],
    })
    return {
        k: v
        for k, v in doc.items()
        if k not in ('_id', 'file_path', 'extracted_text', 'file_data')
    }

@app.post('/api/supporting-document/upload')
async def upload_supporting_document(
    file: UploadFile = File(...),
    candidate_id: str | None = Form(None),
    authorization: str | None = Header(None),
):
    principal = await current_principal(authorization)
    owner = candidate_id or principal.get("candidate_id") or "local-user"
    await authorize_candidate_access(principal, owner)
    name = Path(file.filename or "candidate-information.pdf").name
    if Path(name).suffix.lower() not in {".pdf", ".docx"}:
        raise HTTPException(415, "Supporting candidate information must be PDF or DOCX")
    data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, "Supporting document exceeds size limit")
    document_id = str(uuid4())
    path = Path(settings.upload_dir) / f"{document_id}{Path(name).suffix.lower()}"
    path.write_bytes(data)
    try:
        text = extract(path)
    except Exception as error:
        path.unlink(missing_ok=True)
        raise HTTPException(422, f"Could not parse supporting PDF or DOCX: {error}")
    document = {
        "document_id": document_id,
        "candidate_id": owner,
        "document_type": "supporting_candidate_information",
        "original_filename": name,
        "file_path": str(path),
        "file_data": data,
        "extracted_text": text,
        "upload_timestamp": datetime.now(timezone.utc),
    }
    parsed_supporting_profile = {
        key: value
        for key, value in profile(text).items()
        if value not in (None, "", [])
    }
    parsed_supporting_profile.update(supporting_profile_from_text(text))
    parsed_supporting_profile["supporting_document_text"] = text
    document["parsed_profile"] = parsed_supporting_profile
    await db.supporting_documents.insert_one(document)
    await db.write_audit_log(
        principal.get("user_id") or principal.get("employee_id") or "system",
        "supporting_document.uploaded",
        owner,
        details={"document_id": document_id},
    )
    await db.candidates.update_one(
        {"candidate_id": owner},
        {
            "$set": {
                "candidate_id": owner,
                "structured_profile.supporting_document": parsed_supporting_profile,
                "structured_profile.supporting_document_text": text,
                "updated_at": datetime.now(timezone.utc),
            },
            "$setOnInsert": {"created_at": datetime.now(timezone.utc)},
        },
        upsert=True,
    )
    await cache_document("supporting", document_id, owner, {
        "document_id": document_id,
        "original_filename": name,
        "extracted_text": text,
        "parsed_profile": parsed_supporting_profile,
    })
    return {
        **{k: v for k, v in document.items() if k not in ("_id", "file_path", "extracted_text", "file_data")},
        "extracted_text": text,
        "parsed_profile": parsed_supporting_profile,
    }
@app.get('/api/resume/{resume_id}')
async def get_resume(resume_id:str,authorization:str|None=Header(None)):
    principal = await current_principal(authorization)
    d = await db.resumes.find_one({"resume_id": resume_id}, {"_id": 0, "file_path": 0, "extracted_text": 0})
    if not d: raise HTTPException(404,"Resume not found")
    await authorize_candidate_access(principal, d["candidate_id"])
    return d

def _inline_document_response(document: dict) -> Response:
    filename = Path(document.get("original_filename") or "document").name
    content = document.get("file_data")
    file_path = Path(document.get("file_path") or "")
    if file_path.is_file():
        try:
            content = file_path.read_bytes()
        except OSError:
            if content is None:
                raise HTTPException(404, "Uploaded document file is unavailable")
    if content is None:
        raise HTTPException(404, "Uploaded document file is unavailable")
    media_type = (
        mimetypes.guess_type(filename)[0]
        or document.get("mime_type")
        or "application/octet-stream"
    )
    return Response(
        content=bytes(content),
        media_type=media_type,
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename, safe='')}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )

@app.get('/api/resume/{resume_id}/file')
async def get_resume_file(resume_id: str, authorization: str | None = Header(None)):
    principal = await current_principal(authorization)
    resume = await db.resumes.find_one(
        {"resume_id": resume_id},
        {"candidate_id": 1},
    )
    if not resume:
        raise HTTPException(404, "Resume not found")
    await authorize_candidate_access(principal, resume["candidate_id"])
    document = await db.get_document_file("resume", resume_id)
    if not document:
        raise HTTPException(404, "Resume file not found")
    return _inline_document_response(document)

@app.get('/api/supporting-document/{document_id}/file')
async def get_supporting_document_file(
    document_id: str,
    authorization: str | None = Header(None),
):
    principal = await current_principal(authorization)
    supporting_document = await db.supporting_documents.find_one(
        {"document_id": document_id},
        {"candidate_id": 1},
    )
    if not supporting_document:
        raise HTTPException(404, "Supporting document not found")
    await authorize_candidate_access(principal, supporting_document["candidate_id"])
    document = await db.get_document_file("supporting", document_id)
    if not document:
        raise HTTPException(404, "Supporting document file not found")
    return _inline_document_response(document)

@app.delete('/api/resume/{resume_id}')
async def delete_resume(resume_id: str, authorization: str | None = Header(None)):
    principal = await current_principal(authorization)
    resume = await db.resumes.find_one({"resume_id": resume_id}, {"candidate_id": 1})
    if not resume:
        raise HTTPException(404, "Resume not found")
    await authorize_candidate_access(principal, resume["candidate_id"])
    # Grab file path before deleting the record
    full_record = await db.resumes.find_one({"resume_id": resume_id})
    file_path = (full_record or {}).get("file_path")
    deleted = await db.delete_resume(resume_id, resume["candidate_id"])
    if not deleted:
        raise HTTPException(404, "Resume not found")
    # Remove the physical file from disk
    if file_path:
        Path(file_path).unlink(missing_ok=True)
    await db.write_audit_log(
        principal.get("user_id") or principal.get("employee_id") or "system",
        "resume.deleted",
        resume["candidate_id"],
        details={"resume_id": resume_id},
    )
    return {"status": "deleted"}

@app.delete('/api/supporting-document/{document_id}')
async def delete_supporting_document(document_id: str, authorization: str | None = Header(None)):
    principal = await current_principal(authorization)
    doc = await db.supporting_documents.find_one({"document_id": document_id}, {"candidate_id": 1})
    if not doc:
        raise HTTPException(404, "Supporting document not found")
    await authorize_candidate_access(principal, doc["candidate_id"])
    # Grab file path before deleting the record
    full_record = await db.supporting_documents.find_one({"document_id": document_id})
    file_path = (full_record or {}).get("file_path")
    deleted = await db.delete_supporting_document(document_id, doc["candidate_id"])
    if not deleted:
        raise HTTPException(404, "Supporting document not found")
    # Remove the physical file from disk
    if file_path:
        Path(file_path).unlink(missing_ok=True)
    await db.write_audit_log(
        principal.get("user_id") or principal.get("employee_id") or "system",
        "supporting_document.deleted",
        doc["candidate_id"],
        details={"document_id": document_id},
    )
    return {"status": "deleted"}

@app.put('/api/resume/{resume_id}/profile')
async def edit_resume(resume_id:str,body:ProfileIn,authorization:str|None=Header(None)):
    principal = await current_principal(authorization)
    resume = await db.resumes.find_one({"resume_id": resume_id})
    if not resume:
        raise HTTPException(404, "Resume not found")
    await authorize_candidate_access(principal, resume["candidate_id"])
    r=await db.resumes.update_one({"resume_id":resume_id,"candidate_id":resume["candidate_id"]},{"$set":{"parsed_profile":body.profile}})
    if not r.matched_count: raise HTTPException(404,"Resume not found")
    return {"resume_id":resume_id,"profile":body.profile}
@app.post('/api/candidate/profile')
async def candidate(body:ProfileIn,authorization:str|None=Header(None)):
    owner=await auth(authorization); await db.candidates.update_one({"candidate_id":owner},{"$set":{"candidate_id":owner,"structured_profile":body.profile,"updated_at":datetime.now(timezone.utc)},"$setOnInsert":{"created_at":datetime.now(timezone.utc)}},upsert=True); return {"candidate_id":owner,"profile":body.profile}
@app.get('/api/candidate/profile/{candidate_id}')
async def candidate_get(candidate_id:str,authorization:str|None=Header(None)):
    principal = await current_principal(authorization)
    await authorize_candidate_access(principal, candidate_id)
    d=await db.candidates.find_one({"candidate_id":candidate_id},{"_id":0}); return d or {"candidate_id":candidate_id,"structured_profile":{}}
@app.put('/api/candidate/profile/{candidate_id}')
async def candidate_put(candidate_id:str,body:ProfileIn,authorization:str|None=Header(None)):
    principal = await current_principal(authorization)
    await authorize_candidate_access(principal, candidate_id)
    await db.candidates.update_one(
        {"candidate_id": candidate_id},
        {"$set": {
            "candidate_id": candidate_id,
            "structured_profile": body.profile,
            "updated_at": datetime.now(timezone.utc),
        }},
        upsert=True,
    )
    return {"candidate_id": candidate_id, "profile": body.profile}

@app.get('/api/candidate/dashboard')
async def candidate_dashboard(authorization: str | None = Header(None)):
    principal = await current_principal(authorization)
    if principal.get("role") != "candidate":
        raise HTTPException(403, "Candidate account required")
    candidate_id = principal["candidate_id"]
    candidate = await db.candidates.find_one(
        {"candidate_id": candidate_id},
        {"candidate_id": 1, "email": 1, "account_status": 1, "structured_profile": 1},
    )
    resumes = [
        resume async for resume in db.resumes.find(
            {"candidate_id": candidate_id},
            {"resume_id": 1, "original_filename": 1, "upload_timestamp": 1, "parsed_profile": 1},
        )
    ]
    documents = [
        document async for document in db.supporting_documents.find(
            {"candidate_id": candidate_id},
            {"document_id": 1, "original_filename": 1, "document_type": 1, "upload_timestamp": 1},
        )
    ]
    applications = [
        {
            "application_id": application["application_id"],
            "job_url": application.get("job_url"),
            "application_status": application.get("application_status"),
            "created_at": application.get("created_at"),
            "updated_at": application.get("updated_at"),
        }
        async for application in db.applications.find(
            {"candidate_id": candidate_id},
            {
                "application_id": 1,
                "job_url": 1,
                "application_status": 1,
                "created_at": 1,
                "updated_at": 1,
            },
        )
    ]
    resumes.sort(key=lambda item: str(item.get("upload_timestamp") or ""), reverse=True)
    documents.sort(key=lambda item: str(item.get("upload_timestamp") or ""), reverse=True)
    applications.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return {
        "email_verified": bool(principal.get("email_verified")),
        "candidate": candidate,
        "resumes": resumes,
        "supporting_documents": documents,
        "applications": applications,
    }

@app.get('/api/candidates/summary')
async def candidate_summaries(authorization:str|None=Header(None)):
    await require_employee(authorization)
    owner=await auth(authorization)
    application_counts={}
    async for application in db.applications.find(
        {"candidate_id":owner},
        {"resume_id":1,"application_status":1,"submission_confirmation":1},
    ):
        counts=application_counts.setdefault(
            application["resume_id"],
            {"applications_sent":0,"pending_count":0,"successful_count":0},
        )
        status=application.get("application_status")
        if status in {"Submitting","Submitted"}:
            counts["applications_sent"]+=1
        if status=="Submitted" and application.get("submission_confirmation"):
            counts["successful_count"]+=1
        elif status in {
            "Pending",
            "Opening application page",
            "Waiting for manual consent",
            "Waiting for manual login",
            "Matching application fields with AI",
            "Ready for review",
            "Opened for manual entry",
            "Awaiting final approval",
            "Requires manual intervention",
        }:
            counts["pending_count"]+=1

    summaries={}
    async for resume in db.resumes.find(
        {"candidate_id":owner},
        {"resume_id":1,"parsed_profile.full_name":1},
    ):
        profile=resume.get("parsed_profile") or {}
        name=str(profile.get("full_name") or "Unnamed candidate").strip() or "Unnamed candidate"
        key=name.casefold()
        summary=summaries.setdefault(key,{
            "name":name,
            "applications_sent":0,
            "pending_count":0,
            "successful_count":0,
        })
        for field,count in application_counts.get(resume["resume_id"],{}).items():
            summary[field]+=count

    candidates=sorted(summaries.values(),key=lambda item:item["name"].casefold())
    return {"candidates":candidates}

def queue_application_batch(
    application_ids: list[str],
    batch_id: str,
    background: BackgroundTasks,
) -> bool:
    for aid in application_ids:
        if aid in queued_application_ids or aid in running_application_ids:
            return False
    queued_application_ids.update(application_ids)
    background.add_task(process_application_batch, application_ids, batch_id)
    return True


async def process_application_batch(
    application_ids: list[str],
    batch_id: str,
) -> None:
    manual_statuses = {
        "Waiting for manual consent",
        "Waiting for manual login",
        "Opened for manual entry",
        "Requires manual intervention",
    }
    batch = await db.batches.find_one({"batch_id": batch_id})
    completed = int((batch or {}).get("completed_applications") or 0)
    failed = int((batch or {}).get("failed_applications") or 0)
    waiting_for_candidate = False
    for aid in application_ids:
        if aid not in queued_application_ids:
            continue
        await run_application(aid)
        application = await db.applications.find_one(
            {"application_id": aid},
            {"application_status": 1},
        )
        status = (application or {}).get("application_status") or "Failed"
        if status in manual_statuses or status == "Pending":
            waiting_for_candidate = True
        if status == "Failed":
            failed += 1
            continue
        if status == "Pending":
            continue
        completed += 1
    await db.batches.update_one(
        {"batch_id": batch_id},
        {"$set": {
            "overall_status": (
                "Waiting for candidate" if waiting_for_candidate else "Completed"
            ),
            "completed_applications": completed,
            "failed_applications": failed,
            "updated_at": datetime.now(timezone.utc),
        }},
    )
    for application_id in (batch or {}).get("application_ids", []):
        application = await db.applications.find_one(
            {"application_id": application_id},
            {"application_status": 1},
        )
        status = (application or {}).get("application_status")
        if status in manual_statuses or status == "Pending":
            await db.batches.update_one(
                {"batch_id": batch_id},
                {"$set": {"overall_status": "Waiting for candidate"}},
            )
            break


async def resume_pending_batch(batch_id: str | None, background: BackgroundTasks) -> bool:
    if not batch_id:
        return False
    batch = await db.batches.find_one({"batch_id": batch_id})
    if not batch:
        return False

    application_ids = batch.get("application_ids") or []
    applications = [
        await db.applications.find_one({"application_id": application_id})
        for application_id in application_ids
    ]
    pending_ids = [
        application_id
        for application_id, application in zip(application_ids, applications)
        if application and application.get("application_status") == "Pending"
    ]
    if not pending_ids or not queue_application_batch(pending_ids, batch_id, background):
        return False

    await db.batches.update_one(
        {"batch_id": batch_id},
        {"$set": {
            "overall_status": "Processing",
            "updated_at": datetime.now(timezone.utc),
        }},
    )
    return True


async def resume_waiting_application_batches() -> None:
    async for batch in db.batches.find({"overall_status": "Waiting for candidate"}):
        batch_id = batch.get("batch_id")
        if not batch_id:
            continue
        pending_ids = []
        for application_id in batch.get("application_ids") or []:
            application = await db.applications.find_one(
                {"application_id": application_id},
                {"application_status": 1},
            )
            if (
                application
                and application.get("application_status") == "Pending"
                and application_id not in queued_application_ids
                and application_id not in running_application_ids
            ):
                pending_ids.append(application_id)
        if not pending_ids:
            continue
        queued_application_ids.update(pending_ids)
        task = asyncio.create_task(process_application_batch(pending_ids, batch_id))
        batch_tasks.add(task)
        task.add_done_callback(batch_tasks.discard)


async def run_application(aid:str):
    queued_application_ids.discard(aid)
    if aid in running_application_ids:
        return
    running_application_ids.add(aid)
    try:
        await _run_application(aid)
    finally:
        running_application_ids.discard(aid)


async def _run_application(aid:str):
    a=await db.applications.find_one({"application_id":aid})
    if not a: return

    async def set_application_status(status: str, **updates):
        values = {
            "application_status": status,
            "updated_at": datetime.now(timezone.utc),
            **updates,
        }
        await db.applications.update_one(
            {
                "application_id": aid,
                "application_status": {"$nin": ["Submitted", "Cancelled"]},
            },
            {"$set": values},
        )

    await set_application_status("Navigating")
    playwright = None
    browser = None
    keep_browser_open = False
    try:
        resume = await db.resumes.find_one(
            {"resume_id": a["resume_id"], "candidate_id": a["candidate_id"]},
            {"parsed_profile": 1, "extracted_text": 1, "file_path": 1},
        )
        if not resume:
            raise RuntimeError("The reviewed resume profile could not be found.")
        resume_path = Path(resume.get("file_path") or "")
        if not resume_path.is_file():
            stored_resume = await db.get_document_file("resume", resume["resume_id"])
            if stored_resume and stored_resume.get("file_data"):
                suffix = Path(stored_resume.get("original_filename") or "").suffix.lower() or ".pdf"
                resume_path = Path(settings.upload_dir) / f"{resume['resume_id']}{suffix}"
                resume_path.parent.mkdir(parents=True, exist_ok=True)
                resume_path.write_bytes(bytes(stored_resume["file_data"]))
        resume_text = resume.get("extracted_text") or ""
        resume_profile = merge_profile(
            resume_text,
            resume.get("parsed_profile") or {},
        )
        cached_resume = await get_cached_document("resume", a["resume_id"], a["candidate_id"])
        if cached_resume:
            resume_text = cached_resume.get("extracted_text") or resume_text
            resume_profile = merge_profile(
                resume_text,
                cached_resume.get("parsed_profile") or resume.get("parsed_profile") or {},
            )
        supporting_text = ""
        supporting_profile_data = {}
        if a.get("supporting_document_id"):
            cached_supporting = await get_cached_document(
                "supporting",
                a["supporting_document_id"],
                a["candidate_id"],
            )
            supporting_document = await db.supporting_documents.find_one({
                "document_id": a.get("supporting_document_id"),
                "candidate_id": a["candidate_id"],
            })
            if not supporting_document and not cached_supporting:
                raise RuntimeError("The supporting candidate DOCX could not be found.")
            if cached_supporting:
                supporting_text = cached_supporting.get("extracted_text") or ""
                supporting_profile_data = supporting_profile_from_text(supporting_text)
                supporting_profile_data.update(cached_supporting.get("parsed_profile") or {})
            elif supporting_document:
                supporting_text = supporting_document.get("extracted_text") or ""
                supporting_profile_data = supporting_profile_from_text(supporting_text)
                supporting_profile_data.update(
                    supporting_document.get("parsed_profile") or {}
                )
            if supporting_text:
                parsed_from_text = supporting_profile_from_text(supporting_text)
                if parsed_from_text:
                    for key, value in parsed_from_text.items():
                        if value not in (None, ""):
                            supporting_profile_data[key] = value
        candidate_source_text = "RESUME:\n" + resume_text
        if supporting_text:
            candidate_source_text += "\n\nSUPPORTING CANDIDATE DOCX:\n" + supporting_text
        resume_profile.update({
            key: value
            for key, value in supporting_profile_data.items()
            if value not in (None, "")
        })
        candidate = await db.candidates.find_one({
            "candidate_id": a["candidate_id"],
        })
        if candidate:
            candidate_profile = candidate.get("structured_profile") or {}
            resume_profile.update({
                key: value
                for key, value in candidate_profile.items()
                if key != "supporting_document" and value not in (None, "")
            })
            supporting_email = str(
                supporting_profile_data.get("email")
                or ""
            ).strip()
            supporting_password = extract_portal_password(
                supporting_profile_data,
                supporting_text,
            )
            candidate_email = str(
                candidate.get("email")
                or candidate.get("normalized_email")
                or ""
            ).strip()
            if candidate_email and not resume_profile.get("email"):
                resume_profile["email"] = candidate_email
            if supporting_email:
                resume_profile["email"] = supporting_email
            if supporting_password:
                resume_profile["portal_password"] = supporting_password
        for key in ("phone", "phone_country_code"):
            supporting_value = str(supporting_profile_data.get(key) or "").strip()
            if supporting_value:
                resume_profile[key] = supporting_value

        authorized_password = extract_portal_password(
            resume_profile,
            candidate_source_text,
        )
        if not authorized_password:
            stored_password = extract_portal_password(
                supporting_profile_data,
                supporting_text,
            )
            if stored_password:
                authorized_password = stored_password
                resume_profile["portal_password"] = stored_password
        if not authorized_password:
            await set_application_status(
                "Opened for manual entry",
                error_details=(
                    "No authorized password was found in the supporting DOCX. "
                    "Add the explicitly labeled password and start a new attempt."
                ),
            )
            return

        model_safe_candidate_source_text = candidate_source_text
        if authorized_password:
            model_safe_candidate_source_text = model_safe_candidate_source_text.replace(
                authorized_password,
                "[REDACTED]",
            )

        logger.info(
            "Application %s supporting document source=%s cache=%s password_present=%s password_format=%s",
            aid,
            a.get("supporting_document_id") or "none",
            bool(cached_supporting),
            bool(
                supporting_profile_data.get("portal_password")
                or resume_profile.get("portal_password")
            ),
            "labeled_q56" if "q56" in supporting_text.casefold() else "none",
        )

        playwright = await async_playwright().start()
        browser = await playwright.chromium.launch(headless=settings.playwright_headless)
        context = await browser.new_context()

        async def guard_navigation(route, request):
            if request.is_navigation_request():
                try:
                    await asyncio.to_thread(validate_job_url, request.url)
                except HTTPException:
                    await route.abort()
                    return
            await route.continue_()

        await context.route("**/*", guard_navigation)
        await context.grant_permissions(["geolocation"])
        page = await context.new_page()
        try:
            await page.goto(a["job_url"], wait_until="domcontentloaded", timeout=15000)
        except PlaywrightError as error:
            if page.is_closed():
                raise
            logger.warning(
                "Initial job-page navigation did not reach DOMContentLoaded: %s",
                error,
            )
            await page.wait_for_timeout(500)
        if page.is_closed():
            raise RuntimeError("The Playwright page closed before the job page loaded.")
        await set_application_status(
            "Page loaded",
            final_url=page.url,
            page_title=await page.title(),
        )
        if await has_navigation_error(page):
            raise RuntimeError(
                "The job URL host could not be resolved. Check the URL and DNS."
            )
        if not (page.url or "").startswith("https://"):
            raise RuntimeError("The job page did not open.")
        await page.bring_to_front()
        await accept_location_permission_prompt(page)
        try:
            visible_text = await page.locator("body").inner_text(timeout=1500)
            if re.search(r"\b0\s+jobs?\b", visible_text, re.I):
                await set_application_status(
                    "Failed",
                    error_details="The job URL resolved to a search page with 0 jobs. The job may be closed or expired.",
                )
                return
        except PlaywrightError:
            pass

        async def mark_page_closed(stage: str):
            await set_application_status(
                "Opened for manual entry",
                error_details=(
                    f"The Playwright page was closed during {stage}. "
                    "Start a new attempt to continue; no credentials were stored."
                ),
            )

        async def wait_for_manual_cookie_consent(current_page: Page) -> bool:
            if current_page.is_closed():
                await mark_page_closed("cookie consent")
                return False
            if not await has_cookie_consent_banner(current_page):
                return not current_page.is_closed()

            if await accept_cookie_consent(current_page):
                deadline = asyncio.get_running_loop().time() + 10
                while (
                    not current_page.is_closed()
                    and await has_cookie_consent_banner(current_page)
                    and asyncio.get_running_loop().time() < deadline
                ):
                    await current_page.wait_for_timeout(250)
                if not await has_cookie_consent_banner(current_page):
                    return not current_page.is_closed()

            await set_application_status(
                "Waiting for manual consent",
                error_details=(
                    "Automatic cookie consent was unavailable or blocked. "
                    "Choose an option in the Playwright window. "
                    "Automation will continue when the cookie banner closes."
                ),
            )
            if not current_page.is_closed():
                await current_page.bring_to_front()
            if await wait_for_cookie_consent(current_page):
                return True
            await mark_page_closed("cookie consent")
            return False

        async def open_application_page(current_page: Page) -> Page | None:
            controller_profile = dict(resume_profile)
            controller_profile.pop("portal_password", None)
            controller_profile.pop("account_password", None)
            controller_profile.pop("login_password", None)
            controller_profile.pop("password", None)
            try:
                opened_page = await open_application_form(
                    current_page,
                    resume_path=str(resume_path),
                    profile=controller_profile,
                    resume_text=model_safe_candidate_source_text,
                )
            except PlaywrightError:
                if current_page.is_closed():
                    await mark_page_closed("application navigation")
                    return None
                raise
            if opened_page.is_closed():
                await mark_page_closed("application navigation")
                return None
            return opened_page

        async def wait_for_candidate_otp(current_page: Page) -> tuple[str | None, str | None, str]:
            mailbox = await db.get_candidate_mailbox_by_provider(
                a["candidate_id"],
                "google",
            )
            if not mailbox:
                return None, None, (
                    "No candidate Gmail mailbox is connected. Enter the verification code manually."
                )

            request_id = str(uuid4())
            requested_at = datetime.now(timezone.utc)
            portal_host = (urlparse(current_page.url).hostname or "").lower().rstrip(".")
            await db.create_otp_request(
                request_id,
                a["candidate_id"],
                aid,
                mailbox["mailbox_id"],
                portal_host or "unknown",
                requested_at,
            )

            async def finish_request(status: str) -> None:
                await db.update_otp_request_status(
                    request_id,
                    status,
                    datetime.now(timezone.utc),
                )

            try:
                access_token = await refresh_access_token(
                    "google",
                    decrypt_secret(mailbox["refresh_token_encrypted"]),
                    "mailbox",
                )
                deadline = (
                    asyncio.get_running_loop().time() + settings.otp_wait_seconds
                )
                seen_message_ids: set[str] = set()
                while not current_page.is_closed():
                    if not await has_one_time_code_input(current_page):
                        await finish_request("cancelled")
                        return None, request_id, (
                            "The verification prompt closed before Gmail returned a code."
                        )
                    result = await find_candidate_gmail_otp(
                        access_token,
                        mailbox["normalized_email"],
                        requested_at,
                        [current_page.url, a["job_url"]],
                        seen_message_ids,
                    )
                    seen_message_ids = result.seen_message_ids
                    if result.ambiguous:
                        await finish_request("ambiguous")
                        return None, request_id, (
                            "Multiple matching verification codes were found. "
                            "Enter the correct code manually."
                        )
                    if result.code:
                        return result.code, request_id, ""
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        await finish_request("timed_out")
                        return None, request_id, (
                            "No matching Gmail verification code arrived in time. "
                            "Enter the code manually."
                        )
                    await current_page.wait_for_timeout(
                        min(settings.otp_poll_interval_seconds * 1000, int(remaining * 1000))
                    )
                await finish_request("cancelled")
                return None, request_id, (
                    "The Playwright page closed before Gmail returned a verification code."
                )
            except RuntimeError as error:
                logger.warning(
                    "Candidate Gmail OTP lookup failed for application %s (%s)",
                    aid,
                    type(error).__name__,
                )
                await finish_request("unavailable")
                return None, request_id, (
                    "Gmail could not provide a matching code. Enter the code manually."
                )

        async def wait_for_login_with_otp(current_page: Page) -> bool:
            otp_attempted = False
            signup_stage_fingerprints: set[str] = set()
            try:
                await fill_generic_registration_fields(
                    current_page,
                    str(resume_profile.get("email") or "").strip(),
                    authorized_password,
                    str(resume_profile.get("full_name") or "").strip(),
                    str(resume_profile.get("date_of_birth") or "").strip(),
                )
            except PlaywrightError:
                if current_page.is_closed():
                    return False
                raise
            while not current_page.is_closed():
                try:
                    signup_step_visible = bool(
                        await current_page.locator(
                            '#sl-email-step:visible, #sl-signup-step:visible, '
                            '[data-auth-mode="signup"]:visible'
                        ).count()
                    )
                    if signup_step_visible:
                        stage_signature = await current_page.evaluate(
                            """() => {
                              const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
                              const fields = [...document.querySelectorAll(
                                'input, textarea, select'
                              )].filter(visible).map(el =>
                                (el.id || el.name || el.type || '') + ':' +
                                String(el.value || '').trim()
                              ).join('|');
                              const heading = document.querySelector('h1,h2')?.innerText || '';
                              return heading + ':' + fields;
                            }"""
                        )
                        if stage_signature not in signup_stage_fingerprints:
                            signup_stage_fingerprints.add(stage_signature)
                            await click_authentication_submit(
                                current_page,
                                registration=True,
                            )
                    signup_form = current_page.locator('#sl-signup-form:visible')
                    if await signup_form.count():
                        await fill_signup_profile_fields(
                            current_page,
                            str(resume_profile.get("full_name") or "").strip(),
                            str(resume_profile.get("date_of_birth") or "").strip(),
                        )
                        signup_signature = await current_page.evaluate(
                            """() => {
                              const fields = [...document.querySelectorAll(
                                '#sl-signup-form input, #sl-signup-form select'
                              )].filter(el =>
                                !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
                              ).map(el =>
                                (el.id || el.name || el.type || '') + ':' +
                                String(el.value || '').trim()
                              ).join('|');
                              return 'signup:' + fields;
                            }"""
                        )
                        if signup_signature not in signup_stage_fingerprints:
                            signup_stage_fingerprints.add(signup_signature)
                            await click_authentication_submit(
                                current_page,
                                registration=True,
                            )
                except PlaywrightError:
                    if current_page.is_closed():
                        return False
                    raise
                if not await has_authentication_gate(current_page):
                    return True
                if (
                    not otp_attempted
                    and await has_one_time_code_input(current_page)
                ):
                    otp_attempted = True
                    code, request_id, manual_message = await wait_for_candidate_otp(
                        current_page
                    )
                    if code:
                        try:
                            code_filled = await fill_one_time_code(current_page, code)
                        except PlaywrightError as error:
                            logger.warning(
                                "Could not fill OTP for application %s (%s)",
                                aid,
                                type(error).__name__,
                            )
                            code_filled = False
                        if code_filled:
                            if request_id:
                                await db.update_otp_request_status(
                                    request_id,
                                    "code_filled",
                                    datetime.now(timezone.utc),
                                )
                            try:
                                code_submitted = await submit_one_time_code(current_page)
                            except PlaywrightError as error:
                                logger.warning(
                                    "Could not submit OTP for application %s (%s)",
                                    aid,
                                    type(error).__name__,
                                )
                                code_submitted = False
                            if code_submitted:
                                await current_page.wait_for_timeout(1500)
                                if not await has_authentication_gate(current_page):
                                    return True
                                manual_message = (
                                    "The Gmail code was entered, but the portal still requires "
                                    "manual verification."
                                )
                            else:
                                manual_message = (
                                    "The Gmail code was entered, but no safe verification button "
                                    "was identified. Complete sign-in manually."
                                )
                        else:
                            manual_message = (
                                "The portal's verification field did not match the retrieved code. "
                                "Complete sign-in manually."
                            )
                            if request_id:
                                await db.update_otp_request_status(
                                    request_id,
                                    "field_mismatch",
                                    datetime.now(timezone.utc),
                                )
                    await set_application_status(
                        "Completing login automatically",
                        error_details=manual_message,
                    )
                    await current_page.bring_to_front()
                try:
                    await current_page.wait_for_timeout(500)
                except PlaywrightError:
                    if current_page.is_closed():
                        return False
                    raise
            return False

        if not await wait_for_manual_cookie_consent(page):
            return
        opened_page = await open_application_page(page)
        if opened_page is None:
            return
        page = opened_page
        await set_application_status(
            "Application started",
            final_url=page.url,
            page_title=await page.title(),
        )
        captcha_present = await has_captcha_challenge(page)
        if await has_automation_challenge(page):
            await set_application_status(
                "Opened for manual entry",
                error_details=(
                    "The portal displayed a Cloudflare or automated-browser security "
                    "challenge. Complete the verification manually; no credentials "
                    "were submitted."
                ),
            )
            browser_sessions[aid] = (playwright, browser, page)
            keep_browser_open = True
            def release_challenge_session():
                session = browser_sessions.pop(aid, None)
                if session:
                    asyncio.create_task(session[0].stop())
            page.on("close", release_challenge_session)
            browser.on("disconnected", release_challenge_session)
            await page.bring_to_front()
            return
        if await has_unavailable_job_message(page):
            await db.applications.update_one(
                {"application_id": aid},
                {"$set": {
                    "application_status": "Failed",
                    "error_details": (
                        "The job requisition is filled, closed, unavailable, or no longer "
                        "open. No application fields were submitted."
                    ),
                    "updated_at": datetime.now(timezone.utc),
                }},
            )
            return
        await dismiss_optional_save_progress_modal(page)

        async def continue_after_login_check(current_page: Page) -> tuple[bool, list[dict]]:
            if not await wait_for_manual_cookie_consent(current_page):
                return False, []
            manual_login_required, current_fields = (
                await wait_for_authentication_or_application_fields(current_page)
            )
            if current_page.is_closed():
                await mark_page_closed("application preparation")
                return False, []
            if not manual_login_required:
                return True, current_fields

            login_error_seen = await has_login_failure(current_page)
            if login_error_seen:
                await set_application_status(
                    "Waiting for manual login",
                    error_details=(
                        "The portal reported invalid email/password. "
                        "Review the credentials in the open Playwright window and "
                        "complete the login manually."
                    ),
                )

            user_had_manual_auth_control = False
            try:
                user_had_manual_auth_control = await current_page.evaluate(
                    """() => {
                      const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
                      return [...document.querySelectorAll(
                        'input, textarea, select, button, [role="button"]'
                      )].filter(visible).some(el =>
                        /sign in|log in|register|sign up|create account|start application|forgot password/i.test(
                          (el.innerText || el.value || el.getAttribute('aria-label') || el.name || el.id || '').replace(/\\s+/g, ' ').trim()
                        )
                      );
                    }"""
                )
            except PlaywrightError:
                user_had_manual_auth_control = False

            portal_host = (urlparse(current_page.url).hostname or "").lower().rstrip(".")
            email = str(resume_profile.get("email") or "").strip()
            password = authorized_password
            password_source = "supporting_document"
            logger.info(
                "Portal credential prepared for application=%s host=%s source=%s",
                aid,
                portal_host,
                password_source,
            )

            try:
                auth_fields = await inspect(current_page)
                if has_application_fields(auth_fields):
                    await fill_safe(
                        current_page,
                        auth_fields,
                        model_safe_candidate_source_text,
                        resume_profile,
                        resume_path=str(resume_path),
                    )
            except PlaywrightError as error:
                logger.warning(
                    "Could not prefill the authentication/profile form for application %s (%s)",
                    aid,
                    type(error).__name__,
                )

            email_filled, password_filled = await fill_portal_credentials(
                current_page,
                email,
                password,
            )
            await fill_signup_profile_fields(
                current_page,
                str(resume_profile.get("full_name") or "").strip(),
                str(resume_profile.get("date_of_birth") or "").strip(),
            )
            credentials_filled = email_filled or password_filled
            signup_attempted = False
            if current_page.is_closed():
                await mark_page_closed("sign-in")
                return False, []
            if credentials_filled:
                await click_authentication_submit(current_page, registration=False)
                await current_page.wait_for_timeout(750)

                if await has_authentication_gate(current_page):
                    await set_application_status(
                        "Waiting for manual login",
                        error_details=(
                            "Credentials were submitted, but the portal remained on an "
                            "authentication page. Complete the login/signup step manually "
                            "and automation will resume."
                        ),
                    )

                if (
                    not current_page.is_closed()
                    and await has_authentication_gate(current_page)
                    and await has_login_failure(current_page)
                ):
                    recovery_started = False
                    if await click_forgot_password_action(current_page):
                        recovery_started = await fill_password_recovery_email(
                            current_page,
                            email,
                        )
                        if recovery_started:
                            recovery_started = await submit_password_recovery(
                                current_page,
                            )
                        if recovery_started:
                            await set_application_status(
                                "Waiting for password recovery",
                                error_details=(
                                    "Password recovery was submitted. Complete the "
                                    "verification/reset step in the open Playwright window."
                                ),
                            )
                            await current_page.wait_for_timeout(1500)
                    if recovery_started:
                        signup_attempted = False
                    else:
                        signup_attempted = True
                    if not recovery_started and await click_account_creation_action(current_page):
                        await set_application_status(
                            "Trying account registration",
                            error_details=(
                                "The login failed. The portal signup flow is being tried "
                                "automatically with the saved password."
                            ),
                        )
                        await fill_portal_credentials(
                            current_page,
                            email,
                            password,
                        )
                        try:
                            registration_fields = await inspect(current_page)
                            if has_application_fields(registration_fields):
                                await fill_safe(
                                    current_page,
                                    registration_fields,
                                    model_safe_candidate_source_text,
                                    resume_profile,
                                    resume_path=str(resume_path),
                                )
                        except PlaywrightError as error:
                            logger.warning(
                                "Could not prefill the registration form for application %s (%s)",
                                aid,
                                type(error).__name__,
                            )
                        await click_authentication_submit(
                            current_page,
                            registration=True,
                        )
                        await current_page.wait_for_timeout(1500)
                    if await has_account_exists_message(current_page):
                        await set_application_status(
                            "Recovering password",
                            error_details=(
                                "The account already exists. Starting password recovery "
                                "instead of creating another account."
                            ),
                        )
                        if await click_forgot_password_action(current_page):
                            await fill_portal_credentials(
                                current_page,
                                email,
                                password,
                            )

                    if await has_account_exists_message(current_page):
                        await set_application_status(
                            "Recovering password",
                            error_details=(
                                "The account already exists. Returning to login and "
                                "starting password recovery."
                            ),
                        )
                        recovered = await click_forgot_password_action(current_page)
                        if recovered:
                            await fill_portal_credentials(
                                current_page,
                                email,
                                password,
                            )

                if not current_page.is_closed() and await has_authentication_gate(current_page):
                    if not signup_attempted and await click_account_creation_action(current_page):
                        await fill_generic_registration_fields(
                            current_page,
                            email,
                            password,
                            str(resume_profile.get("full_name") or "").strip(),
                            str(resume_profile.get("date_of_birth") or "").strip(),
                        )
                        try:
                            registration_fields = await inspect(current_page)
                            if has_application_fields(registration_fields):
                                await fill_safe(
                                    current_page,
                                    registration_fields,
                                    model_safe_candidate_source_text,
                                    resume_profile,
                                    resume_path=str(resume_path),
                                )
                        except PlaywrightError as error:
                            logger.warning(
                                "Could not fill the registration form for application %s (%s)",
                                aid,
                                type(error).__name__,
                            )
                        await click_authentication_submit(
                            current_page,
                            registration=True,
                        )
                        await current_page.wait_for_timeout(1500)

                if password_filled:
                    await db.save_portal_credential(
                        a["candidate_id"],
                        portal_host,
                        email,
                        encrypt_password(password),
                        signup_attempted
                        and not await has_authentication_gate(current_page),
                    )
            if await has_authentication_gate(current_page):
                await set_application_status(
                    "Completing login automatically",
                    error_details=(
                        "Credentials were submitted automatically. "
                        "The portal login and optional Gmail OTP is being checked."
                    ),
                )
            await current_page.bring_to_front()
            manual_login_state = await has_authentication_gate(current_page)
            if manual_login_state:
                await set_application_status(
                    "Waiting for manual login",
                    error_details=(
                        "The portal still requires manual login/signup or verification. "
                        "Complete it in the Playwright window; automation will continue "
                        "after authentication."
                    ),
                )
                browser_sessions[aid] = (playwright, browser, current_page)
                keep_browser_open = True
                manual_auth_completed = False
                while (
                    not current_page.is_closed()
                    and await has_authentication_gate(current_page)
                ):
                    try:
                        user_had_manual_auth_control = await current_page.evaluate(
                            """() => {
                              const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
                              return [...document.querySelectorAll(
                                'input, textarea, select, button, [role="button"]'
                              )].filter(visible).some(el =>
                                /sign in|log in|register|sign up|create account|start application|forgot password/i.test(
                                  (el.innerText || el.value || el.getAttribute('aria-label') || el.name || el.id || '').replace(/\\s+/g, ' ').trim()
                                )
                              );
                            }"""
                        ) or user_had_manual_auth_control
                    except PlaywrightError:
                        pass
                    await current_page.wait_for_timeout(1000)
                manual_auth_completed = (
                    not current_page.is_closed()
                    and not await has_authentication_gate(current_page)
                )
                if not manual_auth_completed:
                    await set_application_status(
                        "Waiting for manual login",
                        error_details=(
                            "Manual authentication is still open. The Playwright page "
                            "has not closed and can accept user input; complete the "
                            "visible login/signup step in that browser window."
                        ),
                    )
                    keep_browser_open = True
                    return False, []
                if await has_login_failure(current_page):
                    await set_application_status(
                        "Waiting for manual login",
                        error_details=(
                            "The portal still reports invalid email/password. "
                            "Authentication was not completed."
                        ),
                    )
                    browser_sessions[aid] = (playwright, browser, current_page)
                    keep_browser_open = True
                    return False, []
                browser_sessions.pop(aid, None)
                await set_application_status(
                    "Authentication completed",
                    error_details=(
                        "Manual login/signup was completed. Continuing application "
                        "processing from the authenticated page."
                    ),
                )
                keep_browser_open = False
            else:
                if await has_login_failure(current_page):
                    await set_application_status(
                        "Waiting for manual login",
                        error_details=(
                            "The portal reports invalid email/password. "
                            "Authentication was not completed."
                        ),
                    )
                    browser_sessions[aid] = (playwright, browser, current_page)
                    keep_browser_open = True
                    return False, []
            await set_application_status(
                "Matching application fields with AI",
                error_details="Authentication completed; resuming application-field automation.",
            )
            if not await wait_for_login_with_otp(current_page):
                await set_application_status(
                    "Opened for manual entry",
                    error_details=(
                        "The Playwright page was closed before sign-in completed. "
                        "Start a new attempt to continue; no credentials were stored."
                    ),
                )
                return False, []
            if await has_login_failure(current_page):
                await set_application_status(
                    "Waiting for manual login",
                    error_details="Authentication failed. Correct the login and retry manually.",
                )
                browser_sessions[aid] = (playwright, browser, current_page)
                keep_browser_open = True
                return False, []
            if not await has_authentication_gate(current_page):
                await set_application_status(
                    "Authentication completed",
                    error_details="Authenticated page detected; continuing application processing.",
                )
            if current_page.url.rstrip("/") != a["job_url"].rstrip("/"):
                try:
                    await current_page.goto(
                        a["job_url"],
                        wait_until="domcontentloaded",
                        timeout=15000,
                    )
                except PlaywrightError as error:
                    logger.warning(
                        "Could not return to the original Wavelyt job URL after login: %s",
                        error,
                    )
            if not await wait_for_manual_cookie_consent(current_page):
                return False, []
            await dismiss_optional_save_progress_modal(current_page)
            current_fields = await wait_for_application_fields(
                current_page,
                timeout_ms=15000,
            )
            if current_page.is_closed():
                await mark_page_closed("application preparation")
                return False, []
            return True, current_fields

        authentication_complete, fields = await continue_after_login_check(page)
        if not authentication_complete:
            return
        if not has_application_fields(fields):
            opened_page = await open_application_page(page)
            if opened_page is None:
                return
            page = opened_page
            authentication_complete, fields = await continue_after_login_check(page)
            if not authentication_complete:
                return
            if not has_application_fields(fields):
                fields =                 await wait_for_application_fields(page, timeout_ms=6000)
        await set_application_status(
            "Form analysis",
            field_count=len(fields),
        )
        await set_application_status("Filling form")
        advanced_pages = 0
        try:
            filled = []
            llm_message = ""
            for _ in range(3):
                if not has_application_fields(fields):
                    break
                page_filled = await fill_safe(
                    page,
                    fields,
                    model_safe_candidate_source_text,
                    resume_profile,
                    resume_path=str(resume_path),
                )
                filled.extend(page_filled)
                await dismiss_optional_save_progress_modal(page)
                await accept_data_privacy_agreement(page)
                advanced = await advance_if_page_valid(page)
                if not advanced:
                    break
                advanced_pages += 1
                try:
                    fields = await inspect(page)
                except PlaywrightError:
                    break
                if not has_application_fields(fields):
                    break
        except OpenAIError as error:
            filled = []
            llm_message = f" OpenAI unavailable: {error}"
        await page.bring_to_front()
        await set_application_status(
            "Verifying",
            filled_field_count=len(filled),
            field_count=len(fields),
        )
        status = "Opened for manual entry" if captcha_present else (
            "Ready for review" if filled else "Opened for manual entry"
        )
        if not has_application_fields(fields):
            details = (
                "The job page opened, but no application fields appeared after checking "
                "for an Apply link. Open the application form manually. Nothing was submitted."
            )
        elif filled:
            details = (
                f"Found {len(fields)} fields and filled {len(filled)} with matching resume "
                f"facts. Page validation completed"
                + (f" and {advanced_pages} validated Next/Continue step(s) were opened." if advanced_pages else "; Next/Continue was not activated.")
                + (
                    " CAPTCHA verification is required; complete it manually in the "
                    "Playwright window, then review the form."
                    if captcha_present
                    else " Review the form; nothing was submitted."
                )
                + llm_message
            )
        else:
            details = (
                f"Found {len(fields)} fields, but none had a verified resume match. "
                f"Complete the remaining fields manually; nothing was submitted.{llm_message}"
            )
        await set_application_status(
            status,
            portal_type=detect(page.url),
            filled_field_count=len(filled),
            field_count=len(fields),
            filled_field_labels=[item["label"] for item in filled],
            error_details=details,
        )
        browser_sessions[aid] = (playwright, browser, page)

        def release_browser_session():
            session = browser_sessions.pop(aid, None)
            if session:
                asyncio.create_task(session[0].stop())

        page.on("close", release_browser_session)
        browser.on("disconnected", release_browser_session)
        keep_browser_open = True
    except Exception as e:
        logger.exception("Could not open or fill application %s", aid)
        await set_application_status("Failed", error_details=str(e))
    finally:
        if not keep_browser_open:
            if browser and browser.is_connected():
                await browser.close()
            if playwright:
                await playwright.stop()

@app.post('/api/applications/start')
async def start(body:BatchIn,background:BackgroundTasks,authorization:str|None=Header(None)):
    principal = await require_employee(authorization)
    owner = body.candidate_id
    if not owner or owner in {"local-user", "candidate-demo-id"}:
        raise HTTPException(422, "Select a real candidate before starting applications")
    await authorize_candidate_access(principal, owner)
    if not body.urls or len(body.urls)>20: raise HTTPException(422,"Provide 1–20 job URLs")
    resume=await db.resumes.find_one({"resume_id":body.resume_id,"candidate_id":owner})
    if not resume: raise HTTPException(404,"Resume not found")
    if body.supporting_document_id:
        supporting_document = await db.supporting_documents.find_one({
            "document_id": body.supporting_document_id,
            "candidate_id": owner,
        })
        if not supporting_document:
            raise HTTPException(404, "Supporting candidate DOCX not found")
    validated_urls = [validate_job_url(url) for url in body.urls]
    urls=list(dict.fromkeys(validated_urls))
    duplicate_url_count = len(validated_urls) - len(urls)
    bid=str(uuid4()); now=datetime.now(timezone.utc); ids=[]
    for url in urls:
        aid=str(uuid4())
        ids.append(aid)
        await db.applications.insert_one({
            "application_id":aid,
            "batch_id":bid,
            "candidate_id":owner,
            "resume_id":body.resume_id,
            "supporting_document_id":body.supporting_document_id,
            "job_url":url,
            "company_name":None,
            "job_title":None,
            "portal_type":None,
            "application_status":"Pending",
            "extracted_questions":[],
            "mapped_answers":[],
            "missing_information":[],
            "approval_status":"Not requested",
            "submission_confirmation":None,
            "created_at":now,
            "updated_at":now,
        })
        await db.write_audit_log(
            principal.get("user_id") or principal.get("employee_id") or "system",
            "application.preparation_started",
            owner,
            aid,
        )
    await db.batches.insert_one({
        "batch_id":bid,
        "candidate_id":owner,
        "application_ids":ids,
        "total_applications":len(ids),
        "requested_url_count":len(body.urls),
        "duplicate_url_count":duplicate_url_count,
        "completed_applications":0,
        "failed_applications":0,
        "overall_status":"Processing",
        "created_at":now,
    })
    queue_application_batch(ids, bid, background)
    return {
        "batch_id":bid,
        "application_ids":ids,
        "status":"Processing",
        "total_applications":len(ids),
        "requested_url_count":len(body.urls),
        "duplicate_url_count":duplicate_url_count,
    }
@app.get('/api/applications/batch/{batch_id}')
async def batch_get(batch_id:str,authorization:str|None=Header(None)):
    principal = await require_employee(authorization)
    b=await db.batches.find_one({"batch_id":batch_id},{"_id":0})
    if not b: raise HTTPException(404,"Batch not found")
    owner = b["candidate_id"]
    await authorize_candidate_access(principal, owner)
    application_ids=b.get("application_ids",[])
    b['applications']=[{k:v for k,v in x.items() if k!='_id'} async for x in db.applications.find({"candidate_id":owner,"application_id":{"$in":application_ids}})]; return b
@app.get('/api/applications/{application_id}')
async def application_get(application_id:str,authorization:str|None=Header(None)):
    principal = await require_employee(authorization)
    d=await db.applications.find_one({"application_id":application_id},{"_id":0})
    if not d: raise HTTPException(404,"Application not found")
    await authorize_candidate_access(principal, d["candidate_id"])
    return d
@app.post('/api/applications/{application_id}/cancel')
async def cancel(application_id:str,background:BackgroundTasks,authorization:str|None=Header(None)):
    principal = await require_employee(authorization)
    application = await db.applications.find_one({"application_id": application_id})
    if not application:
        raise HTTPException(404, "Application not found")
    await authorize_candidate_access(principal, application["candidate_id"])
    owner = application["candidate_id"]
    r=await db.applications.update_one({"application_id":application_id,"candidate_id":owner,"application_status":{"$nin":["Submitted","Submitting"]}},{"$set":{"application_status":"Cancelled","updated_at":datetime.now(timezone.utc)}})
    if not r.matched_count: raise HTTPException(409,"Cannot cancel; application missing or already submitting")
    await resume_pending_batch(application.get("batch_id"), background)
    return {"status":"Cancelled"}
@app.post('/api/applications/{application_id}/confirm-submission')
async def confirm_submission(application_id:str,background:BackgroundTasks,authorization:str|None=Header(None)):
    principal = await require_employee(authorization)
    application=await db.applications.find_one({"application_id":application_id})
    if not application: raise HTTPException(404,"Application not found")
    await authorize_candidate_access(principal, application["candidate_id"])
    owner = application["candidate_id"]
    if application.get("application_status")=="Submitted" and application.get("submission_confirmation"):
        return {"status":"Submitted","already_confirmed":True}
    if application.get("application_status") not in MANUAL_SUBMISSION_STATUSES:
        raise HTTPException(409,"Only an opened application can be marked as manually submitted")
    confirmed_at=datetime.now(timezone.utc)
    result=await db.applications.update_one(
        {
            "application_id":application_id,
            "candidate_id":owner,
            "application_status":{"$in":list(MANUAL_SUBMISSION_STATUSES)},
        },
        {"$set":{
            "application_status":"Submitted",
            "submission_confirmation":confirmed_at,
            "approval_status":"Manually confirmed",
            "updated_at":confirmed_at,
        }},
    )
    if not result.matched_count:
        raise HTTPException(409,"Application status changed; refresh and try again")
    await resume_pending_batch(application.get("batch_id"), background)
    return {"status":"Submitted","already_confirmed":False}
@app.get('/api/applications/{application_id}/questions')
async def questions(application_id:str,authorization:str|None=Header(None)):
    a=await application_get(application_id,authorization); return {"questions":a.get("missing_information",[])}
@app.post('/api/applications/{application_id}/answers')
async def answers(application_id:str,body:AnswersIn,authorization:str|None=Header(None)):
    principal = await require_employee(authorization)
    a=await db.applications.find_one({"application_id":application_id})
    if not a: raise HTTPException(404,"Application not found")
    await authorize_candidate_access(principal, a["candidate_id"])
    await db.applications.update_one({"application_id":application_id,"candidate_id":a["candidate_id"]},{"$set":{"user_answers":body.answers,"application_status":"Awaiting final approval","updated_at":datetime.now(timezone.utc)}})
    return {"status":"Awaiting final approval"}
@app.get('/api/applications/{application_id}/review')
async def review(application_id:str,authorization:str|None=Header(None)):
    a=await application_get(application_id,authorization)
    return {"company_name":a.get("company_name"),"job_title":a.get("job_title"),"job_url":a["job_url"],"resume_id":a["resume_id"],"answers":a.get("mapped_answers",[]),"user_answers":a.get("user_answers",{}),"missing_fields":a.get("missing_information",[]),"warnings":a.get("warnings",[]),"status":a["application_status"]}
@app.post('/api/applications/{application_id}/approve')
async def approve(application_id:str,authorization:str|None=Header(None)):
    principal = await require_employee(authorization)
    a=await db.applications.find_one({"application_id":application_id})
    if not a: raise HTTPException(404,"Application not found")
    await authorize_candidate_access(principal, a["candidate_id"])
    if a["application_status"]!="Awaiting final approval": raise HTTPException(409,"Application is not ready for approval")
    # Approval is recorded, but the submitter remains disabled until a portal-specific verified submit flow exists.
    await db.applications.update_one({"application_id":application_id,"candidate_id":a["candidate_id"]},{"$set":{"approval_status":"Approved","application_status":"Requires manual intervention","error_details":"Submission adapter is not configured; no submission was attempted.","updated_at":datetime.now(timezone.utc)}})
    return {"status":"Requires manual intervention","submitted":False}
@app.post('/api/applications/{application_id}/reject')
async def reject(application_id:str,background:BackgroundTasks,authorization:str|None=Header(None)):
    principal = await require_employee(authorization)
    application = await db.applications.find_one({"application_id": application_id})
    if not application:
        raise HTTPException(404, "Application not found")
    await authorize_candidate_access(principal, application["candidate_id"])
    owner = application["candidate_id"]
    r=await db.applications.update_one({"application_id":application_id,"candidate_id":owner,"application_status":"Awaiting final approval"},{"$set":{"approval_status":"Rejected","application_status":"Cancelled","updated_at":datetime.now(timezone.utc)}})
    if not r.matched_count: raise HTTPException(409,"Application is not awaiting approval")
    await resume_pending_batch(application.get("batch_id"), background)
    return {"status":"Cancelled"}
@app.get('/api/applications/{application_id}/status')
async def status(application_id:str,authorization:str|None=Header(None)):
    a=await application_get(application_id,authorization); return {"application_id":application_id,"status":a["application_status"],"error_details":a.get("error_details")}
@app.get('/api/applications/batch/{batch_id}/status')
async def batch_status(batch_id:str,authorization:str|None=Header(None)):
    b=await batch_get(batch_id,authorization); return {"batch_id":batch_id,"applications":[{"application_id":a["application_id"],"status":a["application_status"]} for a in b["applications"]]}
