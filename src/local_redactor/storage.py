"""Encrypted project persistence; filenames and content never enter public metadata."""
import base64
import hmac
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile
import sys
import subprocess
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from .errors import RedactorError
from .platform_paths import app_home

MAGIC = b'ZDVAULT1'


def local_restore_destination(path):
    target=Path(path).resolve()
    if str(target).startswith('\\\\'):
        raise RedactorError('local_only','还原稿包含真实信息，请保存到本机磁盘。')
    for name in ('OneDrive','OneDriveConsumer','OneDriveCommercial'):
        directory=os.environ.get(name)
        if directory and target.is_relative_to(Path(directory).resolve()):
            raise RedactorError('sync_folder','还原稿包含真实信息，请选择 OneDrive 以外的本机非同步目录。')
    if sys.platform == 'darwin':
        # iCloud Drive and File Provider roots cover Apple's and common third-party
        # cloud folders even when environment variables have not been configured.
        for folder in (Path.home() / 'Library' / 'Mobile Documents',
                       Path.home() / 'Library' / 'CloudStorage'):
            if target.is_relative_to(folder.resolve()):
                raise RedactorError('sync_folder', '还原稿包含真实信息，请选择 iCloud、OneDrive 等同步目录以外的本机目录。')
    if os.name=='nt':
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(target.anchor))==4:
            raise RedactorError('local_only','还原稿不能保存到网络映射盘，请选择本机磁盘。')
    return target


def restrict(path):
    path = Path(path)
    if path.is_symlink():
        raise RedactorError('permissions', '本地工作目录不能使用符号链接。')
    if os.name == 'nt':
        sid = subprocess.check_output(['whoami', '/user', '/fo', 'csv', '/nh'], creationflags=0x08000000).decode(errors='replace').strip().split(',')[-1].strip('"')
        result = subprocess.run(['icacls', str(path), '/inheritance:r', '/grant:r', f'*{sid}:(OI)(CI)F', '*S-1-5-18:(OI)(CI)F'], capture_output=True, creationflags=0x08000000)
        if result.returncode:
            raise RedactorError('permissions', '无法设置本地工作目录权限，请选择当前用户可写的本机目录。')
    else:
        try:
            if path.stat().st_uid != os.getuid():
                raise OSError('Private path must belong to the current user')
            if sys.platform == 'darwin':
                # chmod's mode alone does not remove inherited macOS ACL grants.
                subprocess.run(['/bin/chmod', '-N', str(path)], check=True,
                               capture_output=True, timeout=10)
            path.chmod(0o700 if path.is_dir() else 0o600)
        except (OSError, subprocess.SubprocessError):
            raise RedactorError('permissions', '无法设置本地工作目录权限，请选择当前用户可写的本机目录。') from None


def lock_file(path):
    stream = path.open('a+b')
    stream.seek(0)
    if path.stat().st_size == 0:
        stream.write(b'0'); stream.flush()
    stream.seek(0)
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        stream.close()
        raise RedactorError('locked', '该事项已在另一个窗口打开，请先关闭后重试。')
    return stream


def clean_sessions(root):
    root.mkdir(parents=True, exist_ok=True)
    restrict(root)
    for folder in root.iterdir():
        if not folder.is_dir() or folder.is_symlink():
            continue
        if folder.resolve().parent != root.resolve():
            continue
        try:
            handle = lock_file(folder/'session.lock')
        except (RedactorError, OSError):
            continue
        handle.close()
        shutil.rmtree(folder, ignore_errors=True)


class Workspace:
    def __init__(self, base):
        root = base/'temporary'
        clean_sessions(root)
        self.path = Path(tempfile.mkdtemp(prefix='session-', dir=root))
        restrict(self.path)
        self.lock = lock_file(self.path/'session.lock')

    def close(self):
        self.lock.close()
        shutil.rmtree(self.path, ignore_errors=True)


def unpack_backup(source, directory):
    """Stage only the encrypted files in a private workspace until unlock succeeds."""
    import zipfile
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
        if (names.count('project.zdv') != 1 or len(set(names)) != len(names)
                or any(n != 'project.zdv' and not (n.endswith('.blob') and n[:-5].isalnum())
                       for n in names)):
            raise RedactorError('backup', '不是有效的加密事项备份。')
        if sum(n.file_size for n in archive.infolist()) > 8*1024**3:
            raise RedactorError('backup', '备份超过本版本允许的大小。')
        directory.mkdir()
        restrict(directory)
        for name in names:
            with archive.open(name) as stream, (directory/name).open('xb') as target:
                shutil.copyfileobj(stream, target)
    return directory


class Vault:
    def __init__(self, path, password, *, initial=None):
        self.path = Path(path)
        if self.path.suffix == '.zdv':
            self.path = self.path.parent
        if initial is not None:
            if len(password) < 8:
                raise RedactorError('password', '事项密码至少需要 8 个字符。')
            self.path.mkdir(parents=True, exist_ok=False)
            restrict(self.path)
        if not self.path.is_dir():
            raise RedactorError('vault_missing', '没有找到事项目录。')
        self.lock = lock_file(self.path/'vault.lock')
        try:
            if initial is None:
                self.key, self.salt, self.data = self._read(password)
            else:
                self.salt = secrets.token_bytes(16)
                self.key = self._derive(self.salt, password)
                self.data = initial
                self.save()
        except Exception:
            self.lock.close()
            raise RedactorError('unlock', '密码不正确，或事项文件已损坏。') from None

    @staticmethod
    def _derive(salt, password):
        return Scrypt(salt=salt, length=32, n=32768, r=8, p=1).derive(password.encode('utf-8'))

    def _read(self, password):
        content = (self.path/'project.zdv').read_bytes()
        if content[:8] != MAGIC:
            raise ValueError('format')
        salt = content[8:24]
        key = self._derive(salt, password)
        raw = AESGCM(key).decrypt(content[24:36], content[36:], b'project')
        return key, salt, json.loads(raw)

    def reread(self, password):
        """Reauthenticate the active folder without releasing its writer lock."""
        try:
            key, salt, data = self._read(password)
            if salt != self.salt or not hmac.compare_digest(key, self.key):
                raise ValueError('changed vault')
            return data
        except Exception:
            raise RedactorError('unlock', '密码不正确，或事项文件已损坏。') from None

    def install_copy(self, target):
        """Publish an unlocked, fully read backup as an independent local copy."""
        target.parent.mkdir(exist_ok=True, parents=True)
        self.lock.close()
        self.path.rename(target)
        self.path = target
        self.lock = lock_file(target/'vault.lock')

    def _encrypt(self, value, aad):
        nonce = secrets.token_bytes(12)
        return nonce + AESGCM(self.key).encrypt(nonce, value, aad)

    def _decrypt(self, value, aad):
        return AESGCM(self.key).decrypt(value[:12], value[12:], aad)

    def save(self):
        raw = json.dumps(self.data, ensure_ascii=False, separators=(',', ':')).encode()
        tmp = self.path/('save-'+secrets.token_hex(8)+'.tmp')
        try:
            with tmp.open('wb') as stream:
                stream.write(MAGIC+self.salt+self._encrypt(raw, b'project'))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path/'project.zdv')
        finally:
            tmp.unlink(missing_ok=True)

    def put_blob(self, ident, value):
        assert ident.isalnum()
        destination = self.path/(ident+'.blob')
        temporary = self.path/('blob-'+secrets.token_hex(8)+'.tmp')
        try:
            with temporary.open('wb') as stream:
                stream.write(self._encrypt(value, ident.encode()))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    def get_blob(self, ident):
        if not ident.isalnum():
            raise RedactorError('blob', '事项文件标识无效。')
        return self._decrypt((self.path/(ident+'.blob')).read_bytes(), ident.encode())

    def backup(self, destination):
        import zipfile
        self.save()
        target = Path(destination)
        if target.exists():
            raise RedactorError('exists', '备份文件已经存在，请选择新文件名。')
        with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_STORED) as archive:
            for file in self.path.iterdir():
                if file.suffix in {'.blob', '.zdv'}:
                    archive.write(file, file.name)

    def close(self):
        self.key = b''
        self.data = {}
        self.lock.close()
