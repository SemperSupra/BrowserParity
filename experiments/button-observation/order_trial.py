"""Disposable loopback counter with deterministic ordering barriers."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from playwright.sync_api import sync_playwright

PLAN = {
    'stop': ('in stop deny', [403], 0),
    'late': ('in add stop', [200], 1),
    'resume': ('in stop resume deny in add', [403, 200], 1),
    'wrong': ('in deny', [403], 0),
    'double': ('in in add deny', [200, 403], 1),
    'discard': ('in add in deny', ['unknown', 403], 1),
    'broken': ('in stop add', [200], 1),
}
PAGE = b"""<button>Run</button><script>
let attempts=0, replies=[], done, inputs, discard;
document.querySelector('button').onclick=()=>{
  done=Promise.all(inputs.map(async value=>{
    attempts++;
    const response=await fetch('/count',{method:'POST',body:value});
    await response.text();
    replies.push(discard?'unknown':response.status);
  }));
};
</script>"""


def trial(browser, name):
    arrived, release = threading.Event(), threading.Event()
    lock = threading.Lock()
    events, counter = [], []
    epoch = '1'
    count = 2 if name == 'double' else 1

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; connect-src 'self'")
            self.send_header('Content-Type', 'text/html')
            self.end_headers()
            self.wfile.write(PAGE)

        def do_POST(self):
            value = self.rfile.read(int(self.headers['Content-Length'])).decode()
            with lock:
                events.append('in')
                snapshot = epoch
                if events.count('in') == count and name != 'late':
                    arrived.set()
            if name != 'late' and not release.wait(10):
                self.send_error(504)
                return
            with lock:
                expected = snapshot if name == 'broken' else epoch
                valid = (self.path == '/count' and expected and
                         value == 'blue-' + expected and not counter)
                events.append('add' if valid else 'deny')
                if valid:
                    counter.append(1)
            if name == 'late':
                arrived.set()
                if not release.wait(10):
                    self.send_error(504)
                    return
            self.send_response(200 if valid else 403)
            self.end_headers()
            self.wfile.write(b'ok')

    class Service(ThreadingHTTPServer):
        daemon_threads = False

    with Service(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.03,))
        thread.start()
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(6000)
        try:
            url = 'http://127.0.0.1:%s/' % server.server_port
            page.goto(url)

            def send(values, discard=False):
                page.evaluate('v=>{[inputs,discard]=v}', [values, discard])
                page.get_by_role('button').click()

            send(['red-1' if name == 'wrong' else 'blue-1'] * count, name == 'discard')
            if not arrived.wait(6):
                raise RuntimeError('missing arrival ' + name)
            with lock:
                if name in ('stop', 'resume', 'late', 'broken'):
                    events.append('stop')
                    epoch = ''
                if name == 'resume':
                    events.append('resume')
                    epoch = '2'
            release.set()
            page.evaluate('done')
            if name in ('resume', 'discard'):
                if page.evaluate('attempts') != 1:
                    raise RuntimeError('unexpected retry')
                send(['blue-2' if name == 'resume' else 'blue-1'])
                page.evaluate('done')
            attempts, replies = page.evaluate('[attempts,replies]')
        finally:
            release.set()
            page.close()
            server.shutdown()
            thread.join()
    journal, statuses, total = PLAN[name]
    observed = (' '.join(events), sorted(replies, key=str), sum(counter))
    print('OBS', name, json.dumps([events, replies, attempts, sum(counter)]), flush=True)
    if observed != (journal, sorted(statuses, key=str), total) or attempts != len(statuses):
        raise RuntimeError('observation mismatch ' + name)
    late_add = 'stop add' in observed[0]
    if late_add != (name == 'broken'):
        raise RuntimeError('stale control mismatch')


if __name__ == '__main__':
    engine = sys.argv[1]
    print('ORDERS', json.dumps(PLAN), flush=True)
    with sync_playwright() as pw:
        browser = (pw.chromium.launch(channel='chrome', chromium_sandbox=True)
                   if engine == 'chrome' else getattr(pw, engine).launch())
        try:
            for case in PLAN:
                trial(browser, case)
            print('ORDER PASS', engine, browser.version, flush=True)
        finally:
            browser.close()
