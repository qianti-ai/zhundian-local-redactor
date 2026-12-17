"""Current-user protection for the optional local project listing only."""
import ctypes as ct
import secrets
import sys
import threading

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .errors import RedactorError


_DOMAIN = b'Zhundian.LocalRedactor.history.v1\0'
_SERVICE = b'Zhundian.LocalRedactor.History'
_ACCOUNT = b'index-key-v1'
_KEY_BYTES = 32
_NOT_FOUND = -25300
_DUPLICATE = -25299
_lock = threading.Lock()
_key = None
_denied = False


class _Blob(ct.Structure):
    _fields_ = [('size', ct.c_uint32), ('data', ct.c_void_p)]


def _dpapi(data, entropy, decrypt):
    # Use CurrentUser and CRYPTPROTECT_UI_FORBIDDEN. No machine-wide access.
    crypt = ct.windll.crypt32
    call = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    blob = ct.POINTER(_Blob)
    call.argtypes = [blob, ct.c_void_p, blob, ct.c_void_p, ct.c_void_p, ct.c_uint32, blob]
    call.restype = ct.c_int
    release = ct.windll.kernel32.LocalFree
    release.argtypes = [ct.c_void_p]
    release.restype = ct.c_void_p
    src = _Blob(len(data), ct.cast(ct.c_char_p(data), ct.c_void_p))
    salt = _Blob(len(entropy), ct.cast(ct.c_char_p(entropy), ct.c_void_p))
    out = _Blob()
    if not call(ct.byref(src), None, ct.byref(salt), None, None, 1, ct.byref(out)):
        raise OSError
    try:
        return ct.string_at(out.data, out.size)
    finally:
        if out.data:
            if decrypt:
                ct.memset(out.data, 0, out.size)
            release(out.data)


def _security():
    # File-based login keychain works for an ad-hoc signed macOS application.
    lib = ct.CDLL('/System/Library/Frameworks/Security.framework/Security')
    args = [ct.c_void_p, ct.c_uint32, ct.c_char_p, ct.c_uint32, ct.c_char_p]
    lib.SecKeychainFindGenericPassword.argtypes = args + [
        ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_void_p), ct.POINTER(ct.c_void_p)]
    lib.SecKeychainAddGenericPassword.argtypes = args + [
        ct.c_uint32, ct.c_void_p, ct.POINTER(ct.c_void_p)]
    lib.SecKeychainItemFreeContent.argtypes = [ct.c_void_p, ct.c_void_p]
    for call in (lib.SecKeychainFindGenericPassword, lib.SecKeychainAddGenericPassword,
                 lib.SecKeychainItemFreeContent):
        call.restype = ct.c_int32
    return lib


def _read_keychain(create):
    lib = _security()
    query = (None, len(_SERVICE), _SERVICE, len(_ACCOUNT), _ACCOUNT)
    size, data = ct.c_uint32(), ct.c_void_p()
    status = lib.SecKeychainFindGenericPassword(*query, ct.byref(size), ct.byref(data), None)
    if status == _NOT_FOUND:
        if not create:
            return None
        key = secrets.token_bytes(_KEY_BYTES)
        status = lib.SecKeychainAddGenericPassword(*query, len(key), key, None)
        if status == _DUPLICATE:
            # Another instance won the race. Only use its persisted key.
            return _read_keychain(False)
        if status:
            raise OSError
        return key
    if status:
        raise OSError
    try:
        if not data.value or size.value != _KEY_BYTES:
            raise ValueError
        return ct.string_at(data, size.value)
    finally:
        if data.value:
            lib.SecKeychainItemFreeContent(None, data)


def _mac_key(create):
    global _key, _denied
    # A denied access request should not prompt once per row or per save.
    with _lock:
        if _denied:
            raise OSError
        if _key is None:
            try:
                _key = _read_keychain(create)
            except Exception:
                _denied = True
                raise
            if _key is None:
                raise OSError
        return _key


def _crypt(data, context, decrypt):
    try:
        if not isinstance(data, bytes) or not isinstance(context, bytes):
            raise TypeError
        aad = _DOMAIN + context
        if sys.platform == 'win32':
            return _dpapi(data, aad, decrypt)
        if sys.platform == 'darwin':
            if decrypt:
                if len(data) < 12 + 16:
                    raise ValueError
                return AESGCM(_mac_key(False)).decrypt(data[:12], data[12:], aad)
            nonce = secrets.token_bytes(12)
            return nonce + AESGCM(_mac_key(True)).encrypt(nonce, data, aad)
    except Exception:
        # Native bindings and parsers can include input bytes in error messages.
        pass
    raise RedactorError('history_protection', '本机账户无法保护或读取事项列表。请用事项密码打开。')


def protect(data: bytes, context: bytes) -> bytes:
    return _crypt(data, context, False)


def unprotect(data: bytes, context: bytes) -> bytes:
    return _crypt(data, context, True)
