"""Run inside the isolated API test container using a one-time synthetic identity."""
import base64
import hashlib
import secrets
import socket
import sys
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import requests

ORIGIN = "http://127.0.0.1:18112"
ISSUER = ORIGIN + "/realms/contracts"
CLIENT = "contract-workspace"


class LoginForm(HTMLParser):
    action = None

    def handle_starttag(self, tag, attrs):
        if tag == "form" and dict(attrs).get("id") == "kc-form-login":
            self.action = dict(attrs)["action"]


def login(closed=False):
    # Route the browser's loopback origin to the private bridge with no published ports.
    original = socket.getaddrinfo
    socket.getaddrinfo = lambda host, *a, **kw: original("edge" if host == "127.0.0.1" else host, *a, **kw)
    session = requests.Session()
    session.trust_env = False

    def call(method, url, **kwargs):
        assert url.startswith(ORIGIN + "/")
        # Chromium accepts Secure cookies on loopback. Ask the jar to keep its
        # domain, path and expiry checks when emulating that exception here.
        scoped = requests.Request(method, "https" + url[4:]).prepare()
        cookies = requests.cookies.get_cookie_header(session.cookies, scoped)
        if cookies:
            kwargs.setdefault("headers", {})["Cookie"] = cookies
        return session.request(method, url, timeout=10, allow_redirects=False, **kwargs)

    assert call("GET", ORIGIN + "/", headers={"Host": "wrong.example.test"}).status_code == 421
    assert "<html" in call("GET", ORIGIN + "/").text.lower()
    assert call("GET", ORIGIN + "/ui/config").json()["issuer"] == ISSUER
    document = call("GET", ISSUER + "/.well-known/openid-configuration",
                    headers={"Forwarded": "host=outside.example", "X-Forwarded-Host": "wrong.example.test",
                             "X-Forwarded-Proto": "https", "X-Forwarded-Port": "443"}).json()
    assert document["issuer"] == ISSUER
    endpoint = ISSUER + "/protocol/openid-connect/"
    assert document["token_endpoint"] == endpoint + "token"
    assert document["authorization_endpoint"] == endpoint + "auth"
    assert document["jwks_uri"] == endpoint + "certs"
    if closed:
        assert call("GET", ORIGIN + "/api/contracts").status_code == 503
        return
    for path in ("/admin/", "/realms/master/", "/metrics", "/health/dependencies", "/internal/v1/authorize"):
        assert call("GET", ORIGIN + path).status_code == 404

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_hex(16)
    params = dict(client_id=CLIENT, scope="openid", response_type="code", redirect_uri=ORIGIN + "/",
                  state=state, code_challenge_method="S256", code_challenge=challenge)
    invalid = dict(params, redirect_uri="http://127.0.0.1:8012/")
    assert call("GET", endpoint + "auth", params=invalid).status_code == 400
    page = call("GET", endpoint + "auth", params=params)
    assert page.status_code == 200
    form = LoginForm()
    form.feed(page.text)
    assert form.action and form.action.startswith(ISSUER + "/login-actions/")
    password = sys.stdin.read()
    assert len(password) == 48
    response = call("POST", form.action, data={"username": "probe", "password": password},
                    headers={"Origin": ORIGIN})
    assert response.status_code in (302, 303)
    redirect = urlsplit(response.headers["Location"])
    assert redirect.scheme + "://" + redirect.netloc + redirect.path == ORIGIN + "/"
    query = parse_qs(redirect.query)
    assert query["state"] == [state]
    token = call("POST", endpoint + "token", data={"grant_type": "authorization_code", "client_id": CLIENT,
                 "redirect_uri": ORIGIN + "/", "code_verifier": verifier, "code": query["code"][0]},
                 headers={"Origin": ORIGIN})
    assert token.status_code == 200 and token.json().get("access_token")
    return token.json()["access_token"]


if __name__ == "__main__":
    login(sys.argv[1] == "closed")
