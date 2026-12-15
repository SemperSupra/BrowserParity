"""Child ownership and timeout controls in an otherwise idle supervisor."""
import os
import subprocess
import sys

from child_scope import arm, drain, require_empty

def main():
    arm()
    require_empty()
    # The intermediate parent exits before its child. No sleep ordering.
    read_fd, release = os.pipe()
    try:
        code = """import os, sys
fd = int(sys.argv[1])
if os.fork() == 0:
    os._exit(0 if os.read(fd, 1) == b'x' else 3)
os._exit(0)"""
        subprocess.run([sys.executable, '-c', code, str(read_fd)], pass_fds=(read_fd,),
                       timeout=5, check=True)
        try:
            drain(0.10)
        except TimeoutError:
            pass
        else:
            raise AssertionError('living descendant mistaken for retirement')
        os.write(release, b'x')
        observed = drain(4)
        if observed != [0]:
            raise AssertionError('adoption did not yield exactly one successful child')
        require_empty()
    finally:
        os.close(release)
        os.close(read_fd)
    print('PASS held orphan, deadline refusal, adoption, release and empty wait set')

if __name__ == '__main__':
    main()
