import base64
from email.message import EmailMessage
from urllib.parse import urlencode

import httpx

from backend.config import settings

GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
MICROSOFT_GRAPH_ME_URL = "https://graph.microsoft.com/v1.0/me?$select=mail,userPrincipalName,displayName"
GOOGLE_GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


class OAuthConfigurationError(RuntimeError):
    pass


def _google_client() -> tuple[str, str]:
    if not settings.google_oauth_client_id or not settings.google_oauth_client_secret:
        raise OAuthConfigurationError(
            "Google OAuth client ID and secret must be configured in the backend environment"
        )
    return settings.google_oauth_client_id, settings.google_oauth_client_secret


def _microsoft_client() -> tuple[str, str]:
    if not settings.microsoft_oauth_client_id or not settings.microsoft_oauth_client_secret:
        raise OAuthConfigurationError(
            "Microsoft OAuth client ID and secret must be configured in the backend environment"
        )
    return settings.microsoft_oauth_client_id, settings.microsoft_oauth_client_secret


def _google_mailbox_scope() -> str:
    configured_scopes = {
        scope
        for scope in settings.google_gmail_scopes.replace(",", " ").split()
    }
    if configured_scopes and configured_scopes != {GOOGLE_GMAIL_READONLY_SCOPE}:
        raise OAuthConfigurationError(
            "Candidate Gmail access must use the Gmail read-only scope only"
        )
    return GOOGLE_GMAIL_READONLY_SCOPE


def authorization_url(
    provider: str,
    purpose: str,
    state: str,
    challenge: str,
) -> tuple[str, str]:
    if provider == "google":
        client_id, _ = _google_client()
        redirect_uri = (
            settings.google_sender_redirect_uri
            if purpose == "sender"
            else settings.google_mailbox_redirect_uri
        )
        scopes = (
            "openid email profile https://www.googleapis.com/auth/gmail.send"
            if purpose == "sender"
            else f"openid email profile {_google_mailbox_scope()}"
        )
        parameters = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": scopes,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
        return f"{GOOGLE_AUTHORIZE_URL}?{urlencode(parameters)}", redirect_uri

    if provider == "microsoft" and purpose == "mailbox":
        client_id, _ = _microsoft_client()
        redirect_uri = settings.microsoft_mailbox_redirect_uri
        tenant = settings.microsoft_oauth_tenant.strip() or "common"
        parameters = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "response_mode": "query",
            "scope": "openid profile email offline_access User.Read Mail.Read",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return (
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize?"
            f"{urlencode(parameters)}",
            redirect_uri,
        )

    raise ValueError("Unsupported OAuth provider or connection purpose")


async def exchange_authorization_code(
    provider: str,
    code: str,
    verifier: str,
    redirect_uri: str,
) -> dict:
    if provider == "google":
        client_id, client_secret = _google_client()
        endpoint = GOOGLE_TOKEN_URL
        form = {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }
    elif provider == "microsoft":
        client_id, client_secret = _microsoft_client()
        tenant = settings.microsoft_oauth_tenant.strip() or "common"
        endpoint = (
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
        )
        form = {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "scope": "openid profile email offline_access User.Read Mail.Read",
        }
    else:
        raise ValueError("Unsupported OAuth provider")

    try:
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            response = await client.post(endpoint, data=form)
    except httpx.HTTPError as error:
        raise RuntimeError(f"{provider.title()} OAuth code exchange could not reach the provider") from error
    if response.is_error:
        raise RuntimeError(f"{provider.title()} OAuth code exchange failed")
    token_data = response.json()
    if not token_data.get("access_token"):
        raise RuntimeError(f"{provider.title()} OAuth response contained no access token")
    return token_data


async def get_mailbox_identity(provider: str, access_token: str) -> dict:
    if provider == "google":
        endpoint = GOOGLE_USERINFO_URL
    elif provider == "microsoft":
        endpoint = MICROSOFT_GRAPH_ME_URL
    else:
        raise ValueError("Unsupported OAuth provider")

    try:
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            response = await client.get(
                endpoint,
                headers={"Authorization": f"Bearer {access_token}"},
            )
    except httpx.HTTPError as error:
        raise RuntimeError(f"{provider.title()} mailbox identity could not be verified") from error
    if response.is_error:
        raise RuntimeError(f"{provider.title()} could not verify the authorized mailbox")
    identity = response.json()
    if provider == "google":
        email = identity.get("email")
        email_verified = identity.get("email_verified") is True
    else:
        email = identity.get("mail") or identity.get("userPrincipalName")
        email_verified = bool(email)
    if not email or not email_verified:
        raise RuntimeError(f"{provider.title()} did not provide a verified mailbox address")
    return {
        "email": email.strip().casefold(),
        "name": identity.get("name") or identity.get("displayName") or "",
    }


async def refresh_access_token(provider: str, refresh_token: str, purpose: str) -> str:
    if provider == "google":
        client_id, client_secret = _google_client()
        endpoint = GOOGLE_TOKEN_URL
        form = {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    elif provider == "microsoft":
        client_id, client_secret = _microsoft_client()
        tenant = settings.microsoft_oauth_tenant.strip() or "common"
        endpoint = (
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
        )
        form = {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
            "scope": (
                "openid profile email offline_access User.Read Mail.Read"
                if purpose == "mailbox"
                else "openid email profile https://www.googleapis.com/auth/gmail.send"
            ),
        }
    else:
        raise ValueError("Unsupported OAuth provider")

    try:
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            response = await client.post(endpoint, data=form)
    except httpx.HTTPError as error:
        raise RuntimeError(f"{provider.title()} token refresh could not reach the provider") from error
    if response.is_error:
        raise RuntimeError(f"{provider.title()} access token refresh failed")
    token_data = response.json()
    access_token = token_data.get("access_token")
    if not access_token:
        raise RuntimeError(f"{provider.title()} token refresh returned no access token")
    return access_token


async def send_gmail_message(
    sender_email: str,
    refresh_token: str,
    recipient: str,
    subject: str,
    body: str,
) -> None:
    access_token = await refresh_access_token("google", refresh_token, "sender")
    message = EmailMessage()
    message["To"] = recipient
    message["From"] = sender_email
    message["Subject"] = subject
    message.set_content(body)
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
    try:
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            response = await client.post(
                "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                headers={"Authorization": f"Bearer {access_token}"},
                json={"raw": raw},
            )
    except httpx.HTTPError as error:
        raise RuntimeError("Google invitation email could not reach the Gmail API") from error
    if response.is_error:
        raise RuntimeError("Google rejected the invitation email send request")
