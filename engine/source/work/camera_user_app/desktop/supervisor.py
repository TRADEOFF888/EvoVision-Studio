"""Windows process-tree ownership only; no account/network/cleanup entry points."""
import ctypes, os, subprocess, time
from ctypes import wintypes as W
from pathlib import Path

class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in
                ('ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
                 'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

class BASIC_LIMITS(ctypes.Structure):
    _fields_ = [('PerProcessUserTimeLimit', ctypes.c_longlong),
                ('PerJobUserTimeLimit', ctypes.c_longlong), ('LimitFlags', W.DWORD),
                ('MinimumWorkingSetSize', ctypes.c_size_t), ('MaximumWorkingSetSize', ctypes.c_size_t),
                ('ActiveProcessLimit', W.DWORD), ('Affinity', ctypes.c_size_t),
                ('PriorityClass', W.DWORD), ('SchedulingClass', W.DWORD)]

class EXTENDED_LIMITS(ctypes.Structure):
    _fields_ = [('BasicLimitInformation', BASIC_LIMITS), ('IoInfo', IO_COUNTERS),
                ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]

class STARTUPINFO(ctypes.Structure):
    _fields_ = [('cb', W.DWORD), ('lpReserved', W.LPWSTR), ('lpDesktop', W.LPWSTR), ('lpTitle', W.LPWSTR),
                ('dwX', W.DWORD), ('dwY', W.DWORD), ('dwXSize', W.DWORD), ('dwYSize', W.DWORD),
                ('dwXCountChars', W.DWORD), ('dwYCountChars', W.DWORD), ('dwFillAttribute', W.DWORD),
                ('dwFlags', W.DWORD), ('wShowWindow', W.WORD), ('cbReserved2', W.WORD),
                ('lpReserved2', ctypes.POINTER(ctypes.c_byte)),
                ('hStdInput', W.HANDLE), ('hStdOutput', W.HANDLE), ('hStdError', W.HANDLE)]

class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [('hProcess', W.HANDLE), ('hThread', W.HANDLE), ('dwProcessId', W.DWORD), ('dwThreadId', W.DWORD)]

def windows_api():
    if os.name != 'nt':
        raise RuntimeError('此客户端计算进程管理器目前仅支持 Windows。')
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    declarations = {
        'CreateJobObjectW': ([ctypes.c_void_p, W.LPCWSTR], W.HANDLE),
        'SetInformationJobObject': ([W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD], W.BOOL),
        'AssignProcessToJobObject': ([W.HANDLE, W.HANDLE], W.BOOL),
        'OpenProcess': ([W.DWORD, W.BOOL, W.DWORD], W.HANDLE),
        'WaitForSingleObject': ([W.HANDLE, W.DWORD], W.DWORD),
        'CloseHandle': ([W.HANDLE], W.BOOL),
        'ResumeThread': ([W.HANDLE], W.DWORD),
        'TerminateProcess': ([W.HANDLE, W.UINT], W.BOOL),
        'GetExitCodeProcess': ([W.HANDLE, ctypes.POINTER(W.DWORD)], W.BOOL),
        'CreateProcessW': ([W.LPCWSTR, W.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, W.BOOL,
                            W.DWORD, ctypes.c_void_p, W.LPCWSTR, ctypes.POINTER(STARTUPINFO),
                            ctypes.POINTER(PROCESS_INFORMATION)], W.BOOL),
    }
    for name, (arguments, result) in declarations.items():
        getattr(api, name).argtypes = arguments
        getattr(api, name).restype = result
    return api

def require(ok):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    return ok

class ProcessTree:
    def __init__(self, command, cwd, logfile, parent_pid):
        import msvcrt
        self.api = windows_api()
        self.job = self.parent = self.process = None
        self.pid = None
        self.streams = []
        try:
            self.parent = require(self.api.OpenProcess(0x00100000, False, parent_pid))
            self.job = require(self.api.CreateJobObjectW(None, None))
            limits = EXTENDED_LIMITS()
            limits.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            require(self.api.SetInformationJobObject(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
            Path(logfile).parent.mkdir(parents=True, exist_ok=True)
            self.streams = [open(os.devnull, 'rb'), open(logfile, 'ab', buffering=0)]
            handles = [msvcrt.get_osfhandle(stream.fileno()) for stream in self.streams]
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            startup = STARTUPINFO(cb=ctypes.sizeof(STARTUPINFO), dwFlags=0x100,
                                  hStdInput=handles[0], hStdOutput=handles[1], hStdError=handles[1])
            info = PROCESS_INFORMATION()
            text = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
            require(self.api.CreateProcessW(None, text, None, None, True,
                                            0x08000000 | 0x00000004, None, str(cwd),
                                            ctypes.byref(startup), ctypes.byref(info)))
            self.process, self.pid = info.hProcess, info.dwProcessId
            try:
                require(self.api.AssignProcessToJobObject(self.job, self.process))
                if self.api.ResumeThread(info.hThread) == 0xffffffff:
                    raise ctypes.WinError(ctypes.get_last_error())
            except BaseException:
                self.api.TerminateProcess(self.process, 1)
                raise
            finally:
                self.api.CloseHandle(info.hThread)
                for handle in handles:
                    os.set_handle_inheritable(handle, False)
        except BaseException:
            self.close()
            raise

    def parent_alive(self):
        return self.api.WaitForSingleObject(self.parent, 0) == 0x102

    def running(self):
        return self.api.WaitForSingleObject(self.process, 0) == 0x102

    def exit_code(self):
        code = W.DWORD()
        require(self.api.GetExitCodeProcess(self.process, ctypes.byref(code)))
        return code.value

    def close(self):
        # The OS closes every descendant process even if the launcher is already
        # gone; no executable-name matching or global GPU reset is involved.
        if self.job:
            self.api.CloseHandle(self.job)
            self.job = None
        if self.process:
            self.api.WaitForSingleObject(self.process, 10000)
            self.api.CloseHandle(self.process)
            self.process = None
        if self.parent:
            self.api.CloseHandle(self.parent)
            self.parent = None
        for stream in self.streams:
            stream.close()
        self.streams = []
