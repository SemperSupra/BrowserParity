"""Synthetic button semantics. No visits to external pages or persistent profiles."""
import hashlib
import json
from pathlib import Path
import sys
from importlib.metadata import version
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

HTML = """<!doctype html><meta charset=utf-8>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<style>#tile{width:64px;height:64px;background:#224466}#tile.changed{background:#ffcc00}#tile.repeated{background:#cc0055}</style>
<button id="apply">Apply once</button><output id="count">0</output><div id="tile"></div>
<script>
const button = document.querySelector('#apply');
const output = document.querySelector('#count');
const tile = document.querySelector('#tile');
let applied = false;
button.addEventListener('click', () => {
  if (applied && !button.hasAttribute('data-repeat')) return;
  applied = true;
  output.textContent = String(Number(output.textContent) + 1);
  tile.className = output.textContent === '1' ? 'changed' : 'repeated';
});
</script>"""

def require(value, label):
    if not value:
        raise AssertionError(label)

def paint(page):
    return hashlib.sha256(page.locator('#tile').screenshot(timeout=5000)).hexdigest()

def trial(browser, route, disabled, observed, repeat):
    context = browser.new_context(offline=True, viewport={'width': 640, 'height': 480})
    try:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.set_content(HTML)
        button = page.get_by_role('button', name='Apply once', exact=True)
        require(button.is_visible() and page.locator('#count').inner_text() == '0', 'start')
        button.evaluate('(b, flag) => b.disabled = flag', disabled)
        require(button.is_disabled() == disabled, 'disabled state')
        if repeat:
            button.evaluate("b => b.setAttribute('data-repeat', '')")
        if observed:
            button.evaluate("""b => b.addEventListener('click', e => {
                performance.mark(e.isTrusted ? 'native-click' : 'script-click');
            }, {capture: true})""")
        pixels = [paint(page)]
        counts = [0]
        for _ in range(2):
            if route == 'driver':
                try:
                    button.click(timeout=1000 if disabled else 5000)
                except PlaywrightTimeoutError:
                    if not disabled or not button.is_disabled():
                        raise
                else:
                    require(not disabled, 'driver unexpectedly accepted disabled button')
            else:
                button.evaluate('b => b.click()')
            counts.append(int(page.locator('#count').inner_text()))
            pixels.append(paint(page))
        expected = int(not disabled)
        require(counts == [0, expected, expected * (1 + int(repeat))], 'unexpected effect count')
        require((pixels[0] != pixels[1]) == bool(expected) and (pixels[1] != pixels[2]) == (repeat and not disabled),
                'rendered effect disagreement')
        marks = page.evaluate("performance.getEntriesByType('mark').map(e => e.name)")
        label = 'native-click' if route == 'driver' else 'script-click'
        require(marks == ([label, label] if observed and not disabled else []), 'click trace')
        return dict(repeat=repeat, route=route, disabled=disabled, observed=observed, counts=counts,
                    marks=marks, pixels=pixels)
    finally:
        context.close()

def main(engine):
    require(engine in ('chrome', 'firefox', 'webkit'), 'unknown engine')
    rows = []
    with sync_playwright() as pw:
        for observed in (False, True):
            browser = (pw.chromium.launch(channel='chrome', chromium_sandbox=True)
                       if engine == 'chrome' else getattr(pw, engine).launch())
            try:
                if not observed:
                    build = browser.version
                require(browser.version == build, 'version changed')
                for route in ('driver', 'script'):
                    for disabled, repeat in ((False, False), (True, False), (False, True)):
                        row = trial(browser, route, disabled, observed, repeat)
                        rows.append(row)
                        print('CASE', json.dumps(row), flush=True)
            finally:
                browser.close()
            require(not browser.is_connected(), 'connection still open')
    for a, b in zip(rows[:6], rows[6:], strict=True):
        require(all(a[key] == b[key] for key in ('route','disabled','repeat','counts','pixels')),
                'observation changed result')
    report = dict(engine=engine, build=build, playwright=version('playwright'),
                  fixture=hashlib.sha256(HTML.encode()).hexdigest(), rows=rows)
    Path('report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print('PASS', engine, build, report['playwright'], report['fixture'], '6 matched pairs')

if __name__ == '__main__':
    main(sys.argv[1])
