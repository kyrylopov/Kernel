"""Short-lived Windows AppContainer, no capabilities, only three inherited pipes.

The primary thread is returned suspended. The terminal must put it in a kill-on-
close Job and recheck cancellation before it can run any application code.
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import uuid

P = c.c_void_p
D = w.DWORD
H = w.HANDLE
REF = c.byref


class _Startup(c.Structure):
    _fields_ = [
        ("cb", D), ("reserved", P), ("desktop", P), ("title", P),
        ("x", D), ("y", D), ("width", D), ("height", D),
        ("cols", D), ("rows", D), ("fill", D), ("flags", D),
        ("show", w.WORD), ("reserved_size", w.WORD), ("reserved_data", P),
        ("stdin", H), ("stdout", H), ("stderr", H), ("attributes", P),
    ]


class _Info(c.Structure):
    _fields_ = [("process", H), ("thread", H), ("pid", D), ("tid", D)]


class _Caps(c.Structure):
    _fields_ = [("sid", P), ("caps", P), ("count", D), ("reserved", D)]


def _check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


def _hr(value):
    if value != 0:
        raise OSError(f"AppContainer HRESULT 0x{value & 0xffffffff:08x}")


class Container:
    def __init__(self):
        if sys.platform != "win32":
            raise PermissionError("Терминал требует изоляции Windows AppContainer.")
        self.name = "KernelCode." + uuid.uuid4().hex
        self.sid = P()
        self.created = False
        self.env = c.WinDLL("userenv.dll", use_last_error=True, winmode=0x800)
        self.kernel = c.WinDLL("kernel32.dll", use_last_error=True, winmode=0x800)
        self.adv = c.WinDLL("advapi32.dll", use_last_error=True, winmode=0x800)
        self.free = c.WinDLL("ole32.dll", winmode=0x800).CoTaskMemFree
        self.free.restype = None

    def create(self):
        if self.created:
            raise RuntimeError("Профиль изоляции уже создан.")
        _hr(self.env.CreateAppContainerProfile(self.name, self.name, self.name, None, 0, REF(self.sid)))
        self.created = True
        sid_str, path = w.LPWSTR(), w.LPWSTR()
        try:
            _check(self.adv.ConvertSidToStringSidW(self.sid, REF(sid_str)))
            _hr(self.env.GetAppContainerFolderPath(sid_str, REF(path)))
            profile = Path(path.value)
            if (not profile.is_absolute() or profile.name.casefold() != "ac"
                    or profile.parent.name.casefold() != self.name.casefold()
                    or profile.resolve() != profile):
                raise PermissionError("Невозможно подтвердить каталог нового AppContainer.")
            self.work = profile / "workspace"
            self.temp = profile / "scratch"
            self.work.mkdir(exist_ok=False)
            self.temp.mkdir(exist_ok=False)
        finally:
            if sid_str:
                self.kernel.LocalFree(sid_str)
            if path:
                self.free(path)

    def close(self):
        if not self.created:
            return
        self.created = False
        self.adv.FreeSid(self.sid)
        # Delete only the unique profile successfully created by this instance.
        _hr(self.env.DeleteAppContainerProfile(self.name))

    def _verify_token(self, process):
        token = H()
        _check(self.adv.OpenProcessToken(H(process), 0x8, REF(token)))
        try:
            size, flag = D(), D()
            _check(self.adv.GetTokenInformation(token, 29, REF(flag), c.sizeof(flag), REF(size)))
            buf = c.create_string_buffer(256)
            _check(self.adv.GetTokenInformation(token, 31, buf, len(buf), REF(size)))
            sid = P.from_buffer(buf).value
            if flag.value != 1 or not sid or not self.adv.EqualSid(P(sid), self.sid):
                raise PermissionError("Windows не подтвердила изоляцию процесса.")
            _check(self.adv.GetTokenInformation(token, 30, buf, len(buf), REF(size)))
            if D.from_buffer(buf).value:
                raise PermissionError("Windows предоставила процессу лишние разрешения.")
        finally:
            self.kernel.CloseHandle(token)

    def spawn(self, executable, command, environment):
        import msvcrt
        import _winapi

        cmd = command if isinstance(command, str) else subprocess.list2cmdline(command)
        if not Path(executable).is_absolute():
            raise PermissionError("Для запуска требуется полный путь к программе.")
        sys.audit("kernel_code.appcontainer", executable, cmd, str(self.work))
        env = "\0".join(f"{key}={value}" for key, value in sorted(environment.items())) + "\0\0"
        proc = _Info()
        kernel = self.kernel
        with ExitStack() as inherited, ExitStack() as readers:
            def pipe():
                read, write = os.pipe()
                inherited.callback(os.close, write)
                return readers.enter_context(os.fdopen(read, "rb")), write

            stdin = inherited.enter_context(open(os.devnull, "rb"))
            out, out_w = pipe()
            err, err_w = pipe()
            handles = (H * 3)(*(msvcrt.get_osfhandle(fd) for fd in (stdin.fileno(), out_w, err_w)))
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            security = _Caps(self.sid, None, 0, 0)
            size = c.c_size_t()
            kernel.InitializeProcThreadAttributeList(None, 2, 0, REF(size))
            if not size.value:
                raise c.WinError(c.get_last_error())
            attrs = c.create_string_buffer(size.value)
            _check(kernel.InitializeProcThreadAttributeList(attrs, 2, 0, REF(size)))
            inherited.callback(kernel.DeleteProcThreadAttributeList, attrs)
            for key, value in ((0x20009, security), (0x20002, handles)):
                _check(kernel.UpdateProcThreadAttribute(attrs, 0, key, REF(value),
                                                       c.c_size_t(c.sizeof(value)), None, None))
            start = _Startup(cb=c.sizeof(_Startup), flags=0x100, stdin=handles[0], stdout=handles[1],
                             stderr=handles[2], attributes=c.addressof(attrs))
            flags = 0x80000 | 0x400 | 0x4 | 0x8000000
            _check(kernel.CreateProcessW(str(executable), c.create_unicode_buffer(cmd), None, None, True,
                                         flags, c.create_unicode_buffer(env), str(self.work), REF(start), REF(proc)))
            try:
                self._verify_token(proc.process)
                result = Process(self, proc, out, err)
            except BaseException:
                try:
                    _winapi.TerminateProcess(proc.process, 1)
                    _winapi.WaitForSingleObject(proc.process, 3000)
                finally:
                    _winapi.CloseHandle(proc.thread)
                    _winapi.CloseHandle(proc.process)
                raise
            readers.pop_all()
            return result


class Process:
    """Small adapter for the terminal's wait/stop and output protocol."""
    def __init__(self, container, proc, out, err):
        self.container, self.pid = container, proc.pid
        self._handle, self._thread = proc.process, proc.thread
        self.stdout, self.stderr = out, err
        self.returncode = None

    def resume(self):
        if self.container.kernel.ResumeThread(H(self._thread)) != 1:
            raise OSError("Не удалось запустить изолированный процесс.")

    def wait(self, timeout=None):
        import _winapi
        if self.returncode is None:
            ms = _winapi.INFINITE if timeout is None else max(0, int(timeout * 1000))
            if _winapi.WaitForSingleObject(self._handle, ms) != _winapi.WAIT_OBJECT_0:
                raise subprocess.TimeoutExpired("AppContainer", timeout)
            self.returncode = _winapi.GetExitCodeProcess(self._handle)
        return self.returncode

    def poll(self):
        if self._handle is None:
            return self.returncode
        try:
            return self.wait(0)
        except subprocess.TimeoutExpired:
            return None

    def kill(self):
        import _winapi
        if self.poll() is None:
            try:
                _winapi.TerminateProcess(self._handle, 1)
            except PermissionError:
                self.wait(3)

    def close(self):
        import _winapi
        if self._thread:
            _winapi.CloseHandle(self._thread)
            self._thread = None
        if self._handle:
            _winapi.CloseHandle(self._handle)
            self._handle = None
        self.container.close()
