"""Network helpers for setup downloads and proxy settings."""

from __future__ import annotations

import re
import urllib.request
from typing import Any
from urllib.parse import quote, urlsplit

PROXY_SCHEMES = ("http",)
NO_PROXY_RE = re.compile(r"^[A-Za-z0-9_.*:\[\]-]+$")


def normalize_proxy_url(value: Any) -> str:
    """Validate a proxy URL and return a clean value. Empty means no proxy."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("Proxy URL must be text.")
    raw = value.strip()
    if not raw:
        return ""
    if len(raw) > 2048:
        raise ValueError("Proxy URL is too long (limit 2048 characters).")
    if any(ord(char) < 32 or char.isspace() for char in raw):
        raise ValueError("Proxy URL must not contain spaces or control characters.")
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise ValueError(f"Proxy URL is not valid: {exc}") from None
    scheme = parsed.scheme.lower()
    if scheme not in PROXY_SCHEMES:
        raise ValueError("Proxy URL must start with http://. MacRunner uses an HTTP proxy, including HTTPS downloads through CONNECT.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Do not put the proxy user name or password in the URL. Use the proxy user name and password fields.")
    if not parsed.hostname:
        raise ValueError("Proxy URL must include a host name.")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("Proxy URL must not include a path, query, or fragment.")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("Proxy URL has an invalid port.") from None
    host = parsed.hostname
    if ":" not in host:
        try:
            host.encode("idna")
        except UnicodeError:
            raise ValueError("Proxy URL has an invalid host name.") from None
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return f"http://{netloc}"


def normalize_no_proxy(value: Any) -> str:
    """Validate and normalize a proxy bypass list."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("Proxy bypass list must be text.")
    raw = value.strip()
    if not raw:
        return ""
    if len(raw) > 1024:
        raise ValueError("Proxy bypass list is too long (limit 1024 characters).")
    tokens: list[str] = []
    for token in re.split(r"[,\s]+", raw):
        token = token.strip()
        if not token:
            continue
        if not NO_PROXY_RE.fullmatch(token):
            raise ValueError("Proxy bypass entries must be host names, IP addresses, or suffixes separated by commas.")
        if token.startswith("["):
            end = token.find("]")
            rest = token[end + 1 :] if end != -1 else ""
            if end <= 1 or (rest and not (rest.startswith(":") and rest[1:].isdigit() and 0 < int(rest[1:]) <= 65535)):
                raise ValueError("Proxy bypass entries with a port must use a number from 1 to 65535.")
        elif token.count(":") == 1:
            host_part, port_part = token.split(":", 1)
            if not host_part or not port_part.isdigit() or not (0 < int(port_part) <= 65535):
                raise ValueError("Proxy bypass entries with a port must use a number from 1 to 65535.")
        if token.lower() not in tokens:
            tokens.append(token.lower())
    return ", ".join(tokens)


def build_proxy_url(network: dict[str, Any] | None) -> str:
    """Return the proxy URL with optional Basic credentials for urllib."""
    network = network if isinstance(network, dict) else {}
    try:
        proxy = normalize_proxy_url(network.get("proxy_url") or "")
    except ValueError:
        return ""
    if not proxy:
        return ""
    username = str(network.get("proxy_username") or "").strip()
    password = str(network.get("proxy_password") or "")
    if not username:
        return proxy
    parsed = urlsplit(proxy)
    hostpart = parsed.netloc
    userinfo = quote(username, safe="")
    if password:
        userinfo += ":" + quote(password, safe="")
    return f"{parsed.scheme}://{userinfo}@{hostpart}"


def url_bypasses_proxy(url: str, no_proxy: str) -> bool:
    """Return True when the URL host matches the configured bypass list."""
    if not no_proxy:
        return False
    try:
        parsed = urlsplit(str(url))
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    try:
        port = parsed.port
    except ValueError:
        port = None
    for raw_token in re.split(r"[,\s]+", no_proxy):
        token = raw_token.strip().lower()
        if not token:
            continue
        if token == "*":
            return True
        token_port: str | None = None
        if token.startswith("["):
            end = token.find("]")
            if end == -1:
                host_part = token
            else:
                host_part = token[1:end]
                rest = token[end + 1 :]
                if rest.startswith(":"):
                    token_port = rest[1:]
        elif token.count(":") == 1:
            left, right = token.split(":", 1)
            if right.isdigit():
                host_part, token_port = left, right
            else:
                host_part = token
        else:
            host_part = token
        if token_port and str(port) != token_port:
            continue
        if host_part.startswith("*."):
            host_part = host_part[2:]
        host_part = host_part.lstrip(".")
        if host_part and (host == host_part or host.endswith("." + host_part)):
            return True
    return False


def open_url_with_network(
    request: Any,
    *,
    network: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> Any:
    """Open a URL with the configured proxy and bypass list.

    With no proxy configured, this calls urllib.request.urlopen so normal
    environment or system proxy settings still work.
    """
    network = network if isinstance(network, dict) else {}
    proxy = build_proxy_url(network)
    if not proxy:
        return urllib.request.urlopen(request, timeout=timeout)
    url = request.full_url if hasattr(request, "full_url") else str(request)
    if url_bypasses_proxy(url, str(network.get("no_proxy") or "")):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    else:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return opener.open(request, timeout=timeout)
