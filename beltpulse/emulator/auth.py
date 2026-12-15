"""Sign-in shared with the Advait console (MineIntelligence): tokens are verified by the Advait backend."""
import hashlib
import json
import time
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


class Auth:
    def __init__(self, base_url=None, *, ttl=30., timeout=5.):
        self.base = None
        if base_url:
            url = urlsplit(base_url)
            if url.scheme not in ('http', 'https') or not url.hostname or url.username is not None \
                    or url.query or url.fragment:
                raise ValueError('Auth URL must be an HTTP(S) address without credentials, query or fragment')
            self.base = base_url.rstrip('/')
        self.ttl, self.timeout = ttl, timeout
        self._cache, self._lock = {}, Lock()

    @property
    def enabled(self):
        return self.base is not None

    def _call(self, method, path, *, token=None, body=None):
        headers = {'Accept': 'application/json'}
        data = None
        if body is not None:
            data, headers['Content-Type'] = json.dumps(body).encode(), 'application/json'
        if token:
            headers['Authorization'] = f'Bearer {token}'
        try:
            with urlopen(Request(self.base + path, data=data, method=method, headers=headers),
                         timeout=self.timeout) as response:
                return response.status, json.loads(response.read() or b'{}')
        except HTTPError as exc:
            try:
                payload = json.loads(exc.read() or b'{}')
            except ValueError:
                payload = {}
            payload = payload if isinstance(payload, dict) else {}
            if isinstance(payload.get('error'), dict):  # the Advait backend nests the message
                payload = {'error': str(payload['error'].get('message') or 'Request failed')}
            return exc.code, payload
        except (URLError, OSError, ValueError):
            return 503, {'error': 'The sign-in service is unavailable'}

    def verify(self, token):
        """The signed-in user for a bearer token, or None. Successful checks are cached briefly."""
        if not self.enabled or not token or len(token) > 4096:
            return None
        key, now = hashlib.sha256(token.encode()).hexdigest(), time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] > now:
                return hit[1]
        status, user = self._call('GET', '/auth/me', token=token)
        if status != 200 or not user.get('id') or user.get('active') is False:
            return None
        user = {k: user.get(k) for k in ('id', 'name', 'email', 'role')}
        with self._lock:
            self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
            self._cache[key] = (now + self.ttl, user)
        return user

    def login(self, credentials):
        return self._call('POST', '/auth/login', body=credentials)

    def refresh(self, body):
        return self._call('POST', '/auth/refresh', body=body)
