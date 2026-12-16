from urllib.parse import urlparse

def detect(url: str) -> str:
    host=urlparse(url).hostname or ""
    for domain,name in (("greenhouse.io","greenhouse"),("lever.co","lever"),("myworkdayjobs.com","workday"),("icims.com","icims"),("smartrecruiters.com","smartrecruiters")):
        if host==domain or host.endswith("."+domain): return name
    return "custom"
