"""One disposable browser workload per supervisor, separate from the server."""
import hashlib
from importlib.metadata import version
import json
import multiprocessing as mp
import os
import signal
from pathlib import Path
import sys
import tempfile
import time
import traceback
import uuid

import browser_exit
from child_scope import arm, drain, observe, require_empty
from effect_lab import PAGE, check, exercise, trial

WORKER_BUDGET = 40
JOIN_BUDGET = 8
DRAIN_BUDGET = 8
CLEANUP_BUDGET = 3
SCOPE_BUDGET = WORKER_BUDGET + JOIN_BUDGET + DRAIN_BUDGET + CLEANUP_BUDGET + 6
TRIAL_BUDGET = SCOPE_BUDGET + 24
MATRIX_BUDGET = 330

def validate_scope(record):
    check(record.get('empty_wait_set') is True, 'empty wait set not established')
    statuses = record.get('adopted_exit_codes')
    check(isinstance(statuses, list), 'missing adopted statuses')
    values = [record.get('worker_exit'), record.get('supervisor_exit'), *statuses]
    check(all(type(code) is int and code == 0 for code in values),
          'unsuccessful or invalid observed exit')

def browser_work(engine, item, url, samples, reply):
    initial = browser_exit.stable_children(os.getpid())

    def workload(browser, occurrence, route, order, traced, *, before_drain):
        values, journal, marks = exercise(browser, url, samples, route, order, traced)
        before_drain()
        return dict(samples=values, events=journal, marks=marks)

    with browser_exit.sync_playwright() as pw:
        driver = browser_exit.select_new(initial, browser_exit.stable_children(os.getpid()))
        check(driver[2] == 'node', 'unexpected driver')
        build, observation = browser_exit.run_one(pw, driver, engine, item, workload=workload)
    reply.send((build, observation))
    reply.close()
    samples.close()

def bounded_join(child, seconds):
    child.join(seconds)
    if child.is_alive():
        child.kill()
        child.join(CLEANUP_BUDGET)
        raise TimeoutError('trial child did not exit')
    check(child.exitcode == 0, 'trial child did not exit normally')

def supervise(engine, item, url, samples, reply, worker):
    # No server process or other trial lives under this supervisor.
    arm()
    require_empty()
    ctx = mp.get_context('spawn')
    read_end, write_end = ctx.Pipe(duplex=False)
    child = ctx.Process(target=worker, args=(engine, item, url, samples, write_end))
    child.start()
    write_end.close()
    samples.close()
    try:
        # Only the small fixed-schema trial result travels through this pipe.
        check(read_end.poll(WORKER_BUDGET), 'missing worker observation')
        build, observation = read_end.recv()
        bounded_join(child, JOIN_BUDGET)
        # No concurrent waiter. Only now collect orphaned descendants.
        statuses = drain(DRAIN_BUDGET)
        require_empty()
        reply.send((build, observation, dict(adopted_exit_codes=sorted(statuses),
                                              worker_exit=child.exitcode, empty_wait_set=True)))
    finally:
        if child.is_alive():
            child.kill()
            child.join(CLEANUP_BUDGET)
        read_end.close()
        reply.close()

def run_isolated(engine, item, url, server, worker=browser_work):
    ctx = mp.get_context('spawn')
    reader, writer = ctx.Pipe(duplex=False)
    parent, remote = ctx.Pipe()
    scope = ctx.Process(target=supervise, args=(engine, item, url, remote, writer, worker))
    scope.start()
    deadline = time.monotonic() + SCOPE_BUDGET

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError('supervisor deadline elapsed')
        return seconds

    writer.close()
    remote.close()
    try:
        # The browser worker can request snapshots only. The controller
        # retains sole custody of the server pipe and the close command.
        independent = []
        for _ in range(4):
            check(parent.poll(remaining()) and parent.recv() == 'sample', 'missing sample request')
            server.send('sample')
            check(server.poll(min(remaining(), 5)), 'missing server sample')
            independent.append(server.recv())
            parent.send(independent[-1])
        check(reader.poll(remaining()), 'missing supervisor receipt')
        result = reader.recv()
        bounded_join(scope, min(remaining(), 5))
        result[2]['supervisor_exit'] = scope.exitcode
        check(result[1]['events'] == independent, 'worker and controller samples differ')
        return result
    finally:
        reader.close()
        parent.close()
        # If a pipe failed early, let the supervisor finish its own cleanup
        # before consuming the outer deadline. Cleanup never earns a verdict.
        if scope.is_alive():
            scope.join(max(0, deadline - time.monotonic()))
        if scope.is_alive():
            scope.kill()
            scope.join(CLEANUP_BUDGET)

def run_trial(engine, item, *, terminal_path):
    terminal_path = Path(terminal_path)
    check(terminal_path.parent.is_dir() and not os.path.lexists(terminal_path),
          'terminal path must be fresh in existing directory')
    record = {}
    def isolated(_browser, url, pipe, route, order, traced):
        build, observed, scope = run_isolated(engine, item, url, pipe)
        record.update(build=build, **scope)
        for key in ('root_live_before_close', 'disconnected', 'browser_exited',
                    'launcher_exited', 'child_set_restored', 'root_exit_before_drain'):
            check(observed[key] is True, 'invalid root evidence')
            record[key] = True
        record['wrapped'] = observed['wrapped']
        return observed['samples'], observed['events'], observed['marks']

    def gate():
        try:
            validate_scope(record)
        except AssertionError:
            print('REFUSED', json.dumps(record), flush=True)
            raise
    row = trial(None, *item, before_drain=gate, exercise_fn=isolated,
                terminal_path=str(terminal_path))
    record['terminal_receipt'] = str(terminal_path)
    return record.pop('build'), {**row, **record}

def retire_failed_trial():
    # Dedicated single-threaded subreaper, with an initially empty wait set.
    # Only signal currently adopted direct children, by stable pidfd identity.
    deadline = time.monotonic() + CLEANUP_BUDGET
    statuses = []
    while time.monotonic() < deadline:
        entry = observe()
        if entry is None:
            return statuses
        pid, status = entry
        if pid:
            statuses.append(os.waitstatus_to_exitcode(status))
            continue
        for entry in Path('/proc').iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                fields = (entry / 'stat').read_text().rsplit(')', 1)[1].split()
                if int(fields[1]) != os.getpid():
                    continue
                owned = int(entry.name)
                fd = os.pidfd_open(owned)
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
            try:
                # Verify waitable child identity after opening the stable handle.
                try:
                    os.waitid(os.P_PID, owned, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
                except (ChildProcessError, ProcessLookupError):
                    pass
            finally:
                os.close(fd)
        time.sleep(0.01)
    raise TimeoutError('trial retirement UNKNOWN; stop the matrix')


def guarded_trial(engine, item, *, terminal_path):
    # The outer observer never waits on the controller's IPC channels.
    check(len(list(Path('/proc/self/task').iterdir())) == 1,
          'outer trial observer must be single-threaded')
    check(hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal'),
          'missing pidfd retirement capability')
    arm()
    require_empty()
    with tempfile.TemporaryFile() as result:
        deadline = time.monotonic() + TRIAL_BUDGET
        pid = os.fork()
        if pid == 0:
            try:
                value = run_trial(engine, item, terminal_path=terminal_path)
                result.write(json.dumps(value).encode('utf-8'))
                result.flush()
            except BaseException:
                traceback.print_exc()
                os._exit(1)
            os._exit(0)
        try:
            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError('whole trial deadline elapsed')
                waited, status = os.waitpid(pid, os.WNOHANG)
                if waited:
                    check(os.waitstatus_to_exitcode(status) == 0, 'trial controller failed')
                    break
                time.sleep(0.01)
            statuses = drain(max(0, deadline - time.monotonic()))
            check(all(code == 0 for code in statuses), 'outer adopted child failed')
            require_empty()
            result.seek(0)
            value = json.load(result)
            check(time.monotonic() < deadline, 'whole trial deadline elapsed')
            return value
        except BaseException:
            statuses = retire_failed_trial()
            require_empty()
            print('OUTER_REFUSED', json.dumps(dict(occurrence=item[0],
                  adopted_exit_codes=statuses, empty_wait_set=True)), flush=True)
            raise


def main(engine):
    check(engine in browser_exit.ROOTS, 'unsupported engine')
    matrix_deadline = time.monotonic() + MATRIX_BUDGET
    report_path = Path('report.json')
    check(not os.path.lexists(report_path) and not any(Path('.').glob('terminal-*')),
          'existing trial evidence; use a fresh admitted directory')
    plan = [(uuid.uuid4().hex, route, order, traced) for traced in (False, True)
            for route in ('driver', 'script') for order in ('cancel-on-close', 'apply-on-close')]
    print('PLAN', json.dumps(plan), flush=True)
    rows = []
    terminal_dir = Path(tempfile.mkdtemp(prefix='terminal-', dir='.')).resolve().relative_to(Path.cwd())
    for item in plan:
        check(time.monotonic() + TRIAL_BUDGET + CLEANUP_BUDGET < matrix_deadline,
              'insufficient matrix budget for another trial and retirement')
        current, row = guarded_trial(engine, item, terminal_path=terminal_dir / (item[0] + '.json'))
        if not rows:
            build = current
        check(current == build, 'engine changed')
        rows.append(row)
        print('CASE', json.dumps(row), flush=True)
    for a, b in zip(rows[:4], rows[4:], strict=True):
        check(all(a[k] == b[k] for k in ('route', 'order', 'samples', 'events',
              'server_exit', 'wrapped', 'empty_wait_set')), 'trace changed result')
    check(time.monotonic() < matrix_deadline, 'matrix deadline elapsed')
    report = dict(engine=engine, build=build, playwright=version('playwright'),
                  fixture=hashlib.sha256(PAGE.encode()).hexdigest(), rows=rows)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir='.',
            prefix='.report-', delete=False) as staged:
        try:
            staged.write(json.dumps(report, indent=2) + '\n')
            staged.flush()
            os.fsync(staged.fileno())
            staged.close()
            os.link(staged.name, report_path)
        finally:
            os.unlink(staged.name)
    print('PASS', engine, build, report['playwright'], report['fixture'], '4 matched pairs')

if __name__ == '__main__':
    main(sys.argv[1])
