"""Observe only the children of this disposable Linux browser experiment."""
from contextlib import ExitStack
from importlib.metadata import version
import hashlib
import json
import os
from pathlib import Path
import select
import sys
import time
import uuid

from playwright.sync_api import sync_playwright
from effect_lab import PAGE, check, trial

ROOTS = {'chrome': {'chrome'}, 'firefox': {'firefox', 'firefox-bin'},
         'webkit': {'MiniBrowser'}}

def identity(pid, parent):
    fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    check(int(fields[1]) == parent and fields[0] != 'Z', 'unexpected parent or zombie')
    return pid, int(fields[19]), Path(os.readlink(f'/proc/{pid}/exe')).name

def children(parent):
    # Only follow direct child links in the owned process. Never scan host PIDs.
    tasks = list(Path(f'/proc/{parent}/task').iterdir())
    check(tasks, 'task information unavailable')
    ids = {int(p) for t in tasks for p in (t / 'children').read_text().split()}
    return {identity(pid, parent) for pid in ids}

def stable_children(parent):
    previous = None
    for _ in range(20):
        try:
            current = children(parent)
            if current == previous:
                return current
            previous = current
        except (FileNotFoundError, ProcessLookupError):
            previous = None
        time.sleep(0.025)
    raise AssertionError('no stable owned-child observation')

def select_new(before, after):
    check(before <= after and len(after - before) == 1, 'ambiguous launch')
    return next(iter(after - before))

def choose_root(engine, launcher, direct):
    if launcher[2] in ROOTS[engine]:
        return launcher
    check(engine == 'webkit' and launcher[2] in {'dash', 'bash', 'sh'}, 'unknown launcher')
    matches = [c for c in direct if c[2] in ROOTS[engine]]
    check(len(matches) == 1, 'ambiguous browser under launcher')
    return matches[0]

def exited(fd, timeout_ms):
    poller = select.poll()
    poller.register(fd, select.POLLIN)
    result = poller.poll(timeout_ms)
    if not result:
        return False
    flags = result[0][1]
    check(not flags & (select.POLLERR | select.POLLNVAL), 'invalid process observation')
    return bool(flags & (select.POLLIN | select.POLLHUP))

def pin(stack, item, parent):
    fd = os.pidfd_open(item[0])
    stack.callback(os.close, fd)
    check(identity(item[0], parent) == item and not exited(fd, 0), 'identity drift at pin')
    return fd

def run_one(pw, driver, engine, item, *, workload=trial):
    baseline = stable_children(driver[0])
    with ExitStack() as stack:
        browser = (pw.chromium.launch(channel='chrome', chromium_sandbox=True)
                   if engine == 'chrome' else getattr(pw, engine).launch())
        try:
            build = browser.version
            launcher = select_new(baseline, stable_children(driver[0]))
            launch_fd = pin(stack, launcher, driver[0])
            direct = set() if launcher[2] in ROOTS[engine] else stable_children(launcher[0])
            root = choose_root(engine, launcher, direct)
            wrapped = root != launcher
            parent = launcher[0] if wrapped else driver[0]
            root_fd = pin(stack, root, parent) if wrapped else launch_fd
            def retire():
                check(browser.is_connected(), 'early disconnect')
                check(identity(root[0], parent) == root and not exited(root_fd, 0),
                      'root did not survive exercise')
                check(identity(launcher[0], driver[0]) == launcher and not exited(launch_fd, 0),
                      'launcher did not survive exercise')
                browser.close()
                check(not browser.is_connected(), 'missing disconnect')
                check(exited(root_fd, 5000), 'no observed browser exit')
                check(exited(launch_fd, 5000), 'no observed launcher exit')
                check(stable_children(driver[0]) == baseline, 'driver child set changed')
                check(identity(driver[0], os.getpid()) == driver, 'driver identity changed')
                observations.append('root-exited')

            observations = []
            row = workload(browser, *item, before_drain=retire)
            check(observations == ['root-exited'], 'unverified retirement')
        finally:
            if browser.is_connected():
                browser.close()
        row.update(root_exit_before_drain=True, wrapped=wrapped, root_live_before_close=True, disconnected=True,
                   browser_exited=True, launcher_exited=True, child_set_restored=True)
        return build, row

def main(engine):
    check(engine in ROOTS, 'unsupported engine')
    plan = [(uuid.uuid4().hex, route, order, traced) for traced in (False, True)
            for route in ('driver', 'script') for order in ('cancel-on-close', 'apply-on-close')]
    print('PLAN', json.dumps(plan), flush=True)
    rows = []
    initial = stable_children(os.getpid())
    with sync_playwright() as pw:
        driver = select_new(initial, stable_children(os.getpid()))
        check(driver[2] == 'node', 'unexpected driver')
        for item in plan:
            current, row = run_one(pw, driver, engine, item)
            if not rows:
                build = current
            check(build == current, 'browser build changed')
            rows.append(row)
            print('CASE', json.dumps(row), flush=True)
    for a, b in zip(rows[:4], rows[4:], strict=True):
        check(all(a[k] == b[k] for k in ('route','order','samples','events','server_exit','wrapped')),
              'trace changed result')
    report = dict(engine=engine, build=build, playwright=version('playwright'),
                  fixture=hashlib.sha256(PAGE.encode()).hexdigest(), rows=rows)
    Path('report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print('PASS', engine, build, report['playwright'], report['fixture'], '4 matched pairs')

if __name__ == '__main__':
    main(sys.argv[1])
