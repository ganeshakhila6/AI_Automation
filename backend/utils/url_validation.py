import ipaddress, socket
from urllib.parse import urlparse
from fastapi import HTTPException
from backend.config import settings

def validate_job_url(url: str) -> str:
    p=urlparse(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password: raise HTTPException(422,"Use a public HTTPS job URL")
    host=p.hostname.lower().rstrip(".")
    if host in {"localhost","metadata.google.internal"} or host.endswith((".local",".internal")): raise HTTPException(422,"Internal host rejected")
    try:
        for result in socket.getaddrinfo(host,None):
            ip=ipaddress.ip_address(result[4][0])
            if not ip.is_global: raise HTTPException(422,"Non-public network address rejected")
    except socket.gaierror: raise HTTPException(422,"Job URL host cannot be resolved")
    if settings.domain_allowlist and not any(host==d or host.endswith("."+d) for d in settings.domain_allowlist): raise HTTPException(422,"Domain is not enabled")
    return url
