import threading
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

from openpilot.tools.lib import auth


def _http_get(url: str) -> tuple[int, str]:
  try:
    with urlopen(url, timeout=5) as resp:
      return resp.status, resp.read().decode('utf-8')
  except HTTPError as e:
    return e.code, e.read().decode('utf-8')


class TestAuthRedirectLink(unittest.TestCase):
  def test_embeds_nonce_in_state(self):
    nonce = 'test-csrf-nonce-1234567890'
    for method in ('google', 'github', 'apple'):
      url = auth.auth_redirect_link(method, 43210, nonce)
      params = parse_qs(urlsplit(url).query)
      self.assertEqual(params['state'], [f'service,localhost:43210,{nonce}'])

  def test_rejects_empty_nonce(self):
    with self.assertRaises(ValueError):
      auth.auth_redirect_link('google', 43210, '')
    with self.assertRaises(ValueError):
      auth.auth_redirect_link('google', 43210, '   ')


class TestClientRedirectHandler(unittest.TestCase):
  def _start_server(self, state_nonce: str):
    server = auth.ClientRedirectServer(('localhost', 0), auth.ClientRedirectHandler, state_nonce=state_nonce)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    thread.start()
    self.addCleanup(server.server_close)
    self.addCleanup(thread.join, 2)
    self.addCleanup(server.shutdown)
    return server

  def test_rejects_missing_and_invalid_state_and_accepts_valid_nonce(self):
    nonce = 'expected-nonce-abcdef123456'
    server = self._start_server(nonce)
    base_url = f'http://localhost:{server.server_port}/auth'

    # Missing state
    status, _ = _http_get(f'{base_url}?code=INERT_FORGED_CODE&provider=g')
    self.assertEqual(status, 403)
    self.assertEqual(server.query_params, {})

    # Wrong state
    status, _ = _http_get(f'{base_url}?code=INERT_FORGED_CODE&provider=g&state=wrong-nonce')
    self.assertEqual(status, 403)
    self.assertEqual(server.query_params, {})

    # Empty state
    status, _ = _http_get(f'{base_url}?code=INERT_FORGED_CODE&provider=g&state=')
    self.assertEqual(status, 403)
    self.assertEqual(server.query_params, {})

    # Duplicate state parameters
    status, _ = _http_get(f'{base_url}?code=INERT_FORGED_CODE&provider=g&state=wrong&state={nonce}')
    self.assertEqual(status, 403)
    self.assertEqual(server.query_params, {})

    # Non-ASCII state must not crash handler
    status, _ = _http_get(f'{base_url}?code=INERT_FORGED_CODE&provider=g&state=%C3%A9')
    self.assertEqual(status, 403)
    self.assertEqual(server.query_params, {})

    # Forged error callback without state must also be rejected
    status, _ = _http_get(f'{base_url}?error=access_denied')
    self.assertEqual(status, 403)
    self.assertEqual(server.query_params, {})

    # Legitimate callback with matching nonce still succeeds
    status, _ = _http_get(f'{base_url}?code=LEGIT_CODE&provider=g&state={nonce}')
    self.assertEqual(status, 200)
    self.assertEqual(server.query_params['code'], ['LEGIT_CODE'])
    self.assertEqual(server.query_params['provider'], ['g'])
    self.assertEqual(server.query_params['state'], [nonce])

  def test_accepts_full_expected_state(self):
    nonce = 'expected-nonce-full-state'
    server = self._start_server(nonce)
    full_state = f'service,localhost:{server.server_port},{nonce}'
    url = f'http://localhost:{server.server_port}/auth?' + urlencode({'code': 'LEGIT_CODE', 'provider': 'g', 'state': full_state})

    status, _ = _http_get(url)
    self.assertEqual(status, 200)
    self.assertEqual(server.query_params['code'], ['LEGIT_CODE'])
    self.assertEqual(server.query_params['state'], [full_state])

  def test_non_auth_path_returns_204(self):
    server = self._start_server('some-nonce')
    status, _ = _http_get(f'http://localhost:{server.server_port}/favicon.ico')
    self.assertEqual(status, 204)
    self.assertEqual(server.query_params, {})


class TestLoginCsrfProtection(unittest.TestCase):
  def test_unsolicited_callback_rejected_then_legitimate_callback_succeeds(self):
    statuses: list[tuple[str, int]] = []
    api_instances: list[mock.MagicMock] = []
    saved_tokens: list[str] = []
    threads: list[threading.Thread] = []

    def fake_comma_api(token=None):
      inst = mock.MagicMock()
      inst.token = token
      inst.post.return_value = {'access_token': 'LEGIT_JWT_TOKEN'}
      inst.get.return_value = {'email': 'user@example.com'}
      api_instances.append(inst)
      return inst

    def fake_popen(cmd, **kwargs):
      auth_url = cmd[1]
      state_param = parse_qs(urlsplit(auth_url).query)['state'][0]
      _, host_port, nonce = state_param.split(',', 2)
      port = int(host_port.split(':', 1)[1])

      def send_callbacks():
        # 1. Forged callback without state
        code, _ = _http_get(f'http://localhost:{port}/auth?code=INERT_FORGED_CODE&provider=g')
        statuses.append(('missing_state', code))

        # 2. Forged callback with wrong state
        code, _ = _http_get(f'http://localhost:{port}/auth?code=INERT_FORGED_CODE&provider=g&state=wrong-nonce')
        statuses.append(('wrong_state', code))

        # 3. Forged error callback without state must not abort login
        code, _ = _http_get(f'http://localhost:{port}/auth?error=access_denied')
        statuses.append(('forged_error', code))

        # 4. Legitimate callback with matching state nonce
        code, _ = _http_get(f'http://localhost:{port}/auth?code=LEGIT_CODE&provider=g&state={nonce}')
        statuses.append(('valid_state', code))

      t = threading.Thread(target=send_callbacks, daemon=True)
      threads.append(t)
      t.start()
      proc = mock.MagicMock()
      proc.poll.return_value = None
      return proc

    with (
      mock.patch.object(auth, 'CommaApi', side_effect=fake_comma_api),
      mock.patch.object(auth, 'set_token', side_effect=saved_tokens.append),
      mock.patch.object(auth.subprocess, 'Popen', side_effect=fake_popen),
    ):
      result = auth.login('google', timeout=5)

    for t in threads:
      t.join(timeout=2)

    self.assertEqual(result, {'success': True})
    self.assertEqual(statuses, [('missing_state', 403), ('wrong_state', 403), ('forged_error', 403), ('valid_state', 200)])
    self.assertEqual(saved_tokens, ['LEGIT_JWT_TOKEN'])
    self.assertEqual(len(api_instances), 2)
    api_instances[0].post.assert_called_once_with('v2/auth/', data={'code': ['LEGIT_CODE'], 'provider': ['g']}, timeout=30)
    api_instances[1].get.assert_called_once_with('v1/me', timeout=30)

  def test_forged_callback_only_does_not_exchange_or_save_token(self):
    statuses: list[int] = []
    api_mock = mock.MagicMock()
    set_token_mock = mock.MagicMock()
    threads: list[threading.Thread] = []

    def fake_popen(cmd, **kwargs):
      auth_url = cmd[1]
      state_param = parse_qs(urlsplit(auth_url).query)['state'][0]
      _, host_port, _ = state_param.split(',', 2)
      port = int(host_port.split(':', 1)[1])

      def send_forged():
        code, _ = _http_get(f'http://localhost:{port}/auth?code=INERT_FORGED_CODE&provider=g')
        statuses.append(code)

      t = threading.Thread(target=send_forged, daemon=True)
      threads.append(t)
      t.start()
      proc = mock.MagicMock()
      proc.poll.return_value = None
      return proc

    with (
      mock.patch.object(auth, 'CommaApi', api_mock),
      mock.patch.object(auth, 'set_token', set_token_mock),
      mock.patch.object(auth.subprocess, 'Popen', side_effect=fake_popen),
    ):
      result = auth.login('google', timeout=0.5)

    for t in threads:
      t.join(timeout=2)

    self.assertEqual(statuses, [403])
    self.assertTrue('error' in result)
    api_mock.assert_not_called()
    set_token_mock.assert_not_called()

  def test_login_revalidates_state_before_token_exchange(self):
    api_mock = mock.MagicMock()
    set_token_mock = mock.MagicMock()

    class TamperedServer(auth.ClientRedirectServer):
      def handle_request(self):
        with self.result_lock:
          self.query_params = {'code': ['INERT_FORGED_CODE'], 'provider': ['g'], 'state': ['wrong-nonce']}

    proc = mock.MagicMock()
    proc.poll.return_value = None

    with (
      mock.patch.object(auth, 'ClientRedirectServer', TamperedServer),
      mock.patch.object(auth, 'CommaApi', api_mock),
      mock.patch.object(auth, 'set_token', set_token_mock),
      mock.patch.object(auth.subprocess, 'Popen', return_value=proc),
    ):
      result = auth.login('google', timeout=2)

    self.assertEqual(result, {'error': 'Invalid sign-in response. Please try again.'})
    api_mock.assert_not_called()
    set_token_mock.assert_not_called()


if __name__ == '__main__':
  unittest.main()
