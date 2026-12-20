"""Verification tests for reverse-proxy client IP trust and Compose network isolation."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_compose_pins_nginx_ip_and_isolates_backend_and_postgres() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    # Neither backend nor postgres may expose host ports.
    assert "ports" not in services["backend"]
    assert "ports" not in services["postgres"]

    # Explicit IPAM subnet and static Nginx IP matching Uvicorn FORWARDED_ALLOW_IPS.
    ipam_configs = compose["networks"]["vaidh_internal"]["ipam"]["config"]
    assert len(ipam_configs) == 1
    assert ipam_configs[0]["subnet"] == "172.28.0.0/24"

    nginx_ip = services["nginx"]["networks"]["vaidh_internal"]["ipv4_address"]
    trusted = str(services["backend"]["environment"]["FORWARDED_ALLOW_IPS"]).strip()
    assert nginx_ip == "172.28.0.10"
    assert trusted == nginx_ip
    assert trusted != "*"


def test_backend_dockerfile_sets_restricted_forwarded_allow_ips() -> None:
    content = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "--proxy-headers" in content
    assert "--forwarded-allow-ips" in content
    assert 'ENV FORWARDED_ALLOW_IPS="127.0.0.1"' in content
    assert "--forwarded-allow-ips '*'" not in content
    assert '--forwarded-allow-ips "*"' not in content


def test_proxy_headers_middleware_trusts_only_exact_nginx_ip() -> None:
    app = FastAPI()
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="172.28.0.10")

    @app.get("/client-ip")
    def client_ip(request: Request) -> dict[str, str]:
        return {"client": request.client.host if request.client else "unknown"}

    # Trusted proxy IP: real client IP from X-Forwarded-For is accepted.
    trusted_client = TestClient(app, client=("172.28.0.10", 50000))
    resp_trusted = trusted_client.get(
        "/client-ip",
        headers={"X-Forwarded-For": "203.0.113.42", "X-Forwarded-Proto": "https"},
    )
    assert resp_trusted.status_code == 200
    assert resp_trusted.json()["client"] == "203.0.113.42"

    # Trusted proxy with spoofed left-most IP: rightmost non-trusted IP wins.
    resp_spoofed_chain = trusted_client.get(
        "/client-ip",
        headers={"X-Forwarded-For": "198.51.100.1, 203.0.113.42"},
    )
    assert resp_spoofed_chain.status_code == 200
    assert resp_spoofed_chain.json()["client"] == "203.0.113.42"

    # Untrusted peer: X-Forwarded-For MUST be ignored.
    untrusted_client = TestClient(app, client=("198.51.100.99", 50000))
    resp_untrusted = untrusted_client.get(
        "/client-ip",
        headers={"X-Forwarded-For": "203.0.113.42"},
    )
    assert resp_untrusted.status_code == 200
    assert resp_untrusted.json()["client"] == "198.51.100.99"
