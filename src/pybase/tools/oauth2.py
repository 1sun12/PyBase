"""OAuth2 sign-in providers (``tools/auth``): Google, GitHub and generic OpenID Connect."""

from __future__ import annotations

import base64
import hashlib
import http.client
import ipaddress
import json
import socket
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, quote_plus, urlencode, urlsplit

import jwt

from pybase.tools.filesystem import File

__all__ = ["OAuth2Error", "PROVIDERS", "Provider", "User", "download_public_file", "new_provider", "s256"]

TIMEOUT = 15  # for connecting and for each read
MAX_RESPONSE = 1 << 20
MAX_AVATAR = 10 << 20
RESPONSE_SECONDS = 30  # total, for a provider response or an avatar, from connecting to the last byte

# name -> display name, scopes and endpoints
PROVIDERS: dict[str, dict[str, Any]] = {
    "google": {
        "displayName": "Google",
        "scopes": ["https://www.googleapis.com/auth/userinfo.profile", "https://www.googleapis.com/auth/userinfo.email"],
        "authURL": "https://accounts.google.com/o/oauth2/v2/auth",
        "tokenURL": "https://oauth2.googleapis.com/token",
        "userInfoURL": "https://www.googleapis.com/oauth2/v3/userinfo",
    },
    "github": {
        "displayName": "GitHub",
        "scopes": ["read:user", "user:email"],
        "authURL": "https://github.com/login/oauth/authorize",
        "tokenURL": "https://github.com/login/oauth/access_token",
        "userInfoURL": "https://api.github.com/user",
    },
    **{name: {"displayName": "OIDC", "scopes": ["openid", "email", "profile"], "authURL": "", "tokenURL": "", "userInfoURL": ""} for name in ("oidc", "oidc2", "oidc3")},
}


class OAuth2Error(Exception):
    """The provider refused the login, or its answer can't be trusted."""


@dataclass
class User:
    """The account at the provider. ``email`` is only set when the provider has verified it."""

    id: str
    name: str = ""
    username: str = ""
    email: str = ""
    avatar_url: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    access_token: str = ""
    refresh_token: str = ""
    expiry: str = ""

    def export(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "username": self.username, "email": self.email, "avatarURL": self.avatar_url,
            "avatarUrl": self.avatar_url, "rawUser": self.raw, "accessToken": self.access_token, "refreshToken": self.refresh_token,
            "expiry": self.expiry,
        }  # fmt: skip


def _is_public(ip: str) -> bool:
    address = ipaddress.ip_address(ip.partition("%")[0])
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_global and not address.is_multicast


def _opener(*handlers: Any, public: bool = False) -> urllib.request.OpenerDirector:
    """Opens web addresses, only ``public`` ones if set. Everything together may take ``RESPONSE_SECONDS``.

    A time limit per read alone lets a slow server drip forever, so each read gets what's left of the total.
    shortcut: a name lookup can't be interrupted, so it only has the system's own limit.
    """
    deadline = time.monotonic() + RESPONSE_SECONDS

    def left() -> float:
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("the response took too long")
        return min(seconds, TIMEOUT)

    def connect(address: tuple[str, int], timeout: Any, source: Any = None) -> socket.socket:
        """``socket.create_connection`` that checks the address first and connects to the checked one, so DNS tricks don't help."""
        error = OSError("the address isn't public")
        for *_, found in socket.getaddrinfo(*address, type=socket.SOCK_STREAM):
            ip = str(found[0])
            if not public or _is_public(ip):
                try:
                    return socket.create_connection((ip, address[1]), left(), source)
                except OSError as err:
                    error = err
        raise error

    class Response(http.client.HTTPResponse):
        def __init__(self, sock: socket.socket, *args: Any, **kwargs: Any) -> None:
            super().__init__(sock, *args, **kwargs)
            raw: Any = self.fp.raw  # the status line, headers and body all come through here
            read = raw.readinto

            def readinto(buffer: Any) -> int | None:
                sock.settimeout(left())
                return read(buffer)

            raw.readinto = readinto

    def limited(base: type[http.client.HTTPConnection]) -> type[http.client.HTTPConnection]:
        class Limited(base):  # type: ignore[misc, valid-type]
            response_class = Response

            def connect(self) -> None:
                self._create_connection = connect
                super().connect()

        return Limited

    class HTTP(urllib.request.HTTPHandler):
        def http_open(self, req: Any) -> Any:
            return self.do_open(limited(http.client.HTTPConnection), req)

    class HTTPS(urllib.request.HTTPSHandler):
        def https_open(self, req: Any) -> Any:
            return self.do_open(limited(http.client.HTTPSConnection), req)

    opener = urllib.request.OpenerDirector()  # build_opener would add FTP, which a redirect can lead to
    for handler in (HTTP, HTTPS, urllib.request.UnknownHandler, *handlers):
        opener.add_handler(handler())
    return opener


def _request(url: str, data: dict[str, str] | None = None, headers: dict[str, str] | None = None) -> tuple[int, Any]:
    """The status and the parsed JSON body (None when it isn't JSON)."""
    if urlsplit(url).scheme not in ("http", "https"):
        raise OAuth2Error(f"invalid provider URL {url!r}")
    body = urlencode(data).encode() if data is not None else None
    request = urllib.request.Request(url, body, {"Accept": "application/json", "User-Agent": "PyBase", **(headers or {})})
    try:
        # without a redirect handler, because a token or secret must not follow one somewhere else
        with _opener(urllib.request.ProxyHandler).open(request) as response:
            status, raw = response.status, response.read(MAX_RESPONSE)
    except OSError as err:
        raise OAuth2Error(f"can't reach {urlsplit(url).netloc}: {err}") from err
    except http.client.HTTPException as err:  # its text is what the server sent, which can hold the client secret
        raise OAuth2Error(f"{urlsplit(url).netloc} didn't send a valid HTTP answer") from err
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, None


def s256(verifier: str) -> str:
    """The PKCE code challenge."""
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def _log_text(text: str) -> str:
    """What another server says, short and on one line for the log."""
    return "".join(c if c.isprintable() else " " for c in text[:300])


def _text(value: Any) -> str:
    return str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


class Provider:
    """One provider with the collection's client id, secret and overrides."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.name = config["name"]
        defaults = PROVIDERS[self.name]
        self.client_id, self.client_secret = config.get("clientId") or "", config.get("clientSecret") or ""
        self.display_name, self.auth_url, self.token_url, self.user_info_url = (
            config.get(k) or defaults[k] for k in ("displayName", "authURL", "tokenURL", "userInfoURL")
        )
        self.scopes = defaults["scopes"]
        self.pkce = config.get("pkce") is not False
        self.extra = config.get("extra") or {}

    def build_auth_url(self, state: str, challenge: str = "") -> str:
        """The login page. It ends in ``redirect_uri=``, for the client to append its own."""
        query = {"client_id": self.client_id, "response_type": "code", "scope": " ".join(self.scopes), "state": state}
        if challenge:
            query |= {"code_challenge": challenge, "code_challenge_method": "S256"}
        return f"{self.auth_url}{'&' if '?' in self.auth_url else '?'}{urlencode(query)}&redirect_uri="

    def fetch_user(self, code: str, verifier: str, redirect_url: str) -> User:
        token = self._exchange(code, verifier, redirect_url)
        raw = self._user_info(token)
        user = self._parse(raw, token)
        if not user.id:
            raise OAuth2Error("the provider didn't return an account id")
        user.raw, user.access_token, user.refresh_token = raw, token["access_token"], _text(token.get("refresh_token"))
        try:
            user.expiry = datetime.fromtimestamp(time.time() + int(token["expires_in"]), UTC).strftime("%Y-%m-%d %H:%M:%S.000Z")
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            pass  # not every provider's token expires
        return user

    def _exchange(self, code: str, verifier: str, redirect_url: str) -> dict[str, Any]:
        basic = base64.b64encode(f"{quote(self.client_id, '')}:{quote(self.client_secret, '')}".encode()).decode()
        data = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_url}
        if self.pkce and verifier:
            data["code_verifier"] = verifier
        status, token = _request(self.token_url, data | {"client_id": self.client_id, "client_secret": self.client_secret})
        if status in (400, 401) and isinstance(token, dict) and token.get("error") == "invalid_client":
            # some servers only take the client's credentials in the header
            status, token = _request(self.token_url, data, {"Authorization": f"Basic {basic}"})
        if status >= 300 or not isinstance(token, dict) or not isinstance(token.get("access_token"), str):
            reason = _text(token.get("error_description") or token.get("error")) if isinstance(token, dict) else ""
            for secret in filter(None, (basic, self.client_secret, quote(self.client_secret, ""), quote_plus(self.client_secret))):
                reason = reason.replace(secret, "***")  # some providers repeat the request, in any of the ways it was sent
            raise OAuth2Error(f"no token from {self.name} ({status}) {_log_text(reason)}".rstrip())
        return token

    def _get(self, url: str, token: dict[str, Any]) -> tuple[int, Any]:
        return _request(url, headers={"Authorization": f"Bearer {token['access_token']}"})

    def _user_info(self, token: dict[str, Any]) -> dict[str, Any]:
        if not self.user_info_url:
            return self._id_token(token)
        status, raw = self._get(self.user_info_url, token)
        if status >= 300 or not isinstance(raw, dict):
            raise OAuth2Error(f"no profile from {self.name} ({status})")
        return raw

    def _id_token(self, token: dict[str, Any]) -> dict[str, Any]:
        """The profile inside the ID token, which came straight from the token endpoint."""
        if self.extra.get("jwksURL"):
            raise OAuth2Error("checking ID token signatures isn't supported yet: set userInfoURL instead of jwksURL")
        options = {"verify_signature": False, "verify_exp": True, "verify_aud": True, "verify_iat": True, "verify_nbf": True, "require": ["exp", "aud"]}
        try:
            claims = jwt.decode(_text(token.get("id_token")), options=options, audience=self.client_id, leeway=300)  # pyright: ignore[reportArgumentType]
        except jwt.PyJWTError as err:
            raise OAuth2Error(f"invalid ID token: {err}") from err
        issuers = self.extra.get("issuers")
        if issuers and claims.get("iss") not in issuers:
            raise OAuth2Error("the ID token is from another issuer")
        return claims

    def _parse(self, raw: dict[str, Any], token: dict[str, Any]) -> User:
        """OpenID Connect claims, which Google uses too."""
        verified = raw.get("email_verified") in (True, "true", "True", "1", 1)
        return User(
            _text(raw.get("sub")), _text(raw.get("name")), _text(raw.get("preferred_username")),
            _text(raw.get("email")) if verified else "", _text(raw.get("picture")),
        )  # fmt: skip


class _GitHub(Provider):
    def _parse(self, raw: dict[str, Any], token: dict[str, Any]) -> User:
        user = User(_text(raw.get("id")), _text(raw.get("name")), _text(raw.get("login")), "", _text(raw.get("avatar_url")))
        status, emails = self._get(self.user_info_url + "/emails", token)  # the profile doesn't say whether its email is verified
        for item in emails if status < 300 and isinstance(emails, list) else []:
            if isinstance(item, dict) and item.get("primary") is True and item.get("verified") is True:
                user.email = _text(item.get("email"))
        return user


def new_provider(config: dict[str, Any]) -> Provider:
    """Raises ``OAuth2Error`` for a provider this version doesn't know."""
    if config.get("name") not in PROVIDERS:
        raise OAuth2Error(f"unknown provider {config.get('name')!r}")
    return (_GitHub if config["name"] == "github" else Provider)(config)


# --- avatars ---------------------------------------------------------------------------------


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> urllib.request.Request | None:
        fp.close()  # or the whole body would be read into memory first, however long it is
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_public_file(url: str) -> File:
    """Download a small file from the public internet, never from this machine or its network."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise OAuth2Error("not a web address")
    opener = _opener(_Redirect, urllib.request.HTTPDefaultErrorHandler, urllib.request.HTTPErrorProcessor, public=True)
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": "PyBase"})) as response:
            content = response.read(MAX_AVATAR + 1)
    except (OSError, ValueError, http.client.HTTPException) as err:
        raise OAuth2Error(_log_text(f"can't download the avatar: {err}")) from None  # the log would show the full text of err
    if not content or len(content) > MAX_AVATAR:
        raise OAuth2Error("the avatar is empty or too large")
    return File.from_bytes(content, parts.path.rpartition("/")[2] or "avatar")
