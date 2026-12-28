import base64
import binascii
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses
from html import unescape
import re
from urllib.parse import urlparse
from html.parser import HTMLParser

import httpx

GMAIL_MESSAGES_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
OTP_CONTEXT_PATTERNS = (
    re.compile(
        r"\b(?:verification|security|one[- ]time|authentication|login|sign[- ]in)"
        r"(?:\s+verification)?\s+(?:code|passcode)\b.{0,40}?\b([0-9]{4,8})\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\b(?:code|passcode|OTP)\s*(?:is|:|#)\s*([A-Z0-9]{4,10})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b([0-9]{4,8})\b.{0,30}\b"
        r"(?:verification|security|one[- ]time|authentication)\s+code\b",
        re.IGNORECASE | re.DOTALL,
    ),
)


@dataclass
class OtpSearchResult:
    code: str | None = None
    ambiguous: bool = False
    seen_message_ids: set[str] = field(default_factory=set)


@dataclass
class VerificationLinkResult:
    url: str | None = None
    ambiguous: bool = False
    seen_message_ids: set[str] = field(default_factory=set)


def _decode_body(data: str) -> str:
    padded_data = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded_data).decode("utf-8", errors="replace")


def _payload_text(payload: dict) -> str:
    text = []
    body = payload.get("body") or {}
    data = body.get("data")
    if data:
        decoded = _decode_body(data)
        mime_type = str(payload.get("mimeType") or "").lower()
        if mime_type == "text/plain":
            text.append(decoded)
        elif mime_type == "text/html":
            text.append(unescape(re.sub(r"<[^>]+>", " ", decoded)))
    for part in payload.get("parts") or []:
        text.append(_payload_text(part))
    return "\n".join(text)


def _payload_html(payload: dict) -> str:
    parts = []
    body = payload.get("body") or {}
    data = body.get("data")
    if data:
        mime_type = str(payload.get("mimeType") or "").lower()
        if mime_type == "text/html":
            parts.append(_decode_body(data))
    for part in payload.get("parts") or []:
        parts.append(_payload_html(part))
    return "\n".join(parts)


def _header_values(headers: list[dict], name: str) -> list[str]:
    return [
        str(header.get("value") or "")
        for header in headers
        if str(header.get("name") or "").casefold() == name.casefold()
    ]


def _message_recipient_matches(headers: list[dict], recipient: str) -> bool:
    addresses = getaddresses(
        _header_values(headers, "To") + _header_values(headers, "Cc")
    )
    return any(address.strip().casefold() == recipient.casefold() for _, address in addresses)


def _domain_from_url_or_host(value: str) -> str:
    value = value.strip().lower().rstrip(".")
    if not value:
        return ""
    parsed = urlparse(value if "://" in value else f"https://{value}")
    return (parsed.hostname or "").removeprefix("www.").rstrip(".")


def _related_domains(first: str, second: str) -> bool:
    if not first or not second:
        return False
    if first == second or first.endswith(f".{second}") or second.endswith(f".{first}"):
        return True
    def base_domain(domain: str) -> str:
        labels = domain.split(".")
        return ".".join(labels[-2:])
    return base_domain(first) == base_domain(second)


def _message_matches_application(
    headers: list[dict],
    message_text: str,
    context_domains: set[str],
) -> bool:
    sender_addresses = getaddresses(_header_values(headers, "From"))
    sender_domains = {
        address.rsplit("@", 1)[1].strip().lower().rstrip(".")
        for _, address in sender_addresses
        if "@" in address
    }
    text = message_text.casefold()
    for context_domain in context_domains:
        domain_mentioned = re.search(
            rf"(?<![a-z0-9.-]){re.escape(context_domain)}(?![a-z0-9.-])",
            text,
        )
        if domain_mentioned or any(
            _related_domains(sender_domain, context_domain)
            for sender_domain in sender_domains
        ):
            return True
    return False


def _extract_codes(text: str) -> set[str]:
    codes = set()
    for pattern in OTP_CONTEXT_PATTERNS:
        codes.update(match.group(1).upper() for match in pattern.finditer(text))
    return codes


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() != "a":
            return
        for name, value in attrs:
            if name.casefold() == "href" and value:
                self.links.append(value)


def _extract_verification_links(text: str) -> set[str]:
    links = set()
    parser = _LinkParser()
    parser.feed(text)
    links.update(parser.links)
    links.update(re.findall(r"https?://[^\s<>\"]+", text))

    filtered = set()
    rejected = (
        "unsubscribe",
        "privacy",
        "preferences",
        "manage",
        "support.",
        "help.",
    )
    for link in links:
        normalized = unescape(link).rstrip(".,);")
        parsed = urlparse(normalized)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue
        lower = normalized.casefold()
        if any(fragment in lower for fragment in rejected):
            continue
        filtered.add(normalized)
    return filtered


async def find_candidate_gmail_verification_link(
    access_token: str,
    recipient_email: str,
    requested_at: datetime,
    context_urls: list[str],
    seen_message_ids: set[str] | None = None,
) -> VerificationLinkResult:
    seen = seen_message_ids if seen_message_ids is not None else set()
    cutoff = requested_at - timedelta(seconds=60)
    query = f"after:{max(0, int(cutoff.timestamp()))} to:{recipient_email} (verify OR verification OR confirm OR activate)"
    headers = {"Authorization": f"Bearer {access_token}"}
    links: set[str] = set()
    context_domains = {
        domain
        for domain in (_domain_from_url_or_host(url) for url in context_urls)
        if domain
    }
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            listing = await client.get(
                GMAIL_MESSAGES_URL,
                headers=headers,
                params={"q": query, "maxResults": 20},
            )
            if listing.is_error:
                raise RuntimeError("Gmail could not list verification emails")
            message_ids = [
                str(item["id"])
                for item in (listing.json().get("messages") or [])
                if item.get("id") and str(item["id"]) not in seen
            ]
            for message_id in message_ids:
                seen.add(message_id)
                response = await client.get(
                    f"{GMAIL_MESSAGES_URL}/{message_id}",
                    headers=headers,
                    params={"format": "full"},
                )
                if response.is_error:
                    continue
                message = response.json()
                payload = message.get("payload") or {}
                message_headers = payload.get("headers") or []
                if not _message_recipient_matches(message_headers, recipient_email):
                    continue
                try:
                    received_at = datetime.fromtimestamp(
                        int(message.get("internalDate", "0")) / 1000,
                        tz=timezone.utc,
                    )
                except (TypeError, ValueError, OverflowError):
                    continue
                if received_at < cutoff:
                    continue
                subject = " ".join(_header_values(message_headers, "Subject"))
                text = "\n".join([subject, _payload_text(payload)])
                html = _payload_html(payload)
                verification_links = _extract_verification_links(html or text)
                if not re.search(
                    r"\b(?:verify|verification|confirm|activate|activate account)\b",
                    text,
                    re.I,
                ):
                    continue
                links.update(verification_links)
    except httpx.HTTPError as error:
        raise RuntimeError("Gmail could not be reached while checking verification email") from error

    if len(links) == 1:
        return VerificationLinkResult(url=next(iter(links)), seen_message_ids=seen)
    return VerificationLinkResult(
        ambiguous=len(links) > 1,
        seen_message_ids=seen,
    )


async def find_candidate_gmail_otp(
    access_token: str,
    recipient_email: str,
    requested_at: datetime,
    context_urls: list[str],
    seen_message_ids: set[str] | None = None,
) -> OtpSearchResult:
    seen = seen_message_ids if seen_message_ids is not None else set()
    cutoff = requested_at - timedelta(seconds=60)
    query = f"after:{max(0, int(cutoff.timestamp()))} to:{recipient_email}"
    headers = {"Authorization": f"Bearer {access_token}"}
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            listing = await client.get(
                GMAIL_MESSAGES_URL,
                headers=headers,
                params={"q": query, "maxResults": 20},
            )
            if listing.is_error:
                raise RuntimeError("Gmail could not list recent candidate messages")
            message_ids = [
                str(item["id"])
                for item in (listing.json().get("messages") or [])
                if item.get("id") and str(item["id"]) not in seen
            ]
            codes = set()
            context_domains = {
                domain
                for domain in (_domain_from_url_or_host(url) for url in context_urls)
                if domain
            }
            for message_id in message_ids:
                seen.add(message_id)
                message_response = await client.get(
                    f"{GMAIL_MESSAGES_URL}/{message_id}",
                    headers=headers,
                    params={"format": "full"},
                )
                if message_response.is_error:
                    raise RuntimeError("Gmail could not read a candidate message")
                message = message_response.json()
                payload = message.get("payload") or {}
                message_headers = payload.get("headers") or []
                if not _message_recipient_matches(message_headers, recipient_email):
                    continue
                try:
                    received_at = datetime.fromtimestamp(
                        int(message.get("internalDate", "0")) / 1000,
                        tz=timezone.utc,
                    )
                except (TypeError, ValueError, OverflowError):
                    continue
                if received_at < cutoff:
                    continue
                try:
                    text = "\n".join(
                        [
                            *_header_values(message_headers, "Subject"),
                            _payload_text(payload),
                        ]
                    )
                except (binascii.Error, ValueError):
                    continue
                if not _message_matches_application(
                    message_headers,
                    text,
                    context_domains,
                ):
                    continue
                codes.update(_extract_codes(text))
    except httpx.HTTPError as error:
        raise RuntimeError("Gmail could not be reached while checking for a code") from error

    if len(codes) == 1:
        return OtpSearchResult(code=next(iter(codes)), seen_message_ids=seen)
    return OtpSearchResult(
        ambiguous=len(codes) > 1,
        seen_message_ids=seen,
    )
