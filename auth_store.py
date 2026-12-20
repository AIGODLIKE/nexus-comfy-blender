# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

"""Store the OAuth refresh token in the current user's operating-system vault."""

from __future__ import annotations

import ctypes as c
import sys

SERVICE = 'NexusComfy.Account'
ACCOUNT = 'comfy-local-web@cloud.comfy.org'


class MacKeychain:
    def __init__(self):
        self.cf = c.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        self.security = c.CDLL('/System/Library/Frameworks/Security.framework/Security')
        signatures = {
            'CFStringCreateWithCString': (c.c_void_p, [c.c_void_p, c.c_char_p, c.c_uint32]),
            'CFDataCreate': (c.c_void_p, [c.c_void_p, c.c_void_p, c.c_long]),
            'CFDictionaryCreate': (c.c_void_p, [c.c_void_p, c.c_void_p, c.c_void_p, c.c_long, c.c_void_p, c.c_void_p]),
            'CFDataGetLength': (c.c_long, [c.c_void_p]),
            'CFDataGetBytePtr': (c.c_void_p, [c.c_void_p]),
            'CFGetTypeID': (c.c_ulong, [c.c_void_p]),
            'CFDataGetTypeID': (c.c_ulong, []),
            'CFRelease': (None, [c.c_void_p]),
        }
        for name, (result, arguments) in signatures.items():
            function = getattr(self.cf, name)
            function.restype, function.argtypes = result, arguments
        for name, arguments in {
            'SecItemCopyMatching': [c.c_void_p, c.POINTER(c.c_void_p)],
            'SecItemAdd': [c.c_void_p, c.c_void_p],
            'SecItemUpdate': [c.c_void_p, c.c_void_p],
            'SecItemDelete': [c.c_void_p],
        }.items():
            function = getattr(self.security, name)
            function.restype, function.argtypes = c.c_int32, arguments

    def constant(self, name):
        return c.c_void_p.in_dll(self.security, name).value

    def dictionary(self, values):
        pairs, owned = [], []
        try:
            for key, value in values.items():
                if isinstance(value, str):
                    value = self.cf.CFStringCreateWithCString(None, value.encode(), 0x08000100)
                    owned.append(value)
                elif isinstance(value, bytes):
                    value = self.cf.CFDataCreate(None, value, len(value))
                    owned.append(value)
                pairs.append((self.constant(key), value))
            keys, data = zip(*pairs)
            result = self.cf.CFDictionaryCreate(
                None, (c.c_void_p * len(keys))(*keys), (c.c_void_p * len(data))(*data), len(keys),
                c.addressof(c.c_char.in_dll(self.cf, 'kCFTypeDictionaryKeyCallBacks')),
                c.addressof(c.c_char.in_dll(self.cf, 'kCFTypeDictionaryValueCallBacks')),
            )
            if not result:
                raise ValueError('无法访问系统钥匙串。')
            return result
        finally:
            for value in owned:
                if value:
                    self.cf.CFRelease(value)

    def query(self):
        return {'kSecClass': self.constant('kSecClassGenericPassword'), 'kSecAttrService': SERVICE, 'kSecAttrAccount': ACCOUNT}

    @staticmethod
    def check(status):
        if status:
            raise ValueError('无法访问系统钥匙串，请允许 Blender 访问登录授权后重试。')

    def load(self):
        query = self.dictionary({**self.query(), 'kSecReturnData': c.c_void_p.in_dll(self.cf, 'kCFBooleanTrue').value})
        result = c.c_void_p()
        try:
            status = self.security.SecItemCopyMatching(query, c.byref(result))
            if status == -25300:  # errSecItemNotFound
                return None
            self.check(status)
            if not result.value or self.cf.CFGetTypeID(result) != self.cf.CFDataGetTypeID():
                raise ValueError('系统保存的登录授权格式无效，请重新登录。')
            return c.string_at(self.cf.CFDataGetBytePtr(result), self.cf.CFDataGetLength(result))
        finally:
            self.cf.CFRelease(query)
            if result.value:
                self.cf.CFRelease(result)

    def save(self, value):
        query, update = self.dictionary(self.query()), self.dictionary({'kSecValueData': value})
        try:
            status = self.security.SecItemUpdate(query, update)
            if status == -25300:
                addition = self.dictionary({**self.query(), 'kSecValueData': value})
                try:
                    status = self.security.SecItemAdd(addition, None)
                finally:
                    self.cf.CFRelease(addition)
            self.check(status)
        finally:
            self.cf.CFRelease(query)
            self.cf.CFRelease(update)

    def delete(self):
        query = self.dictionary(self.query())
        try:
            status = self.security.SecItemDelete(query)
            if status != -25300:
                self.check(status)
        finally:
            self.cf.CFRelease(query)


class WindowsCredentials:
    def __init__(self):
        from ctypes import wintypes as w

        class Credential(c.Structure):
            _fields_ = [
                ('Flags', w.DWORD), ('Type', w.DWORD), ('TargetName', w.LPWSTR), ('Comment', w.LPWSTR),
                ('LastWritten', w.FILETIME), ('CredentialBlobSize', w.DWORD), ('CredentialBlob', c.c_void_p),
                ('Persist', w.DWORD), ('AttributeCount', w.DWORD), ('Attributes', c.c_void_p),
                ('TargetAlias', w.LPWSTR), ('UserName', w.LPWSTR),
            ]

        self.Credential = Credential
        self.api = c.WinDLL('Advapi32', use_last_error=True)
        for name, arguments in {
            'CredReadW': [w.LPCWSTR, w.DWORD, w.DWORD, c.POINTER(c.POINTER(Credential))],
            'CredWriteW': [c.POINTER(Credential), w.DWORD],
            'CredDeleteW': [w.LPCWSTR, w.DWORD, w.DWORD],
            'CredFree': [c.c_void_p],
        }.items():
            function = getattr(self.api, name)
            function.restype = None if name == 'CredFree' else w.BOOL
            function.argtypes = arguments

    @staticmethod
    def check(result):
        if not result:
            raise ValueError('无法访问 Windows 凭据管理器，请检查当前系统账号的凭据访问权限。')

    def load(self):
        pointer = c.POINTER(self.Credential)()
        result = self.api.CredReadW(SERVICE, 1, 0, c.byref(pointer))
        if not result and c.get_last_error() == 1168:  # ERROR_NOT_FOUND
            return None
        self.check(result)
        try:
            return c.string_at(pointer.contents.CredentialBlob, pointer.contents.CredentialBlobSize)
        finally:
            self.api.CredFree(pointer)

    def save(self, value):
        if len(value) > 2560:  # CRED_MAX_CREDENTIAL_BLOB_SIZE
            raise ValueError('登录授权超出 Windows 凭据管理器的容量限制。')
        buffer = c.create_string_buffer(value)
        credential = self.Credential(Type=1, TargetName=SERVICE, CredentialBlobSize=len(value),
                                     CredentialBlob=c.cast(buffer, c.c_void_p), Persist=2, UserName=ACCOUNT)
        self.check(self.api.CredWriteW(c.byref(credential), 0))

    def delete(self):
        result = self.api.CredDeleteW(SERVICE, 1, 0)
        if not result and c.get_last_error() == 1168:
            return
        self.check(result)


class AuthStore:
    def backend(self):
        try:
            if sys.platform == 'darwin':
                return MacKeychain()
            if sys.platform == 'win32':
                return WindowsCredentials()
        except OSError:
            raise ValueError('无法加载系统凭据服务，请检查系统安全设置。') from None
        raise ValueError('当前系统不支持安全保存登录授权。')

    def load(self):
        value = self.backend().load()
        if value is None:
            return None
        try:
            token = value.decode('utf-8')
        except UnicodeError:
            raise ValueError('系统保存的登录授权格式无效，请重新登录。') from None
        if not token:
            raise ValueError('系统保存的登录授权为空，请重新登录。')
        return token

    def save(self, token):
        self.backend().save(token.encode('utf-8'))

    def delete(self):
        self.backend().delete()
