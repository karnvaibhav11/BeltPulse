import http.client
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from beltpulse.emulator.auth import Auth
from beltpulse.emulator.master import Master
from beltpulse.emulator.master_web import create_server


class FakeAdvaitBackend(BaseHTTPRequestHandler):
    calls = 0

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        type(self).calls += 1
        if self.path == '/api/auth/me' and self.headers.get('Authorization') == 'Bearer good-token':
            return self.reply(200, {'id': 'u1', 'name': 'Ada', 'email': 'ada@example.com', 'role': 'ADMIN',
                                    'active': True, 'passwordHash': 'must-not-leak'})
        self.reply(401, {'error': {'message': 'Unauthorized'}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path == '/api/auth/login' and body == {'email': 'ada@example.com', 'password': 'right'}:
            return self.reply(200, {'accessToken': 'good-token', 'refreshToken': 'r', 'user': {'id': 'u1'}})
        self.reply(401, {'error': {'message': 'Invalid email or password', 'code': 'INVALID_CREDENTIALS'}})

    def log_message(self, *args):
        pass


class SignInGateTests(unittest.TestCase):
    def serve(self, handler_or_server):
        thread = threading.Thread(target=handler_or_server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(handler_or_server.shutdown)

    def setUp(self):
        backend = ThreadingHTTPServer(('127.0.0.1', 0), FakeAdvaitBackend)
        self.addCleanup(backend.server_close)
        self.serve(backend)
        self.auth_url = f'http://127.0.0.1:{backend.server_port}/api'
        self.master = Master('convnext_tiny', .0164, 'RECORDED CCTV', .0098)
        self.addCleanup(self.master.close)

    def request(self, server, method, path, body=None, token=None, host=None, origin=None):
        conn = http.client.HTTPConnection('127.0.0.1', server.server_port)
        headers = {'Host': host or f'127.0.0.1:{server.server_port}'}
        if body is not None:
            headers['Content-Type'] = 'application/json'
        if token:
            headers['Authorization'] = f'Bearer {token}'
        if origin:
            headers['Origin'] = origin
        conn.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = conn.getresponse()
        data = json.loads(response.read() or b'{}')
        conn.close()
        return response.status, data

    def test_private_data_needs_an_advait_sign_in(self):
        with create_server(self.master, 0, auth=Auth(self.auth_url)) as server:
            self.serve(server)
            status, state = self.request(server, 'GET', '/api/state')
            self.assertEqual(status, 200)
            self.assertFalse({'registers', 'journal'} & set(state))
            self.assertNotIn('plc', self.request(server, 'GET', '/api/site')[1])
            for path in ('/api/model', '/api/auth/session', '/api/figure/x.png'):
                self.assertIn(self.request(server, 'GET', path)[0], (401, 404))
            self.assertEqual(self.request(server, 'GET', '/api/model', token='nope')[0], 401)
            self.assertEqual(self.request(server, 'POST', '/api/reconcile', {})[0], 401)
            status, user = self.request(server, 'GET', '/api/auth/session', token='good-token')
            self.assertEqual((status, user['user']['email']), (200, 'ada@example.com'))
            self.assertNotIn('passwordHash', json.dumps(user))
            self.assertEqual(self.request(server, 'GET', '/api/model', token='good-token')[0], 200)
            state = self.request(server, 'GET', '/api/state', token='good-token')[1]
            self.assertIn('registers', state)
            self.assertIn('plc', self.request(server, 'GET', '/api/site', token='good-token')[1])

    def test_login_is_proxied_and_error_messages_are_flattened(self):
        with create_server(self.master, 0, auth=Auth(self.auth_url)) as server:
            self.serve(server)
            status, tokens = self.request(server, 'POST', '/api/auth/login',
                                          {'email': 'ada@example.com', 'password': 'right', 'extra': 'dropped'})
            self.assertEqual((status, tokens['accessToken']), (200, 'good-token'))
            status, error = self.request(server, 'POST', '/api/auth/login',
                                         {'email': 'ada@example.com', 'password': 'wrong'})
            self.assertEqual((status, error), (401, {'error': 'Invalid email or password'}))
            self.assertEqual(self.request(server, 'POST', '/api/auth/login', {'email': 'ada@example.com'})[0], 400)

    def test_sign_in_fails_closed_when_not_configured(self):
        with create_server(self.master, 0) as server:
            self.serve(server)
            status, body = self.request(server, 'GET', '/api/model', token='good-token')
            self.assertEqual((status, body['configured']), (503, False))
            self.assertEqual(self.request(server, 'POST', '/api/auth/login', {'email': 'a', 'password': 'b'})[0], 503)

    def test_successful_verification_is_cached_briefly(self):
        auth = Auth(self.auth_url, ttl=60)
        FakeAdvaitBackend.calls = 0
        self.assertEqual(auth.verify('good-token')['role'], 'ADMIN')
        self.assertEqual(auth.verify('good-token')['role'], 'ADMIN')
        self.assertEqual(FakeAdvaitBackend.calls, 1)
        self.assertIsNone(auth.verify('other'))
        with self.assertRaises(ValueError):
            Auth('http://user:secret@example.com/api')

    def test_proxy_host_is_accepted_only_for_configured_public_origins(self):
        with create_server(self.master, 0, public_origins=['https://advait.example']) as server:
            self.serve(server)
            ok = self.request(server, 'GET', '/api/state', host='advait.example', origin='https://advait.example')
            self.assertEqual(ok[0], 200)
            self.assertEqual(self.request(server, 'GET', '/api/state', host='evil.example')[0], 403)
            self.assertEqual(self.request(server, 'GET', '/api/state', host='advait.example',
                                          origin='https://evil.example')[0], 403)
