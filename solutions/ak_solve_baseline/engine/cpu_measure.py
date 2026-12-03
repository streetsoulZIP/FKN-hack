"""Измерение CPU отдельного дочернего процесса через POSIX wait4."""
import os
import subprocess
import tempfile
import time


def measured_run(command,path,wall_timeout=10):
    """wait4 измеряет CPU именно этого процесса, без компилятора и других jobs."""
    if not hasattr(os,'wait4'):
        # Инструмент сообщает модели о неподдерживаемом измерении и даёт
        # продолжить поиск другими способами на Windows.
        raise ValueError('Измерение CPU требует POSIX wait4')
    started=time.monotonic();timed_out=False
    with path.open('rb') as stdin,tempfile.TemporaryFile() as stdout,tempfile.TemporaryFile() as stderr:
        process=subprocess.Popen(command,stdin=stdin,stdout=stdout,stderr=stderr)
        try:
            while True:
                pid,status,usage=os.wait4(process.pid,os.WNOHANG)
                if pid:break
                if time.monotonic()-started>wall_timeout:
                    process.kill();_,status,usage=os.wait4(process.pid,0);timed_out=True;break
                time.sleep(.01)
        except BaseException:
            process.kill();_,status,usage=os.wait4(process.pid,0)
            process.returncode=os.waitstatus_to_exitcode(status)
            raise
        process.returncode=os.waitstatus_to_exitcode(status)
        stdout.seek(0);out=stdout.read(65537);stderr.seek(0);err=stderr.read(65537)
    return {'status':'timeout' if timed_out else 'ok' if process.returncode==0 else 'runtime_error',
            'returncode':process.returncode,'stdout':out[:65536].decode(errors='replace'),
            'stderr':err[:65536].decode(errors='replace'),'truncated_stdout':len(out)>65536,
            'truncated_stderr':len(err)>65536,'elapsed_seconds':time.monotonic()-started,
            'cpu_seconds':usage.ru_utime+usage.ru_stime,'measurement':'wait4_child_cpu'}
