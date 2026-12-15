"""Small Linux controls. The parent never signals a process it did not launch."""
import os
import subprocess
import sys
from browser_exit import choose_root, select_new, exited, check

def reject(fn, *args):
    try:
        fn(*args)
    except AssertionError:
        return
    raise AssertionError('missing refusal')

def main():
    before = {(1, 21, 'node')}
    check(select_new(before, before | {(2, 22, 'chrome')}) == (2, 22, 'chrome'), 'wrong child')
    reject(select_new, before, before)
    reject(select_new, before, before | {(2, 22, 'chrome'), (3, 23, 'chrome')})
    reject(select_new, before, {(2, 22, 'chrome')})
    launcher = (4, 24, 'bash')
    mini = (5, 25, 'MiniBrowser')
    check(choose_root('webkit', launcher, {mini}) == mini, 'wrapper selected')
    reject(choose_root, 'webkit', launcher, set())
    reject(choose_root, 'webkit', launcher, {mini, (6, 26, 'MiniBrowser')})
    reject(choose_root, 'chrome', (7, 27, 'firefox'), set())
    # The child closes stdout but waits for us before exiting.
    code = 'import os; os.close(1); os.read(0, 1)'
    with subprocess.Popen([sys.executable, '-c', code], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as p:
        fd = os.pidfd_open(p.pid)
        try:
            check(p.stdout.read(1) == b'', 'no disconnect')
            check(not exited(fd, 100), 'disconnect misreported as exit')
            p.stdin.close()
            check(exited(fd, 3000), 'exit not detected')
            check(p.wait(timeout=3) == 0, 'control failure')
        finally:
            os.close(fd)
            if not p.stdin.closed:
                p.stdin.close()
    print('PASS exit controls: disconnected-live, exited, scope and ambiguity')

if __name__ == '__main__':
    main()
