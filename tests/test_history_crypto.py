"""Account encryption tests use only synthetic index records."""
import ctypes as ct
import secrets
import sys
from types import SimpleNamespace

import pytest

from local_redactor import history_crypto as hc
from local_redactor.errors import RedactorError


RECORD = '虚构事项·青柠协议共 8 份'.encode() + b'\x00test'
CONTEXT = b'project\x00file-1'


@pytest.fixture(autouse=True)
def isolate_cache(monkeypatch):
    monkeypatch.setattr(hc, '_key', None)
    monkeypatch.setattr(hc, '_denied', False)


@pytest.fixture
def native_account(monkeypatch):
    if sys.platform == 'win32':
        yield
        return
    if sys.platform != 'darwin':
        pytest.skip('Native account protection requires Windows or macOS')
    # Never read or replace the application's actual login keychain item.
    service = b'Zhundian.OfflineTest.' + secrets.token_hex(16).encode('ascii')
    monkeypatch.setattr(hc, '_SERVICE', service)
    assert hc._read_keychain(False) is None
    try:
        yield
    finally:
        lib = hc._security()
        item = ct.c_void_p()
        found = lib.SecKeychainFindGenericPassword(
            None, len(service), service, len(hc._ACCOUNT), hc._ACCOUNT, None, None, ct.byref(item))
        if not found:
            lib.SecKeychainItemDelete.argtypes = [ct.c_void_p]
            lib.SecKeychainItemDelete.restype = ct.c_int32
            core = ct.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
            core.CFRelease.argtypes = [ct.c_void_p]
            core.CFRelease.restype = None
            try:
                assert lib.SecKeychainItemDelete(item) == 0
            finally:
                core.CFRelease(item)


def check_cycle():
    first = hc.protect(RECORD, CONTEXT)
    second = hc.protect(RECORD, CONTEXT)
    assert first != second and RECORD not in first and RECORD not in second
    hc._key = None
    assert hc.unprotect(first, CONTEXT) == hc.unprotect(second, CONTEXT) == RECORD
    for damaged, context in [
        (first, b'project\x00file-2'), (first[:-1], CONTEXT),
        (first[:-1] + bytes([first[-1] ^ 1]), CONTEXT), (b'', CONTEXT),
    ]:
        with pytest.raises(RedactorError) as exc:
            hc.unprotect(damaged, context)
        assert exc.value.code == 'history_protection'


def test_native_account_roundtrip_and_rejection(native_account):
    check_cycle()


def test_mac_envelope_uses_distinct_nonces_and_reuses_key(monkeypatch):
    key = secrets.token_bytes(32)
    calls = []
    monkeypatch.setattr(hc, 'sys', SimpleNamespace(platform='darwin'))
    monkeypatch.setattr(hc, '_read_keychain', lambda create: calls.append(create) or key)
    check_cycle()
    assert calls == [True, False]


def test_missing_item_on_read_does_not_create_or_replace_key(monkeypatch):
    calls = []
    key = secrets.token_bytes(32)
    monkeypatch.setattr(hc, 'sys', SimpleNamespace(platform='darwin'))
    def read(create):
        calls.append(create)
        return key if create else None
    monkeypatch.setattr(hc, '_read_keychain', read)
    with pytest.raises(RedactorError):
        hc.unprotect(bytes(40), CONTEXT)
    data = hc.protect(RECORD, CONTEXT)
    assert hc.unprotect(data, CONTEXT) == RECORD
    assert calls == [False, True]


def test_keychain_race_uses_winning_key(monkeypatch):
    key = secrets.token_bytes(32)
    data = ct.create_string_buffer(key)
    class Security:
        calls = 0
        freed = False

        def SecKeychainFindGenericPassword(self, *args):
            self.calls += 1
            if self.calls == 1:
                return hc._NOT_FOUND
            ct.cast(args[5], ct.POINTER(ct.c_uint32))[0] = len(key)
            ct.cast(args[6], ct.POINTER(ct.c_void_p))[0] = ct.addressof(data)
            return 0

        def SecKeychainAddGenericPassword(self, *args):
            return hc._DUPLICATE

        def SecKeychainItemFreeContent(self, attrs, pointer):
            self.freed = True

    lib = Security()
    monkeypatch.setattr(hc, '_security', lambda: lib)
    assert hc._read_keychain(True) == key
    assert lib.freed and lib.calls == 2


@pytest.mark.parametrize('platform', ['darwin', 'win32', 'unsupported'])
def test_native_failure_never_returns_plaintext_or_leaks_underlying_error(monkeypatch, platform):
    calls = []
    def failure(*args):
        calls.append(True)
        raise OSError('synthetic-private-error')
    monkeypatch.setattr(hc, 'sys', SimpleNamespace(platform=platform))
    monkeypatch.setattr(hc, '_read_keychain', failure)
    monkeypatch.setattr(hc, '_dpapi', failure)
    for f in [hc.protect, hc.unprotect, hc.protect]:
        with pytest.raises(RedactorError) as exc:
            f(RECORD, CONTEXT)
        assert exc.value.code == 'history_protection'
        assert 'synthetic-private-error' not in str(exc.value)
        assert exc.value.__context__ is None
    if platform == 'darwin':
        assert len(calls) == 1
