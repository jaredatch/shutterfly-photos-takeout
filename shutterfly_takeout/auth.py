"""Keeps a Shutterfly login alive.

A login token lasts 23 hours. The renewal token taken from a signed-in browser gets new ones without
a browser, so long waits don't need someone to sign in every day. Both are private: they live in files
only the owner can read, and are never printed.
"""
import base64
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import quote, unquote

import requests

CONFIG_DIR = Path.home() / ".config" / "shutterfly-takeout"
RENEW_URL = "https://accounts.shutterfly.com/sso/v2/tokens"
RENEW_BEFORE = 3600  # renew when less than this many seconds remain

# The library ID is optional here: `inventory` can also read it from the listing.
SNIPPET = """copy(JSON.stringify({refresh: $sflyAuth.refreshToken, client: $sflyAuth.iamConfig.appClientId, \
user: document.cookie.match(/LastAuthUser=([^;]+)/)[1], \
life_uid: typeof ThisLife === "undefined" ? null : ThisLife.lifeUid}))"""


class LoginExpired(Exception):
    """The login is missing, expired or refused. Someone has to sign in again."""


def expiry(token):
    """Return a token's expiry as Unix seconds."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return int(json.loads(base64.urlsafe_b64decode(payload))["exp"])
    except (AttributeError, IndexError, KeyError, ValueError, TypeError):
        # "from None" keeps the token itself out of any traceback.
        raise LoginExpired("That is not a valid Shutterfly token.") from None


def write_private(path, text):
    """Replace a file in one step, readable only by its owner."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
    os.replace(part, path)


def fetch_token(session):
    """Trade the renewal token for a new login token."""
    name = f"CognitoIdentityServiceProvider.{session['client']}.{quote(unquote(session['user']), safe='')}"
    try:
        response = requests.get(RENEW_URL, headers={"Cookie": f"{name}.refreshToken={session['refresh']}"},
                                timeout=30)
        found = response.json() if response.status_code == 200 else []
        found = [token for token in found if isinstance(token, dict)] if isinstance(found, list) else []
    except (requests.RequestException, ValueError) as error:
        raise ConnectionError(f"Could not reach the Shutterfly login service ({type(error).__name__}).") from None
    if response.status_code == 429 or response.status_code >= 500:
        raise ConnectionError(f"The Shutterfly login service is having trouble (HTTP {response.status_code}).")
    for token in found:
        if str(token.get("name")).endswith(".idToken") and expiry(token.get("value")) > time.time() + RENEW_BEFORE:
            return token["value"]
    raise LoginExpired("Shutterfly would not renew the login. Sign in again and run: shutterfly-takeout login")


class Login:
    def __init__(self, folder=CONFIG_DIR):
        self.token_path = Path(folder) / "token"
        self.session_path = Path(folder) / "session.json"
        self._lock = threading.Lock()

    def save(self, text):
        """Store what the browser snippet copied, after proving that it works."""
        try:
            session = json.loads(text)
            if not all(isinstance(session.get(key), str) and session[key] for key in ("refresh", "client", "user")):
                raise ValueError
        except (ValueError, AttributeError):
            raise LoginExpired("That is not what the browser line copies. Run the steps again, and check "
                               "that the console showed no error.") from None
        token = fetch_token(session)
        write_private(self.session_path, json.dumps(session))
        write_private(self.token_path, token)

    def session(self):
        try:
            saved = json.loads(self.session_path.read_text())
            return saved if isinstance(saved, dict) else {}
        except (FileNotFoundError, ValueError):  # none saved, or the file is damaged: sign in again
            return {}

    def get(self):
        """Return a working token, renewing it first if it is close to expiring."""
        with self._lock:
            try:
                token = self.token_path.read_text().strip()
                left = expiry(token) - time.time()
            except (FileNotFoundError, LoginExpired):  # none saved, or the file is damaged
                token, left = None, 0
            if left > RENEW_BEFORE:
                return token
            session = self.session()
            if session:
                try:
                    token = fetch_token(session)
                    write_private(self.token_path, token)
                    return token
                except ConnectionError:
                    if left <= 60:
                        raise
            if left > 60:
                return token
            raise LoginExpired("Not signed in. Run: shutterfly-takeout login")
