"""Use the real loopback queue to test plausible replies from unclean workers."""
import json
import multiprocessing as mp
import os
import select
import subprocess
import sys
import tempfile
from pathlib import Path
import time
from unittest.mock import patch

from check_barrier import preset
from effect_lab import check
import tree_trial as tree


def false_finish(engine, item, url, samples, reply):
    mode, signal = item
    signal.send(os.getpid())
    events = []
    for index in range(4):
        if index == 2:
            preset(None, url, None, None, None, None)
        samples.send('sample')
        events.append(samples.recv())
    check(events == ['', '', 'Q', 'Q'], 'queue not held')
    if mode == 'abnormal' and os.fork() == 0:
        os._exit(7)
    reply.send(('fixture', dict(samples=[0] * 4, events=events, marks=[],
                root_live_before_close=True, disconnected=True, browser_exited=True,
                launcher_exited=True, child_set_restored=True, root_exit_before_drain=True,
                wrapped=False)))
    signal.send('sent')
    if mode == 'hung':
        time.sleep(20)
        raise AssertionError('worker outlived join budget')


def probe(mode):
    observe, announce = mp.get_context('spawn').Pipe(duplex=False)
    pidfd = None
    commands = []
    real = tree.run_isolated
    timer = select.poll()

    def isolated(engine, item, url, server):
        send = server.send
        def monitor(command):
            nonlocal pidfd
            if pidfd is None:
                check(observe.poll(3), 'missing worker identity')
                pidfd = os.pidfd_open(observe.recv())
                timer.register(pidfd, select.POLLIN)
                check(not timer.poll(0), 'worker not live on first sample')
            commands.append(command)
            send(command)
        server.send = monitor
        return real(engine, (mode, announce), url, server, false_finish)

    try:
        with tempfile.TemporaryDirectory() as directory, patch.object(tree, 'run_isolated', isolated):
            terminal_path = Path(directory) / 'terminal.json'
            try:
                _, row = tree.run_trial('fixture', ('control', 'driver', 'apply-on-close', False),
                                        terminal_path=terminal_path)
            except EOFError:
                check(mode == 'hung', 'unexpected missing receipt')
            except AssertionError as error:
                check(mode == 'abnormal' and str(error) == 'unsuccessful or invalid observed exit',
                      'unexpected validation failure')
            else:
                check(mode == 'clean' and row['events'][-1] == 'QA', 'unsafe service resolution')
            if mode == 'clean':
                check(json.loads(terminal_path.read_bytes()) ==
                      dict(occurrence='control', disposition='apply', events='QA'), 'wrong terminal receipt')
            else:
                check(not os.path.lexists(terminal_path), 'unexpected terminal receipt on refusal')
        check(observe.poll(2) and observe.recv() == 'sent', 'missing plausible reply')
        check(pidfd is not None and any(fd == pidfd and flags & select.POLLIN
              for fd, flags in timer.poll(1000)), 'worker still live after trial')
        expected = ['sample'] * 4
        if mode == 'clean':
            expected.extend(['sample', 'close'])
        check(commands == expected, 'service command order')
    finally:
        if pidfd is not None:
            os.close(pidfd)
        observe.close()
        announce.close()


def main():
    probe('clean')
    probe('abnormal')
    # A missing receipt alone is not the expected negative. Check the
    # supervisor exception as well as the independently observed worker exit.
    result = subprocess.run([sys.executable, '-O', __file__, 'hung'], capture_output=True,
                            timeout=tree.SCOPE_BUDGET + 15, text=True)
    check(result.returncode == 0 and
          result.stderr.strip().endswith('TimeoutError: trial child did not exit'),
          'wrong join failure: ' + result.stderr[-450:])
    print('PASS service gate: clean apply, adopted 7 and hung worker refused, exits observed')


if __name__ == '__main__':
    if len(sys.argv) == 1:
        main()
    else:
        probe('hung')
