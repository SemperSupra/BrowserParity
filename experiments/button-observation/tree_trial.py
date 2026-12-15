"""One disposable browser workload per supervisor, separate from the server."""
import hashlib
from importlib.metadata import version
import json
import multiprocessing as mp
import os
from pathlib import Path
import sys
import uuid

import browser_exit
from child_scope import arm, drain, require_empty
from effect_lab import PAGE, check, exercise, trial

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
        child.join(3)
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
        check(read_end.poll(40), 'missing worker observation')
        build, observation = read_end.recv()
        bounded_join(child, 8)
        # No concurrent waiter. Only now collect orphaned descendants.
        statuses = drain(8)
        require_empty()
        reply.send((build, observation, sorted(statuses)))
    finally:
        if child.is_alive():
            child.kill()
            child.join(3)
        read_end.close()
        reply.close()

def run_isolated(engine, item, url, server, worker=browser_work):
    ctx = mp.get_context('spawn')
    reader, writer = ctx.Pipe(duplex=False)
    parent, remote = ctx.Pipe()
    scope = ctx.Process(target=supervise, args=(engine, item, url, remote, writer, worker))
    scope.start()
    writer.close()
    remote.close()
    try:
        # The browser worker can request snapshots only. The controller
        # retains sole custody of the server pipe and the close command.
        independent = []
        for _ in range(4):
            check(parent.poll(30) and parent.recv() == 'sample', 'missing sample request')
            server.send('sample')
            check(server.poll(5), 'missing server sample')
            independent.append(server.recv())
            parent.send(independent[-1])
        check(reader.poll(30), 'missing supervisor receipt')
        result = reader.recv()
        bounded_join(scope, 5)
        check(result[1]['events'] == independent, 'worker and controller samples differ')
        return result
    finally:
        if scope.is_alive():
            scope.kill()
            scope.join(3)
        reader.close()
        parent.close()

def run_trial(engine, item):
    record = {}
    def isolated(_browser, url, pipe, route, order, traced):
        build, observed, statuses = run_isolated(engine, item, url, pipe)
        record.update(build=build, adopted_exit_codes=statuses,
                      worker_exit=0, supervisor_exit=0, empty_wait_set=True)
        for key in ('root_live_before_close', 'disconnected', 'browser_exited',
                    'launcher_exited', 'child_set_restored', 'root_exit_before_drain'):
            check(observed[key] is True, 'invalid root evidence')
        record['wrapped'] = observed['wrapped']
        return observed['samples'], observed['events'], observed['marks']

    def gate():
        check(record.get('empty_wait_set') is True, 'unverified descendants')
    row = trial(None, *item, before_drain=gate, exercise_fn=isolated)
    return record.pop('build'), {**row, **record}

def main(engine):
    check(engine in browser_exit.ROOTS, 'unsupported engine')
    plan = [(uuid.uuid4().hex, route, order, traced) for traced in (False, True)
            for route in ('driver', 'script') for order in ('cancel-on-close', 'apply-on-close')]
    print('PLAN', json.dumps(plan), flush=True)
    rows = []
    for item in plan:
        current, row = run_trial(engine, item)
        if not rows:
            build = current
        check(current == build, 'engine changed')
        rows.append(row)
        print('CASE', json.dumps(row), flush=True)
    for a, b in zip(rows[:4], rows[4:], strict=True):
        check(all(a[k] == b[k] for k in ('route', 'order', 'samples', 'events',
              'server_exit', 'wrapped', 'empty_wait_set')), 'trace changed result')
    report = dict(engine=engine, build=build, playwright=version('playwright'),
                  fixture=hashlib.sha256(PAGE.encode()).hexdigest(), rows=rows)
    Path('report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print('PASS', engine, build, report['playwright'], report['fixture'], '4 matched pairs')

if __name__ == '__main__':
    main(sys.argv[1])
