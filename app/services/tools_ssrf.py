"""IP-pinned SSRF guard for domain verification and tool HTTP execution."""
import ipaddress
import socket
from urllib.parse import urljoin, urlparse
import httpx
from fastapi import HTTPException

MAX_BODY_BYTES = 1024 * 1024  # 1 MB
MAX_REDIRECTS = 3

SHARED_HOST_SUFFIXES = (
    "github.io",
    "vercel.app",
    "herokuapp.com",
    "netlify.app",
    "pages.dev",
    "fly.dev",
    "onrender.com",
    "ngrok.io",
    "ngrok-free.app",
    "appspot.com",
    "cloudfront.net",
)

FORBIDDEN_HEADERS = {
    "host",
    "content-length",
    "connection",
    "transfer-encoding",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
}

BLOCKED_V4_NETS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
]

BLOCKED_V6_NETS = [
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
]


def is_blocked_ip(raw_ip: str) -> bool:
    cleaned = raw_ip.strip().strip("[]").split("%")[0]
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return True

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if isinstance(ip, ipaddress.IPv4Address):
        return any(ip in net for net in BLOCKED_V4_NETS)
    return any(ip in net for net in BLOCKED_V6_NETS)


def normalize_hostname(raw_host: str) -> str:
    cleaned = raw_host.strip().rstrip(".")
    if not cleaned or "/" in cleaned or "@" in cleaned or ":" in cleaned:
        raise HTTPException(status_code=400, detail="Invalid hostname")
    try:
        ascii_host = cleaned.encode("idna").decode("ascii").lower()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid IDN hostname")
    return ascii_host.rstrip(".")


def is_shared_hosting_domain(hostname: str) -> bool:
    host = normalize_hostname(hostname)
    return any(host == s or host.endswith(f".{s}") for s in SHARED_HOST_SUFFIXES)


def assert_safe_https_url(raw_url: str) -> urlparse.__class__:
    parsed = urlparse(raw_url)
    if parsed.scheme != "https":
        raise HTTPException(status_code=400, detail="Only HTTPS URLs are allowed")
    if parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="URLs must not contain embedded credentials")
    if parsed.port not in (None, 443):
        raise HTTPException(status_code=400, detail="Only port 443 is allowed")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or host == "localhost":
        raise HTTPException(status_code=400, detail="Localhost is not allowed")
    try:
        ipaddress.ip_address(host)
        raise HTTPException(status_code=400, detail="Direct IP hosts are not allowed")
    except ValueError:
        pass
    return parsed


def resolve_and_validate_host(hostname: str) -> str:
    host = normalize_hostname(hostname)
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise HTTPException(status_code=400, detail=f"DNS resolution failed for {host}") from exc
    if not infos:
        raise HTTPException(status_code=400, detail=f"No DNS records for {host}")
    for info in infos:
        ip_str = info[4][0]
        if is_blocked_ip(ip_str):
            raise HTTPException(status_code=403, detail=f"Blocked non-public IP resolved for {host}")
    return infos[0][4][0]


def sanitize_headers(headers: dict[str, str] | None) -> dict[str, str]:
    clean: dict[str, str] = {}
    for k, v in (headers or {}).items():
        if k.strip().lower() in FORBIDDEN_HEADERS:
            continue
        clean[k.strip()] = str(v)
    return clean


async def safe_https_request(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    allow_redirects: bool = False,
    expected_host: str | None = None,
) -> tuple[int, str]:
    current_url = url
    max_hops = MAX_REDIRECTS if allow_redirects else 0
    clean_headers = sanitize_headers(headers)

    async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
        for hop in range(max_hops + 1):
            parsed = assert_safe_https_url(current_url)
            host = normalize_hostname(parsed.hostname or "")
            if expected_host and host != expected_host:
                raise HTTPException(status_code=403, detail=f"Host mismatch: {host}")
            resolve_and_validate_host(host)

            resp = await client.request(method, current_url, headers=clean_headers)
            if 300 <= resp.status_code < 400 and "location" in resp.headers:
                if not allow_redirects or hop == max_hops:
                    raise HTTPException(status_code=403, detail="Redirects are not allowed")
                current_url = urljoin(current_url, resp.headers["location"])
                continue

            if len(resp.content) > MAX_BODY_BYTES:
                raise HTTPException(status_code=502, detail="Upstream response exceeded 1 MB limit")
            return resp.status_code, resp.text

    raise HTTPException(status_code=403, detail="Too many redirects")
