"""Loopback-only button experiment. The server owns the effect log."""
import hashlib
import json
import multiprocessing as mp
import os
import tempfile
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from playwright.sync_api import sync_playwright

PAGE = """<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; connect-src 'self'">
<button>Queue</button><output>0</output>
<script>
let stopped = false, consumed = false, pending = null;
const button = document.querySelector('button');
const output = document.querySelector('output');
button.addEventListener('click', () => {
  const snapshot = stopped;
  pending = async mode => {
    if ((consumed && mode !== 'unguarded') || (mode === 'stale' ? snapshot : stopped)) return;
    consumed = true;
    if (mode === 'queued') {
      const queued = await fetch('queue', {method: 'POST', body: 'increment'});
      if (queued.status !== 202) throw Error('queue rejected');
      return;
    }
    if (mode !== 'display-only') {
      const wrong = mode === 'wrong-target';
      const reply = await fetch(wrong ? 'other' : 'apply', {method: 'POST', body: 'increment'});
      if (reply.status !== (wrong ? 409 : 200)) throw Error('unexpected response');
      if (wrong || mode === 'server-only') return;
    }
    output.value = String(Number(output.value) + 1);
  };
});
window.stopWork = () => { stopped = true; };
window.flushWork = async mode => {
  const work = pending;
  pending = null;
  await work(mode);
};
</script>"""

# Ordered server events after first flush and after replay, then visible values.
CASES = {
    'stop-first': ('', '', 0, 0),
    'commit-first': ('A', 'A', 1, 1),
    'stale': ('A', 'A', 1, 1),
    'early-replay': ('A', 'A', 1, 1),
    'unguarded': ('A', 'AA', 1, 2),
    'display-only': ('', '', 1, 1),
    'server-only': ('A', 'A', 0, 0),
    'wrong-target': ('R', 'R', 0, 0),
    'cancel-on-close': ('Q', 'Q', 0, 0),
    'apply-on-close': ('Q', 'Q', 0, 0),
}

def check(ok, label):
    if not ok:
        raise AssertionError(label)

def serve(pipe, occurrence, disposition, terminal_path=None):
    check(disposition in ('cancel', 'apply'), 'unknown queue policy')
    pending = []
    root = '/' + occurrence + '/'
    events = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *args):
            pass

        def reply(self, status, data=b''):
            self.send_response(status)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == root:
                self.reply(200, PAGE.encode())
            else:
                self.reply(404)

        def do_POST(self):
            valid = self.headers.get('Content-Length') == '9' and self.rfile.read(9) == b'increment'
            event = 'X'
            if valid and self.path == root + 'apply':
                event = 'A'
            elif valid and self.path == root + 'other':
                event = 'R'
            elif valid and self.path == root + 'queue':
                event = 'Q'
            with lock:
                if event == 'Q':
                    pending.append('increment')
                events.append(event)
            self.reply({'A': 200, 'Q': 202}.get(event, 409))

    class Server(ThreadingHTTPServer):
        daemon_threads = False

    with Server(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.025,))
        thread.start()
        try:
            pipe.send(server.server_port)
            while True:
                command = pipe.recv()
                if command == 'close':
                    break
                check(command == 'sample', 'unknown server command')
                with lock:
                    pipe.send(''.join(events))
        finally:
            server.shutdown()
            thread.join()
    # Only after context close, listener shutdown and all handler joins.
    # The browser receives the same response under both queue policies.
    while pending:
        check(pending.pop(0) == 'increment', 'unknown queued operation')
        events.append('A' if disposition == 'apply' else 'C')
    if terminal_path is not None:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                dir=os.path.dirname(terminal_path), prefix='.terminal-', delete=False) as receipt:
            staged = receipt.name
            try:
                json.dump(dict(occurrence=occurrence, events=''.join(events),
                               disposition=disposition), receipt, sort_keys=True)
                receipt.write('\n')
                receipt.flush()
                os.fsync(receipt.fileno())
                receipt.close()
                os.link(staged, terminal_path)
            finally:
                os.unlink(staged)
    pipe.send(''.join(events))
    pipe.close()

def unique_object(pairs):
    result = {}
    for key, value in pairs:
        check(key not in result, 'duplicate terminal receipt key')
        result[key] = value
    return result

def verify_terminal(path, occurrence, disposition, events):
    try:
        with open(path, 'rb') as receipt:
            raw = receipt.read(4097)
        check(len(raw) <= 4096, 'oversize terminal receipt')
        observed = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object)
    except (OSError, UnicodeError, ValueError) as error:
        raise AssertionError('unreadable terminal receipt') from error
    check(observed == dict(occurrence=occurrence, disposition=disposition, events=events),
          'terminal receipt disagrees with trial')

def receive(pipe):
    check(pipe.poll(8), 'missing server sample')
    return pipe.recv()

def exercise(browser, url, pipe, route, order, traced):
    ctx = browser.new_context(service_workers='block')
    blocked = []
    def confine(intercept):
        if intercept.request.url.startswith(url):
            intercept.continue_()
        elif intercept.request.url == url.rsplit('/', 2)[0] + '/favicon.ico':
            intercept.fulfill(status=204, body='')
        else:
            blocked.append(True)
            intercept.abort()
    ctx.route('**/*', confine)
    samples, journal = [], []
    try:
        page = ctx.new_page()
        page.set_default_timeout(5000)
        check(page.goto(url).status == 200 and page.url == url, 'initial page')
        button = page.get_by_role('button', name='Queue', exact=True)
        if traced:
            button.evaluate("""b => b.addEventListener('click', e => {
                performance.mark(e.isTrusted ? 'driver' : 'script');
            }, true)""")
        def sample():
            samples.append(int(page.locator('output').inner_text()))
            pipe.send('sample')
            journal.append(receive(pipe))
        def click():
            if route == 'driver':
                button.click()
            else:
                button.evaluate('b => b.click()')
            check(page.evaluate("typeof pending === 'function'"), 'missing queued work')
        def stop():
            page.evaluate('stopWork()')
            check(page.evaluate('stopped'), 'stop was not applied')
        def flush():
            mode = 'queued' if order in ('cancel-on-close', 'apply-on-close') else order
            page.evaluate('mode => flushWork(mode)', mode)
        sample()
        click()
        sample()
        if order in ('stop-first', 'stale'):
            stop()
        flush()
        sample()
        if order == 'commit-first':
            stop()
        click()
        flush()
        sample()
        if order not in ('stop-first', 'stale', 'commit-first'):
            stop()
        marks = page.evaluate("performance.getEntriesByType('mark').map(m => m.name)")
    finally:
        ctx.close()
    check(not blocked, 'unexpected network destination')
    return samples, journal, marks

def trial(browser, occurrence, route, order, traced, *, before_drain=None, exercise_fn=None, terminal_path=None):
    ctx = mp.get_context('spawn')
    pipe, child = ctx.Pipe()
    disposition = 'apply' if order == 'apply-on-close' else 'cancel'
    worker = ctx.Process(target=serve, args=(child, occurrence, disposition, terminal_path))
    worker.start()
    child.close()
    try:
        port = receive(pipe)
        url = f'http://127.0.0.1:{port}/{occurrence}/'
        run = exercise if exercise_fn is None else exercise_fn
        samples, events, marks = run(browser, url, pipe, route, order, traced)
        if before_drain is not None:
            before_drain()
            # This separate sample is taken after the callback returns but
            # while the server is still holding the pending operation.
            pipe.send('sample')
            events.append(receive(pipe))
        pipe.send('close')
        events.append(receive(pipe))
        worker.join(8)
        check(worker.exitcode == 0, 'missing normal server exit')
    finally:
        pipe.close()
        if worker.is_alive():
            worker.kill()
            worker.join(5)
    first, replay, shown, last = CASES[order]
    final = {'cancel-on-close': 'QC', 'apply-on-close': 'QA'}.get(order, replay)
    expected = ['', '', first, replay]
    if before_drain is not None:
        expected.append(replay)
    check(events == expected + [final], 'unexpected server events')
    if terminal_path is not None:
        verify_terminal(terminal_path, occurrence, disposition, final)
    check(samples == [0, 0, shown, last], 'unexpected displayed state')
    check(marks == ([route, route] if traced else []), 'unexpected delivery trace')
    return dict(occurrence=occurrence, route=route, order=order, traced=traced,
                samples=samples, events=events, marks=marks, server_exit=worker.exitcode)

def main(engine):
    check(engine in ('chrome', 'firefox', 'webkit'), 'unknown engine')
    rows = []
    plan = [(uuid.uuid4().hex, route, order, traced) for traced in (False, True)
            for route in ('driver', 'script') for order in CASES]
    print('PLAN', json.dumps(plan), flush=True)
    with sync_playwright() as pw:
        for traced in (False, True):
            browser = (pw.chromium.launch(channel='chrome', chromium_sandbox=True)
                       if engine == 'chrome' else getattr(pw, engine).launch())
            try:
                if not traced:
                    build = browser.version
                check(browser.version == build, 'engine changed')
                for item in plan:
                    if item[-1] == traced:
                        row = trial(browser, *item)
                        rows.append(row)
                        print('CASE', json.dumps(row), flush=True)
            finally:
                browser.close()
            check(not browser.is_connected(), 'connection still open')
    n = 2 * len(CASES)
    for a, b in zip(rows[:n], rows[n:], strict=True):
        check(all(a[k] == b[k] for k in ('route','order','samples','events','server_exit')),
              'trace changed behavior')
    report = dict(engine=engine, build=build, playwright=version('playwright'),
                  fixture=hashlib.sha256(PAGE.encode()).hexdigest(), rows=rows)
    Path('report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print('PASS', engine, build, report['playwright'], report['fixture'], n, 'matched pairs')

if __name__ == '__main__':
    main(sys.argv[1])
