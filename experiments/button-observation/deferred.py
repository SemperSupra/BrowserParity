"""Compare click delivery with deferred application commits on a synthetic page."""
import hashlib
import json
from pathlib import Path
import sys
from importlib.metadata import version
from playwright.sync_api import sync_playwright

PAGE = """<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'">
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
    await window.recordEffect();
    output.value = String(Number(output.value) + 1);
  };
});
window.stopWork = () => { stopped = true; };
window.flushWork = async stale => {
  const work = pending;
  pending = null;
  await work(stale);
};
</script>"""

def check(ok, label):
    if not ok:
        raise AssertionError(label)

def trial(browser, route, order, traced):
    ctx = browser.new_context(offline=True)
    effects = []
    try:
        page = ctx.new_page()
        page.set_default_timeout(5000)
        page.expose_function('recordEffect', lambda: effects.append('commit'))
        page.set_content(PAGE)
        button = page.get_by_role('button', name='Queue', exact=True)
        if traced:
            button.evaluate("""b => b.addEventListener('click', e => {
                performance.mark(e.isTrusted ? 'driver' : 'script');
            }, true)""")
        samples = []
        def sample():
            visible = int(page.locator('output').inner_text())
            check(visible == len(effects), 'observer and visible count disagree')
            samples.append(visible)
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
            page.evaluate('mode => flushWork(mode)', order)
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
        if order in ('early-replay', 'unguarded'):
            stop()
        marks = page.evaluate("performance.getEntriesByType('mark').map(m => m.name)")
        check(marks == ([route, route] if traced else []), 'unexpected delivery trace')
        expected = int(order != 'stop-first')
        expected_final = expected + int(order == 'unguarded')
        check(samples == [0, 0, expected, expected_final], 'unexpected commit sequence')
    finally:
        ctx.close()
    check(len(effects) == expected_final, 'late callback at close')
    return dict(route=route, order=order, traced=traced, samples=samples,
                delivered=marks, after_close=len(effects))

def main(engine):
    check(engine in ('chrome', 'firefox', 'webkit'), 'unknown engine')
    rows = []
    with sync_playwright() as pw:
        for traced in (False, True):
            browser = (pw.chromium.launch(channel='chrome', chromium_sandbox=True)
                       if engine == 'chrome' else getattr(pw, engine).launch())
            try:
                if not traced:
                    build = browser.version
                check(browser.version == build, 'engine changed')
                for route in ('driver', 'script'):
                    for order in ('stop-first', 'commit-first', 'stale', 'early-replay', 'unguarded'):
                        row = trial(browser, route, order, traced)
                        rows.append(row)
                        print('CASE', json.dumps(row), flush=True)
            finally:
                browser.close()
            check(not browser.is_connected(), 'connection still open')
    for a, b in zip(rows[:10], rows[10:], strict=True):
        check(all(a[k] == b[k] for k in ('route','order','samples','after_close')),
              'trace changed behavior')
    report = dict(engine=engine, build=build, playwright=version('playwright'),
                  fixture=hashlib.sha256(PAGE.encode()).hexdigest(), rows=rows)
    Path('report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print('PASS', engine, build, report['playwright'], report['fixture'], '10 matched pairs')

if __name__ == '__main__':
    main(sys.argv[1])
