import base64
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests
import yaml

from club.cli import main, parser
from club.config import DEFAULT_TOKENFILE, Options, load_options
from club.session import ClubClient, SessionStore


class ClubTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, text, cookie=None, status=200):
                self.send_response(status)
                self.send_header('Content-Type', 'text/html')
                if cookie:
                    self.send_header('Set-Cookie', cookie)
                self.end_headers()
                self.wfile.write(text.encode())

            def do_GET(self):
                server = self.server
                query = parse_qs(urlsplit(self.path).query)
                if query.get('action') == ['login']:
                    self.reply('''<form>
                        <input type="hidden" name="__VIEWSTATE" value="state&amp;1">
                        <input type="hidden" name="__VIEWSTATEFIELDCOUNT" value="2">
                        <input type="hidden" name="__VIEWSTATE1" value="state2">
                        <input type="hidden" name="__EVENTVALIDATION" value="valid">
                        <input type="password" name="ctl00$ctl00$password">
                        </form>''', 'landing=1; Path=/')
                elif query.get('page_id') == ['0']:
                    server.probes += 1
                    if f'auth={server.token}' in self.headers.get('Cookie', ''):
                        self.reply('<a href="/logout">Logout</a>', 'rotated=1; Path=/; HttpOnly')
                    else:
                        self.reply('<a href="/login">Sign In</a>')
                else:
                    self.reply('Welcome')

            def do_POST(self):
                server = self.server
                server.posts += 1
                fields = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
                expected = {
                    '__VIEWSTATE': ['state&1'], '__VIEWSTATE1': ['state2'],
                    '__EVENTVALIDATION': ['valid'],
                    'ctl00$ctl00$login_name': ['tester'],
                    'ctl00$ctl00$password': ['correct'],
                    'ctl00$ctl00$hiddenPassword': [base64.b64encode(b'correct').decode()],
                }
                if all(fields.get(k) == v for k, v in expected.items()) and 'landing=1' in self.headers.get('Cookie', ''):
                    server.token = f'fresh-{server.posts}'
                    self.reply('OK', f'auth={server.token}; Path=/; HttpOnly')
                else:
                    # ClubExpress can return HTTP 200 for failed authentication.
                    self.reply('Incorrect username/password')

        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.token = self.root / 'state' / 'tokenfile'
        self.config = self.root / 'config.yaml'
        self.host = f'http://127.0.0.1:{self.server.server_port}'
        self.server.posts = self.server.probes = 0
        self.server.token = 'existing'
        self.values = {'host': self.host, 'username': 'tester', 'password': 'correct', 'tokenfile': str(self.token), 'delay': 0, 'jitter': 0}
        self.write_config()

    def write_config(self):
        self.config.write_text(yaml.safe_dump(self.values))

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main(['--config', str(self.config), *args])
        return status, out.getvalue(), err.getvalue()

    def seed_token(self, value='existing', host=None, expires=None):
        session = requests.Session()
        session.cookies.set('auth', value, domain='127.0.0.1', path='/', expires=expires)
        SessionStore(self.token, host or self.host).save(session)
        session.close()

    def test_fail_missing_does_not_login(self):
        self.assertEqual(self.run_cli('check', '-a', 'fail'), (1, '', 'Session token missing\n'))
        self.assertEqual(self.server.posts, 0)
        self.assertEqual(self.server.probes, 0)

    def test_fail_invalid_does_not_login(self):
        self.seed_token('stale')
        self.assertEqual(self.run_cli('check', '-a', 'fail'), (1, '', 'Session token invalid\n'))
        self.assertEqual(self.server.posts, 0)
        self.assertEqual(self.server.probes, 1)

    def test_auto_missing_logs_in(self):
        self.assertEqual(self.run_cli('check'), (0, 'Session token valid\n', ''))
        self.assertEqual(self.server.posts, 1)
        self.assertEqual(self.token.stat().st_mode & 0o777, 0o600)
        self.assertNotIn('correct', self.token.read_text())

    def test_auto_invalid_tries_request_then_logs_in(self):
        self.seed_token('stale')
        self.assertEqual(self.run_cli('check')[0], 0)
        self.assertEqual(self.server.posts, 1)
        self.assertEqual(self.server.probes, 3)  # rejected request, verify login, retry

    def test_valid_token_needs_no_credentials_in_either_mode(self):
        for mode in ['auto', 'fail']:
            with self.subTest(mode=mode):
                self.seed_token()
                self.values.pop('username', None)
                self.values.pop('password', None)
                self.write_config()
                self.assertEqual(self.run_cli('check', '-a', mode), (0, 'Session token valid\n', ''))
                self.assertEqual(self.server.posts, 0)
                self.assertIn('rotated', self.token.read_text())

    def test_login_forces_refresh_even_in_fail_mode(self):
        self.seed_token()
        original = self.token.read_bytes()
        self.assertEqual(self.run_cli('login', '-a', 'fail'), (0, 'Session token created\n', ''))
        self.assertEqual(self.server.posts, 1)
        self.assertNotEqual(original, self.token.read_bytes())

    def test_wrong_credentials_fail_without_replacing_token(self):
        self.seed_token()
        original = self.token.read_bytes()
        for command in ['login', 'check']:
            with self.subTest(command=command):
                self.server.token = 'expired'
                self.assertEqual(self.run_cli(command, '-p', 'wrong'), (1, '', 'Authentication failed\n'))
                self.assertEqual(original, self.token.read_bytes())

    def test_missing_credentials(self):
        self.values.pop('password')
        self.write_config()
        self.assertEqual(self.run_cli('login'), (1, '', 'Authentication failed\n'))
        self.assertEqual(self.run_cli('check'), (1, '', 'Authentication failed\n'))
        self.assertEqual(self.server.posts, 0)

    def test_corrupt_and_wrong_host_token(self):
        for content in ['not json', '[]', '{"version": 1}', '{"cookies": [null]}']:
            with self.subTest(content=content):
                self.token.parent.mkdir(exist_ok=True)
                self.token.write_text(content)
                self.assertEqual(self.run_cli('check', '-a', 'fail')[2], 'Session token invalid\n')
        self.seed_token(host='https://other.example')
        self.assertEqual(self.run_cli('check', '-a', 'fail')[2], 'Session token invalid\n')
        self.assertEqual(self.server.posts, 0)
        self.assertEqual(self.run_cli('check')[0], 0)
        self.assertEqual(self.server.posts, 1)

    def test_expired_cookie_is_not_sent(self):
        self.seed_token(expires=1)
        self.assertEqual(self.run_cli('check', '-a', 'fail')[2], 'Session token invalid\n')

    def test_options_before_and_after_command_override_yaml(self):
        self.values.update({'authmode': 'fail', 'password': 'wrong'})
        self.write_config()
        self.assertEqual(self.run_cli('-a', 'auto', 'check', '-p', 'correct')[0], 0)
        args = parser().parse_args(['-u', 'before', 'check', '-u', 'after'])
        self.assertEqual(args.username, 'after')

    def test_default_config_and_paths_expand_home(self):
        with patch.dict(os.environ, {'HOME': str(self.root)}):
            path = self.root / '.config/club/club.yaml'
            path.parent.mkdir(parents=True)
            path.write_text('username: configured\n')
            options = load_options(parser().parse_args(['check']))
            self.assertEqual(options.username, 'configured')
            self.assertEqual(options.host, 'https://www.example.org')
            self.assertEqual(options.authmode, 'auto')
            self.assertEqual(options.tokenfile, Path(DEFAULT_TOKENFILE).expanduser())

    def test_invalid_config_and_explicit_missing_config(self):
        for content in ['[]', 'password: 123', 'authmode: nope', 'unknown: yes', 'host: https://user:pass@example.com']:
            self.config.write_text(content)
            self.assertEqual(self.run_cli('check')[0], 2)
        self.config.unlink()
        self.assertEqual(self.run_cli('check')[0], 2)

    def test_network_failure_obeys_auth_policy(self):
        self.seed_token()
        with patch.object(requests.Session, 'get', side_effect=requests.Timeout):
            self.assertEqual(self.run_cli('check', '-a', 'fail'), (1, '', 'Session token invalid\n'))
            self.assertEqual(self.run_cli('check'), (1, '', 'Authentication failed\n'))
            self.assertEqual(self.run_cli('login'), (1, '', 'Authentication failed\n'))

    def test_public_http_200_is_not_authentication(self):
        response = requests.Response()
        response.status_code = 200
        response._content = b'<a href="/login">Sign In</a><script>function logout() {}</script>'
        self.assertFalse(ClubClient.is_authenticated(response))
        response._content = b'<a href="/logout">Logout</a>'
        self.assertTrue(ClubClient.is_authenticated(response))

    def test_pool_authenticates_once_for_concurrent_missing_tokens(self):
        from club.tasks import CETaskPool
        options = load_options(parser().parse_args(['--config', str(self.config), 'check']))
        with CETaskPool(options, workers=8) as pool:
            futures = [pool.submit(lambda c: c.check()) for _ in range(8)]
            self.assertEqual([f.result(timeout=5) for f in futures], [True]*8)
        self.assertEqual(self.server.posts, 1)

    def test_old_response_does_not_overwrite_new_login(self):
        from concurrent.futures import ThreadPoolExecutor
        self.seed_token()
        options = load_options(parser().parse_args(['--config', str(self.config), 'check']))
        older, newer = ClubClient(options), ClubClient(options)
        entered, release = threading.Event(), threading.Event()
        def slow_response():
            entered.set()
            self.assertTrue(release.wait(timeout=5))
            return True
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(older.authenticated, slow_response, bool)
                self.assertTrue(entered.wait(timeout=5))
                newer.login()
                fresh = self.token.read_bytes()
                release.set()
                self.assertTrue(future.result(timeout=5))
            self.assertEqual(self.token.read_bytes(), fresh)
        finally:
            release.set()
            older.close()
            newer.close()

    def test_cookie_attributes_survive_roundtrip(self):
        source, target = requests.Session(), requests.Session()
        source.cookies.set_cookie(requests.cookies.create_cookie('auth', 'abc', domain='.example.org', path='/private', secure=True, rest={'HttpOnly': None}, expires=2000000000))
        store = SessionStore(self.token, self.host)
        store.save(source)
        self.assertEqual(store.load(target), 'loaded')
        before, after = next(iter(source.cookies)), next(iter(target.cookies))
        self.assertEqual(before.__dict__, after.__dict__)
        source.close()
        target.close()


if __name__ == '__main__':
    unittest.main()
