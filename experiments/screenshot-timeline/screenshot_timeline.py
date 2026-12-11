"""Measure whether screenshot preparation advances an owned page animation."""

import json
from importlib.metadata import version


PLAYWRIGHT_VERSION = "1.62.0"
CHROMIUM_VERSION = "151.0.7922.34"
PAGE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Screenshot timeline fixture</title></head>
<body><main>Owned animation fixture</main></body>
</html>"""

INITIALIZE_ANIMATION = """async () => {
    const target = document.querySelector("main");
    const animation = target.animate([{ opacity: 1 }, { opacity: 1 }], {
        duration: 60000,
        fill: "both",
    });
    animation.pause();
    animation.currentTime = 1000;
    await animation.ready;
    globalThis.fixtureAnimation = animation;
    return animation.currentTime;
}"""


def run_lane(browser, animations):
    screenshot_attempts = 0
    page_requests = 0

    def count_request(_request):
        nonlocal page_requests
        page_requests += 1

    context = browser.new_context(offline=True, service_workers="block")
    try:
        page = context.new_page()
        page.on("request", count_request)
        page.set_content(PAGE, wait_until="load")
        before_ms = page.evaluate(INITIALIZE_ANIMATION)
        if animations is not None:
            screenshot_attempts += 1
            page.screenshot(animations=animations, caret="initial")
        after_ms = page.evaluate("() => globalThis.fixtureAnimation.currentTime")
    finally:
        context.close()

    return {
        "animations": animations,
        "caret": "initial" if animations is not None else None,
        "before_ms": before_ms,
        "after_ms": after_ms,
        "screenshot_attempts": screenshot_attempts,
        "page_requests": page_requests,
    }


def check_lanes(lanes):
    return {
        "all_lanes_start_at_1000_ms": all(lane["before_ms"] == 1000 for lane in lanes.values()),
        "no_capture_preserves_timeline": lanes["no_capture"]["after_ms"] == 1000,
        "animations_allow_preserves_timeline": lanes["allow"]["after_ms"] == 1000,
        "animations_disabled_finishes_timeline": lanes["disabled"]["after_ms"] == 60000,
        "expected_screenshot_attempts": [
            lanes[name]["screenshot_attempts"] for name in ("no_capture", "allow", "disabled")
        ] == [0, 1, 1],
        "no_page_network_requests": all(lane["page_requests"] == 0 for lane in lanes.values()),
    }


def main():
    actual_playwright = version("playwright")
    if actual_playwright != PLAYWRIGHT_VERSION:
        raise SystemExit(f"Playwright {PLAYWRIGHT_VERSION} required, found {actual_playwright}")

    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            actual_chromium = browser.version
            if actual_chromium != CHROMIUM_VERSION:
                raise SystemExit(f"Chromium {CHROMIUM_VERSION} required, found {actual_chromium}")
            lanes = {
                "no_capture": run_lane(browser, None),
                "allow": run_lane(browser, "allow"),
                "disabled": run_lane(browser, "disabled"),
            }
        finally:
            browser.close()

    checks = check_lanes(lanes)
    passed = all(checks.values())
    receipt = {
        "classification": "REAL_BROWSER_OWNED_SYNTHETIC",
        "scope": "Offline static HTML and one paused finite animation",
        "playwright": actual_playwright,
        "chromium": actual_chromium,
        "lanes": lanes,
        "checks": checks,
        "passed": passed,
    }
    print("SCREENSHOT_TIMELINE_RECEIPT=" + json.dumps(receipt, sort_keys=True))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
