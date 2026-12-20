# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import importlib
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType('comfy_store_tests')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
store = importlib.import_module(package.__name__ + '.auth_store')


class AuthStoreTests(unittest.TestCase):
    def test_encoding_and_missing_or_corrupt_records(self):
        backend = Mock()
        service = store.AuthStore()
        with patch.object(service, 'backend', return_value=backend):
            backend.load.return_value = None
            self.assertIsNone(service.load())
            backend.load.return_value = 'refresh-中文'.encode()
            self.assertEqual(service.load(), 'refresh-中文')
            service.save('refresh-中文')
            backend.save.assert_called_once_with('refresh-中文'.encode())
            for value in (b'', b'\xff'):
                backend.load.return_value = value
                with self.assertRaises(ValueError):
                    service.load()
            service.delete()
            backend.delete.assert_called_once_with()

    @unittest.skipUnless(sys.platform in {'darwin', 'win32'}, 'requires a supported operating system')
    def test_native_vault_round_trip_across_independent_instances(self):
        # A unique service name isolates this test from all real account records.
        with patch.object(store, 'SERVICE', 'NexusComfy.Test.' + uuid4().hex):
            first, reopened = store.AuthStore(), store.AuthStore()
            self.assertIsNone(first.load())
            try:
                first.save('test-refresh-中文')
                self.assertEqual(reopened.load(), 'test-refresh-中文')
                reopened.save('rotated-test-refresh')
                self.assertEqual(first.load(), 'rotated-test-refresh')
                script = '''
import auth_store, sys
auth_store.SERVICE = sys.argv[1]
service = auth_store.AuthStore()
assert service.load() == 'rotated-test-refresh'
service.save('child-process-test-refresh')
'''
                result = subprocess.run([sys.executable, '-c', script, store.SERVICE], cwd=ROOT,
                                        capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual(first.load(), 'child-process-test-refresh')
            finally:
                reopened.delete()
            self.assertIsNone(first.load())
            reopened.delete()


if __name__ == '__main__':
    unittest.main()
