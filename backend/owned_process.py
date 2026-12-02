"""Own only each V6 job tree. Reuse the already-tested Windows Job Object guard."""
import importlib.util
import os
import signal
import subprocess
import time
from runtime_paths import APP

_windows = None

class OwnedProcess:
    def __init__(self, command, cwd, logfile, env=None):
        self.returncode=None;self.closed=False
        if os.name=='nt':
            global _windows
            if _windows is None:
                path=APP/'desktop/supervisor.py';spec=importlib.util.spec_from_file_location('v6_process_guard',path)
                _windows=importlib.util.module_from_spec(spec);spec.loader.exec_module(_windows)
            # ProcessTree creates suspended, assigns KILL_ON_JOB_CLOSE, then resumes.
            # It never calls the supervisor's account, cleanup or network functions.
            self.tree=_windows.ProcessTree(command,cwd,logfile,os.getpid());self.pid=self.tree.pid
        else:
            self.log=open(logfile,'ab');self.process=subprocess.Popen(command,cwd=cwd,env=env,stdout=self.log,stderr=self.log,start_new_session=True);self.pid=self.process.pid
    def poll(self):
        if self.closed:return self.returncode
        if os.name=='nt':
            if not self.tree.running():self.returncode=self.tree.exit_code()
        else:self.returncode=self.process.poll()
        return self.returncode
    def wait(self,timeout=None):
        start=time.monotonic()
        while self.poll() is None:
            if timeout is not None and time.monotonic()-start>timeout:raise subprocess.TimeoutExpired('V6 physical worker',timeout)
            time.sleep(.03)
        return self.returncode
    def kill_tree(self):
        if self.closed:return
        if os.name=='nt':
            self.tree.close();self.returncode=self.returncode if self.returncode is not None else 1
        else:
            try:os.killpg(self.process.pid,signal.SIGTERM)
            except ProcessLookupError:pass
            try:self.returncode=self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:os.killpg(self.process.pid,signal.SIGKILL);self.returncode=self.process.wait(timeout=5)
            self.log.close()
        self.closed=True
    def close(self):self.kill_tree()
