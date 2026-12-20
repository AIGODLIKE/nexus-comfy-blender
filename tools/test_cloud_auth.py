# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import base64
import gzip
import hashlib
import importlib
import io
import json
import subprocess
import sys
import types
import unittest
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType('comfy_auth_tests')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
auth = importlib.import_module(package.__name__ + '.cloud_auth')


def issued(refresh='refresh-1'):
    payload = base64.urlsafe_b64encode(json.dumps({
        'sub': 'account-1', 'email': 'user@example.test', 'workspace_id': 'workspace-1',
    }).encode()).rstrip(b'=').decode()
    return {'access_token': f'header.{payload}.signature', 'refresh_token': refresh, 'expires_in': 3600, 'token_type': 'Bearer'}


class CloudAuthTests(unittest.TestCase):
    def test_waiting_for_authorization_does_not_block_process_exit(self):
        script = '''
import importlib, sys, types
from pathlib import Path
from threading import Event
package = types.ModuleType('auth_exit_test')
package.__path__ = [str(Path.cwd())]
sys.modules[package.__name__] = package
auth = importlib.import_module(package.__name__ + '.cloud_auth')
opened = Event()
service = auth.CloudAuth(open_browser=lambda url: opened.set() or True)
service.start()
assert opened.wait(2)
'''
        result = subprocess.run([sys.executable, '-c', script], cwd=ROOT, capture_output=True, timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def setUp(self):
        self.url_ready = Event()
        self.url = ''
        self.request = self.enterContext(patch.object(auth, 'cloud_request', side_effect=self.reply))
        self.store = Mock()
        self.store.load.return_value = None
        self.service = auth.CloudAuth(open_browser=self.open_browser, store=self.store)
        self.addCleanup(self.close_service)

    def close_service(self):
        self.service.close()
        if self.service.worker is not None:
            self.service.worker.join(timeout=3)
            self.assertFalse(self.service.worker.is_alive())

    def open_browser(self, url):
        self.url = url
        self.url_ready.set()
        return True

    def reply(self, path, body=None, **kwargs):
        return {'email': 'user@example.test'} if path == '/api/user' else issued()

    def start(self):
        self.service.start()
        self.assertTrue(self.url_ready.wait(2))
        params = parse_qs(urlsplit(self.url).query)
        return params, params['redirect_uri'][0]

    def settle(self):
        self.assertIsNotNone(self.service.worker)
        self.service.worker.join(timeout=3)
        self.assertFalse(self.service.worker.is_alive())
        return self.service.snapshot()

    def callback(self, uri, params):
        with urlopen(uri + '?' + urlencode(params), timeout=2) as response:
            return response.read().decode()

    def test_local_client_pkce_callback_and_verified_account(self):
        params, redirect = self.start()
        self.assertEqual(params['client_id'], ['comfy-local-web'])
        self.assertEqual(urlsplit(redirect).path, '/')
        self.assertEqual(params['resource'], [auth.ORIGIN + '/api'])
        self.assertEqual(params['code_challenge_method'], ['S256'])
        self.assertEqual(set(params['scope'][0].split()), {'comfy-cloud:user:read', 'comfy-cloud:billing:read', 'comfy-cloud:jobs:read', 'comfy-cloud:jobs:write', 'comfy-cloud:assets:read', 'comfy-cloud:files:read', 'comfy-cloud:assets:write', 'comfy-cloud:files:write', 'comfy-cloud:workflows:read', 'comfy-cloud:workflows:write', 'comfy-cloud:settings:read', 'comfy-cloud:settings:write', 'comfy-cloud:agent:write'})
        with self.assertRaises(HTTPError) as invalid:
            self.callback(redirect, {'code': 'wrong', 'state': 'wrong'})
        self.assertEqual(invalid.exception.code, 400)
        body = self.callback(redirect, {'code': 'one-time-code', 'state': params['state'][0]})
        self.assertNotIn('one-time-code', body)
        snap = self.settle()
        self.assertEqual(snap['state']['userId'], 'account-1')
        self.assertEqual(snap['stage'], 'signed_in')
        self.assertNotIn('token', snap)
        exchange = self.request.call_args_list[0]
        verifier = exchange.args[1]['code_verifier']
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        self.assertEqual(challenge, params['code_challenge'][0])
        self.assertEqual(exchange.args[1]['redirect_uri'], redirect)
        self.request.assert_any_call('/api/user', token=issued()['access_token'])
        self.assertIsNone(self.service.token('other-workspace')['token'])
        self.assertEqual(self.service.token('workspace-1')['token'], issued()['access_token'])
        self.service.sign_out()
        self.assertEqual(self.service.snapshot()['state'], {'status': 'signed_out'})

    def test_preserves_real_scope_refusal_instead_of_claiming_user_cancelled(self):
        params, redirect = self.start()
        self.callback(redirect, {
            'state': params['state'][0], 'error': 'invalid_scope',
            'error_description': 'requested scope exceeds client/resource grant',
        })
        snap = self.settle()
        self.assertIn('invalid_scope', snap['message'])
        self.assertIn('client/resource grant', snap['message'])
        self.assertNotIn('你已取消', snap['message'])
        self.assertEqual(snap['state']['status'], 'signed_out')
        self.request.assert_not_called()

    def test_reopened_page_can_join_an_existing_login(self):
        params, redirect = self.start()
        original_url = self.url

        self.service.start()
        self.callback(redirect, {'state': params['state'][0], 'code': 'code'})

        self.assertEqual(self.settle()['state']['status'], 'signed_in')
        self.assertEqual(self.url, original_url)

    def test_account_is_not_signed_in_when_server_verification_fails(self):
        def reply(path, body=None, **kwargs):
            if path == '/api/user':
                raise ValueError('账号验证失败（HTTP 401）。')
            return issued()
        self.request.side_effect = reply
        params, redirect = self.start()
        self.callback(redirect, {'state': params['state'][0], 'code': 'code'})
        snap = self.settle()
        self.assertEqual(snap['state']['status'], 'signed_out')
        self.assertIn('401', snap['message'])
        self.assertEqual(self.service.access, '')
        self.store.save.assert_not_called()

    def test_cancelled_exchange_cannot_restore_the_account(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def reply(path, body=None, **kwargs):
            entered.set()
            release.wait(2)
            return issued()
        self.request.side_effect = reply
        params, redirect = self.start()
        self.callback(redirect, {'state': params['state'][0], 'code': 'code'})
        self.assertTrue(entered.wait(2))
        self.service.sign_out()
        release.set()
        self.assertEqual(self.settle()['state']['status'], 'signed_out')
        self.assertEqual(self.service.access, '')
        self.assertEqual(self.request.call_count, 1)

    def test_refresh_rotates_once_and_failure_ends_the_session(self):
        self.service.state, self.service.access, self.service.refresh, _ = auth.credentials(issued())
        self.store.load.return_value = 'refresh-1'
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def reply(path, body=None, **kwargs):
            if path == '/api/user':
                return {}
            entered.set()
            release.wait(2)
            return issued('refresh-2')
        self.request.side_effect = reply
        self.service.expires = 0
        self.assertIsNone(self.service.token('workspace-1')['token'])
        self.assertTrue(entered.wait(2))
        self.assertIsNone(self.service.token('workspace-1')['token'])
        release.set()
        self.assertEqual(self.settle()['state']['status'], 'signed_in')
        self.assertEqual(self.service.refresh, 'refresh-2')
        self.assertEqual(self.request.call_count, 2)
        self.service.expires = 0
        self.request.side_effect = ValueError('invalid_grant')
        self.service.token('workspace-1')
        self.assertEqual(self.settle()['state']['status'], 'signed_out')
        self.assertIsNone(self.service.token('workspace-1')['token'])
        self.assertEqual(self.request.call_count, 3)

    def test_network_policy_and_closed_service_reject_login(self):
        self.service.allowed = lambda: False
        with self.assertRaises(ValueError):
            self.service.start()
        self.service.allowed = lambda: True
        self.service.close()
        with self.assertRaises(ValueError):
            self.service.start()
        self.assertFalse(self.url_ready.is_set())

    def test_browser_launch_failure_can_be_retried(self):
        self.service.open_browser = lambda url: False
        self.service.start()
        snap = self.settle()
        self.assertFalse(snap['pending'])
        self.assertIn('无法打开系统浏览器', snap['message'])
        self.request.assert_not_called()

        self.service.open_browser = self.open_browser
        params, redirect = self.start()
        self.callback(redirect, {'state': params['state'][0], 'code': 'code'})
        self.assertEqual(self.settle()['state']['status'], 'signed_in')

    def test_disabling_network_during_exchange_stops_account_verification(self):
        def reply(path, body=None, **kwargs):
            self.service.allowed = lambda: False
            return issued()
        self.request.side_effect = reply
        params, redirect = self.start()
        self.callback(redirect, {'state': params['state'][0], 'code': 'code'})

        self.assertEqual(self.settle()['state']['status'], 'signed_out')
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(self.service.access, '')

    def test_login_saves_refresh_token_and_close_preserves_it(self):
        params, redirect = self.start()
        self.callback(redirect, {'state': params['state'][0], 'code': 'code'})
        self.assertEqual(self.settle()['state']['status'], 'signed_in')
        self.store.save.assert_called_once_with('refresh-1')
        self.service.close()
        self.store.delete.assert_not_called()
        self.assertEqual(self.service.access, '')

    def test_restore_rotates_saved_token_without_opening_browser(self):
        self.store.load.return_value = 'saved-refresh'
        self.service.restore()
        self.assertEqual(self.settle()['state']['status'], 'signed_in')
        self.assertFalse(self.url_ready.is_set())
        self.assertEqual(self.request.call_args_list[0].args[1]['refresh_token'], 'saved-refresh')
        self.store.save.assert_called_once_with('refresh-1')
        self.service.sign_out()
        self.store.delete.assert_called_once_with()
        self.assertEqual(self.service.snapshot()['state']['status'], 'signed_out')

    def test_empty_vault_does_not_open_browser_or_call_network(self):
        self.service.restore()
        snap = self.settle()
        self.assertFalse(snap['pending'])
        self.assertEqual(snap['stage'], 'idle')
        self.assertEqual(snap['message'], '')
        self.request.assert_not_called()
        self.assertFalse(self.url_ready.is_set())

    def test_transient_restore_failure_preserves_authorization_and_can_retry(self):
        self.store.load.return_value = 'saved-refresh'
        self.request.side_effect = OSError('offline')
        self.service.restore()
        self.assertEqual(self.settle()['state']['status'], 'signed_out')
        self.store.delete.assert_not_called()
        self.request.side_effect = self.reply
        self.service.restore()
        self.assertEqual(self.settle()['state']['status'], 'signed_in')

    def test_expired_authorization_is_removed_only_on_confirmed_invalid_grant(self):
        self.store.load.return_value = 'expired-refresh'
        self.request.side_effect = auth.OAuthError('invalid_grant')
        self.service.restore()
        snap = self.settle()
        self.assertEqual(snap['state']['status'], 'signed_out')
        self.assertIn('invalid_grant', snap['message'])
        self.store.delete.assert_called_once_with()

    def test_rotated_token_survives_temporary_account_verification_failure(self):
        self.store.load.return_value = 'saved-refresh'
        self.request.side_effect = [issued('rotated-refresh'), OSError('offline')]
        self.service.restore()
        self.assertEqual(self.settle()['state']['status'], 'signed_out')
        self.store.save.assert_called_once_with('rotated-refresh')
        self.store.delete.assert_not_called()

    def test_cancellation_prevents_pending_restoration_from_saving_authorization(self):
        self.store.load.return_value = 'saved-refresh'
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def reply(path, body=None, **kwargs):
            entered.set()
            release.wait(2)
            return issued()
        self.request.side_effect = reply
        self.service.restore()
        self.assertTrue(entered.wait(2))
        self.service.sign_out()
        release.set()
        self.assertEqual(self.settle()['state']['status'], 'signed_out')
        self.store.save.assert_not_called()
        self.store.delete.assert_called_once_with()

    def test_storage_failure_is_reported_without_publishing_a_signed_in_account(self):
        self.store.load.return_value = 'saved-refresh'
        self.store.save.side_effect = ValueError('无法访问系统钥匙串')
        self.service.restore()
        snap = self.settle()
        self.assertEqual(snap['state']['status'], 'signed_out')
        self.assertIn('系统钥匙串', snap['message'])
        self.assertEqual(self.service.access, '')
        self.store.delete.assert_not_called()

    def test_failed_vault_deletion_does_not_claim_successful_sign_out(self):
        self.service.state, self.service.access, self.service.refresh, _ = auth.credentials(issued())
        self.store.delete.side_effect = ValueError('无法访问系统钥匙串')
        with self.assertRaises(ValueError):
            self.service.sign_out()
        self.assertEqual(self.service.snapshot()['state']['status'], 'signed_in')

    def test_cancel_preserves_saved_authorization(self):
        self.service.cancel()
        self.store.delete.assert_not_called()
        self.assertEqual(self.service.snapshot()['state']['status'], 'signed_out')

    def test_sign_out_removes_a_token_even_when_a_rotated_save_is_in_progress(self):
        saved = {'value': 'saved-refresh'}
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        self.store.load.side_effect = lambda: saved['value']
        def save(value):
            entered.set()
            release.wait(2)
            saved['value'] = value
        self.store.save.side_effect = save
        self.store.delete.side_effect = lambda: saved.update(value=None)
        self.service.restore()
        self.assertTrue(entered.wait(2))
        logout = Thread(target=self.service.sign_out)
        logout.start()
        self.assertTrue(self.service.cancelled.wait(2))
        release.set()
        logout.join(timeout=3)
        self.assertFalse(logout.is_alive())
        self.assertEqual(self.settle()['state']['status'], 'signed_out')
        self.assertIsNone(saved['value'])

    def test_close_during_refresh_preserves_the_rotated_authorization(self):
        self.check_interrupted_refresh(self.service.close)

    def test_cancel_during_refresh_preserves_the_rotated_authorization(self):
        self.check_interrupted_refresh(self.service.cancel)

    def check_interrupted_refresh(self, interrupt):
        self.store.load.return_value = 'saved-refresh'
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def reply(path, body=None, **kwargs):
            entered.set()
            release.wait(2)
            return issued('rotated-refresh')
        self.request.side_effect = reply
        self.service.restore()
        self.assertTrue(entered.wait(2))
        interrupt()
        release.set()
        self.assertEqual(self.settle()['state']['status'], 'signed_out')
        self.store.save.assert_called_once_with('rotated-refresh')
        self.store.delete.assert_not_called()

    def test_failed_new_authorization_does_not_delete_a_previous_saved_account(self):
        self.store.load.return_value = 'previous-account-refresh'
        self.request.side_effect = auth.OAuthError('invalid_grant')
        params, redirect = self.start()
        self.callback(redirect, {'state': params['state'][0], 'code': 'expired-code'})
        snap = self.settle()
        self.assertIn('invalid_grant', snap['message'])
        self.store.delete.assert_not_called()

    def test_refused_scope_upgrade_keeps_the_current_valid_account_and_vault(self):
        self.service.state, self.service.access, self.service.refresh, self.service.expires = auth.credentials(issued('current-refresh'))
        self.store.reset_mock()
        with patch.object(self.service, '_login', side_effect=auth.OAuthError('access_denied')):
            self.service.start()
            state = self.settle()
        self.assertEqual(state['state']['status'], 'signed_in')
        self.assertEqual(self.service.refresh, 'current-refresh')
        self.store.save.assert_not_called()
        self.store.delete.assert_not_called()

    def test_cancelled_upgrade_cannot_replace_the_current_account_refresh_token(self):
        self.service.state, self.service.access, self.service.refresh, self.service.expires = auth.credentials(issued('current-refresh'))
        self.store.reset_mock()
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def profile(path, body=None, **kwargs):
            if path == '/api/user':
                entered.set()
                release.wait(2)
                return {'email': 'other@example.test'}
            return issued('replacement-refresh')
        self.request.side_effect = profile
        with patch.object(self.service, '_login', return_value=issued('replacement-refresh')):
            self.service.start()
            self.assertTrue(entered.wait(2))
            self.service.cancel()
            release.set()
            self.assertEqual(self.settle()['state']['status'], 'signed_in')
        self.store.save.assert_not_called()
        self.assertEqual(self.service.refresh, 'current-refresh')

    def test_old_refresh_cannot_overwrite_a_new_login(self):
        self.store.load.return_value = 'saved-refresh'
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def reply(path, body=None, **kwargs):
            if path == '/api/user':
                return {}
            if body['grant_type'] == 'refresh_token':
                entered.set()
                release.wait(2)
                return issued('old-refresh')
            return issued('new-login-refresh')
        self.request.side_effect = reply
        self.service.restore()
        self.assertTrue(entered.wait(2))
        old_worker = self.service.worker
        self.service.cancel()
        params, redirect = self.start()
        self.callback(redirect, {'state': params['state'][0], 'code': 'new-code'})
        self.assertEqual(self.settle()['state']['status'], 'signed_in')
        release.set()
        old_worker.join(timeout=3)
        self.assertFalse(old_worker.is_alive())
        self.store.save.assert_called_once_with('new-login-refresh')

    def test_cancelled_renewal_never_reuses_the_rotated_refresh_token(self):
        self.service.state, self.service.access, self.service.refresh, self.service.expires = auth.credentials(issued())
        saved = {'value': 'refresh-1'}
        self.store.load.side_effect = lambda: saved['value']
        self.store.save.side_effect = lambda value: saved.update(value=value)
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        tokens = []
        def reply(path, body=None, **kwargs):
            if path == '/api/user':
                return {}
            tokens.append(body['refresh_token'])
            if len(tokens) == 1:
                entered.set()
                release.wait(2)
            return issued('refresh-' + str(len(tokens) + 1))
        self.request.side_effect = reply
        self.service.expires = auth.time() + 30
        self.service.access_token()
        self.assertTrue(entered.wait(2))
        self.service.cancel()
        release.set()
        self.settle()
        self.service.access_token()
        self.settle()
        self.assertEqual(tokens, ['refresh-1', 'refresh-2'])

    def test_temporary_renewal_failure_preserves_identity_and_retries_without_browser(self):
        self.service.state, self.service.access, self.service.refresh, self.service.expires = auth.credentials(issued())
        self.store.load.return_value = 'refresh-1'
        self.service.expires = auth.time() - 1
        self.request.side_effect = OSError('offline')
        self.service.access_token()
        state = self.settle()
        self.assertEqual(state['state']['status'], 'signed_in')
        self.store.delete.assert_not_called()
        self.assertIsNone(self.service.access_token())
        self.assertEqual(self.request.call_count, 1)
        self.request.side_effect = self.reply
        with patch.object(auth, 'monotonic', return_value=auth.monotonic() + 61):
            self.service.access_token()
            self.assertEqual(self.settle()['state']['status'], 'signed_in')
        self.assertFalse(self.url_ready.is_set())
        self.assertEqual(self.service.access_token(), issued()['access_token'])

    def test_duplicate_blank_callback_parameters_are_rejected(self):
        params, redirect = self.start()
        with self.assertRaises(HTTPError) as failure:
            self.callback(redirect, [('state', params['state'][0]), ('state', ''), ('code', 'code')])
        self.assertEqual(failure.exception.code, 400)
        self.request.assert_not_called()
        self.callback(redirect, {'state': params['state'][0], 'code': 'code'})
        self.assertEqual(self.settle()['state']['status'], 'signed_in')

    def test_cancelled_restore_is_serialized_before_the_next_restore_reads_the_vault(self):
        saved = {'value': 'refresh-1'}
        self.store.load.side_effect = lambda: saved['value']
        self.store.save.side_effect = lambda value: saved.update(value=value)
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        tokens = []
        def reply(path, body=None, **kwargs):
            if path == '/api/user':
                return {}
            tokens.append(body['refresh_token'])
            if len(tokens) == 1:
                entered.set()
                release.wait(2)
            return issued('refresh-' + str(len(tokens) + 1))
        self.request.side_effect = reply
        self.service.restore()
        self.assertTrue(entered.wait(2))
        first = self.service.worker
        self.service.cancel()
        self.service.restore()
        release.set()
        self.assertEqual(self.settle()['state']['status'], 'signed_in')
        first.join(timeout=2)
        self.assertEqual(tokens, ['refresh-1', 'refresh-2'])

    def test_retired_service_cannot_replace_a_new_services_login(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        self.store.load.return_value = 'saved-refresh'
        def reply(path, body=None, **kwargs):
            if path == '/api/user':
                return {}
            entered.set()
            release.wait(2)
            return issued('retired-refresh')
        self.request.side_effect = reply
        self.service.restore()
        self.assertTrue(entered.wait(2))
        self.service.close()
        replacement = auth.CloudAuth(store=self.store)
        self.addCleanup(replacement.close)
        with patch.object(replacement, '_login', return_value=issued('new-refresh')):
            replacement.start()
            replacement.worker.join(timeout=2)
            self.assertEqual(replacement.snapshot()['state']['status'], 'signed_in')
        release.set()
        self.settle()
        self.store.save.assert_called_once_with('new-refresh')

    def test_disabling_online_access_during_renewal_preserves_refresh_token(self):
        self.service.state, self.service.access, self.service.refresh, self.service.expires = auth.credentials(issued())
        online = True
        self.service.allowed = lambda: online
        def load_then_offline():
            nonlocal online
            online = False
            return 'valid-refresh'
        self.store.load.side_effect = load_then_offline
        self.service.expires = auth.time() - 1
        self.service.access_token()
        state = self.settle()
        self.store.delete.assert_not_called()
        self.assertIn('禁止联网', state['message'])

    def test_initial_login_saves_credentials_without_holding_service_lock(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def slow_save(value):
            entered.set()
            release.wait(2)
        self.store.save.side_effect = slow_save
        params, redirect = self.start()
        self.callback(redirect, {'state': params['state'][0], 'code': 'code'})
        self.assertTrue(entered.wait(2))
        # Must not deadlock while the vault save is blocked (e.g., macOS Keychain prompt).
        self.assertTrue(self.service.snapshot()['pending'])
        self.service.cancel()
        release.set()
        self.settle()
        self.store.delete.assert_called_once_with()
        self.assertEqual(self.service.snapshot()['state']['status'], 'signed_out')



class CloudRequestTests(unittest.TestCase):
    def test_api_rejection_is_not_misreported_as_an_oauth_protocol_error(self):
        error = HTTPError(auth.ORIGIN + '/api/object_info', 401, 'Unauthorized', {}, io.BytesIO(b'{"error":"Unauthorized"}'))
        opener = Mock()
        opener.open.side_effect = error
        with patch.object(auth, 'build_opener', return_value=opener), self.assertRaises(auth.CloudRequestError) as raised:
            auth.cloud_request('/api/object_info', token='private-key', api_key=True)
        self.assertIn('已失效', str(raised.exception))

    def test_authorization_errors_never_echo_the_submitted_credentials(self):
        error = HTTPError(auth.ORIGIN + '/oauth/token', 400, 'Bad Request', {}, io.BytesIO(b'{"error":"invalid_grant","error_description":"Rejected private-refresh and private-access"}'))
        opener = Mock()
        opener.open.side_effect = error
        with patch.object(auth, 'build_opener', return_value=opener), self.assertRaises(auth.OAuthError) as raised:
            auth.cloud_request('/oauth/token', {'refresh_token': 'private-refresh'}, token='private-access')
        self.assertNotIn('private-refresh', str(raised.exception))
        self.assertNotIn('private-access', str(raised.exception))

    def test_compressed_node_response_is_decoded(self):
        response = io.BytesIO(gzip.compress(b'{"Node":{"name":"Node"}}'))
        response.headers = {'Content-Encoding': 'gzip'}
        opener = Mock()
        opener.open.return_value = response
        with patch.object(auth, 'build_opener', return_value=opener):
            self.assertEqual(auth.cloud_request('/api/object_info', token='test-token', compressed=True), {'Node': {'name': 'Node'}})
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header('Accept-encoding'), 'gzip')

    def test_compressed_oauth_refusal_keeps_its_error_code(self):
        error = HTTPError(auth.ORIGIN + '/oauth/token', 400, 'Bad Request',
                          {'Content-Encoding': 'gzip'}, io.BytesIO(gzip.compress(b'{"error":"invalid_grant"}')))
        opener = Mock()
        opener.open.side_effect = error
        with patch.object(auth, 'build_opener', return_value=opener), self.assertRaises(auth.OAuthError) as raised:
            auth.cloud_request('/oauth/token')
        self.assertEqual(raised.exception.code, 'invalid_grant')

    def test_truncated_compressed_response_is_an_actionable_failure(self):
        response = io.BytesIO(gzip.compress(b'{"Node":{"name":"Node"}}')[:-6])
        response.headers = {'Content-Encoding': 'gzip'}
        with self.assertRaisesRegex(ValueError, '响应不完整'):
            auth.read_cloud_json(response)

    def test_corrupt_deflate_response_is_an_actionable_failure(self):
        header = gzip.compress(b'{}')[:10]
        response = io.BytesIO(header + b'\x07' * 16)
        response.headers = {'Content-Encoding': 'gzip'}
        with self.assertRaisesRegex(ValueError, '已损坏'):
            auth.read_cloud_json(response)


if __name__ == '__main__':
    unittest.main()
