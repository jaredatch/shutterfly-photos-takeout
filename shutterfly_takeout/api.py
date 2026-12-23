"""Client for Shutterfly's web API and downloads."""
import json
import random
import re
import threading
import time

import requests

from .auth import LoginExpired

RPC_URL = "https://cmd.thislife.com/json"
PHOTO_URL = "https://uniim1.shutterfly.com/services/download/"
TIMEOUT = (15, 120)  # connect, then longest gap between bytes
HEADERS = {
    "Origin": "https://photos3.shutterfly.com",
    "Referer": "https://photos3.shutterfly.com/",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
}


class ApiError(Exception):
    """A request failed, or may have: a timeout does not say whether Shutterfly acted on it."""


class Refused(ApiError):
    """Shutterfly answered and said no, so nothing was done."""


LINK = r"(?i)\b[a-z][a-z0-9+.-]*://\S+"


def redact(text):
    """Strip anything that could be a link or a token from text that came from outside."""
    text = re.sub(LINK, "[link]", str(text))
    text = re.sub(r"eyJ[\w-]{8,}(\.[\w-]+)*", "[token]", text)
    return re.sub(r"\S{80,}", "[long value]", text)[:300]


def without_links(value):
    """A copy of a reply with every link removed, for storing. Links can carry their own permission."""
    if isinstance(value, dict):
        return {key: without_links(item) for key, item in value.items()}
    if isinstance(value, list):
        return [without_links(item) for item in value]
    if isinstance(value, str):
        return re.sub(LINK, "[link]", value)
    return value


def describe(error):
    """An error as text that is safe to print and store. Network errors can quote the whole URL."""
    if isinstance(error, requests.RequestException):
        return type(error).__name__
    return redact(f"{type(error).__name__}: {error}")


class Client:
    def __init__(self, tokens, retries=4):
        self.tokens = tokens
        self.retries = retries
        self._local = threading.local()

    @property
    def http(self):
        """One connection pool per thread: `download` runs several workers, and a Session is not shared safely."""
        if not hasattr(self._local, "http"):
            self._local.http = requests.Session()
            self._local.http.headers.update(HEADERS)
        return self._local.http

    def _attempts(self, send, what):
        """Call send() until it works. send() runs again each time, so it uses the current token."""
        for attempt in range(self.retries + 1):
            if attempt:
                time.sleep(min(60, 2 ** attempt) + random.random())
            try:
                response = send()
            except requests.RequestException as error:
                # Only the error type: the full message can contain the URL.
                problem = type(error).__name__
                continue
            if 300 <= response.status_code < 400:  # never followed: it would send the request, and sign-in, again
                response.close()
                raise ApiError(f"{what}: Shutterfly redirected the request (HTTP {response.status_code})")
            if response.status_code in (401, 403):
                response.close()
                raise LoginExpired(f"{what}: Shutterfly refused the login (HTTP {response.status_code}).")
            if response.status_code == 429 or response.status_code >= 500:
                problem = f"HTTP {response.status_code}"
                response.close()
                continue
            if response.status_code >= 400:
                response.close()
                raise ApiError(f"{what}: HTTP {response.status_code}")
            return response
        raise ApiError(f"{what}: gave up after {self.retries + 1} tries ({problem})")

    def call(self, method, *params):
        """Make one JSON-RPC call and return its payload."""
        def send():
            token = self.tokens.get()
            body = {"method": method, "params": [token, *params],
                    "headers": {"X-SFLY-SubSource": "library"}, "id": None}
            return self.http.post(
                RPC_URL, params={"method": method}, data=json.dumps(body), timeout=TIMEOUT, allow_redirects=False,
                headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                         "Authorization": f"Bearer {token}"})

        response = self._attempts(send, method)
        try:
            reply = response.json()
        except (ValueError, requests.RequestException):
            raise ApiError(f"{method}: the reply was not JSON") from None
        if not isinstance(reply, dict):
            raise ApiError(f"{method}: the reply was not in the usual form")
        result = reply.get("result") if isinstance(reply.get("result"), dict) else {}
        if result.get("success"):
            return result.get("payload")
        error = reply.get("error")
        message = result.get("message") or (error.get("message") if isinstance(error, dict) else error)
        if "token" in str(message).lower():
            raise LoginExpired(f"{method}: {redact(message)}")
        if result.get("success") is False:
            raise Refused(f"{method}: {redact(message or 'no reason given')}")
        # Neither a yes nor a no. Callers that queue work must not assume it was refused.
        raise ApiError(f"{method}: the reply was not in the usual form")

    def open_photo(self, encrypted_id):
        """Open the compressed copy of a photo as a stream."""
        def send():
            return self.http.get(PHOTO_URL + encrypted_id, params={"cn": "THISLIFE"}, stream=True, timeout=TIMEOUT,
                                 headers={"Authorization": f"Bearer {self.tokens.get()}"})
        return self._attempts(send, "photo download")

    def open_signed(self, url):
        """Open a temporary storage link. It carries its own permission, so our token is not sent."""
        try:
            response = self.http.get(url, stream=True, timeout=TIMEOUT)
        except requests.RequestException as error:
            raise ApiError(f"file download: {type(error).__name__}") from None
        if response.status_code != 200:
            response.close()
            raise ApiError(f"file download: HTTP {response.status_code}")
        return response
