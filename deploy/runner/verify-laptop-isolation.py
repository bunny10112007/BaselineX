"""Run trusted isolation probes against the actual disposable job image."""
import subprocess

from app.runner_gateway import _docker_command


probe = r'''
import os, socket
assert os.getuid() == 10001
assert not os.path.exists('/mnt/c/Users')
assert not os.path.exists('/var/run/docker.sock')
assert not os.path.exists('/etc/baselinex-runner/runner.env')
assert not any(k in os.environ for k in ('BASELINEX_RUNNER_TOKEN', 'DATABASE_URL', 'GEMINI_API_KEY'))
try:
    open('/runner/write-probe', 'w').close()
except OSError:
    pass
else:
    raise AssertionError('root filesystem is writable')
s = socket.socket()
s.settimeout(2)
try:
    s.connect(('1.1.1.1', 443))
except OSError:
    pass
else:
    raise AssertionError('network is reachable')
finally:
    s.close()
print('isolation-probes-passed')
'''
args = _docker_command('baselinex-isolation-probe', 'baselinex-runner:release')
args[-4:] = ['baselinex-runner:release', 'python', '-c', probe]
result = subprocess.run(args, capture_output=True, text=True, timeout=30)
assert result.returncode == 0, 'Isolation probe failed'
assert 'isolation-probes-passed' in result.stdout
print('PASS: non-root, read-only filesystem, no Windows files, no socket, no secrets, no network')
for command in (['node', '--version'], ['java', '-version'], ['dotnet', '--version']):
    args = _docker_command('baselinex-runtime-probe', 'baselinex-runner:release')
    args[-4:] = ['baselinex-runner:release', *command]
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, f'{command[0]} runtime failed'
    print(f'PASS: {command[0]} starts inside gVisor')
remaining = subprocess.check_output(['docker', 'ps', '-aq', '--filter', 'label=baselinex.runner=true'], text=True)
assert not remaining.strip(), 'Probe containers were not cleaned up'
print('PASS: disposable containers cleaned up')
