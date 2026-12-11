"""Compare input, a fixture effect event, and settlement of the same revision."""

import json
from importlib.metadata import version


PLAYWRIGHT_VERSION = "1.62.0"
CHROMIUM_VERSION = "151.0.7922.34"
PAGE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Effect witness fixture</title></head>
<body>
<main data-effect="{effect}" data-settle="{settle}">
<button type="button">Apply fixture change</button>
<output data-revision="{settled_revision}">{marker}</output>
</main>
<script>{script}</script>
</body>
</html>"""

FIXTURE_SCRIPT = """
(() => {
    const app = document.querySelector("main");
    const button = app.querySelector("button");
    const output = app.querySelector("output");
    const observedRevisions = [];
    let trustedClicks = 0;
    let revision = 0;

    document.addEventListener("click", event => {
        if (event.isTrusted && event.target === button) trustedClicks += 1;
    }, { capture: true });
    app.addEventListener("fixture-revision-changed", event => {
        observedRevisions.push(event.detail);
    });

    button.addEventListener("click", () => {
        if (app.dataset.effect !== "yes") return;
        revision += 1;
        app.dispatchEvent(new CustomEvent("fixture-revision-changed", { detail: revision }));
        if (app.dataset.settle === "yes") {
            output.dataset.revision = String(revision);
            output.textContent = "Settled";
        }
    });

    globalThis.readFixtureWitness = () => ({
        trusted_clicks: trustedClicks,
        revision,
        observed_revisions: [...observedRevisions],
        settled_marker: output.textContent === "Settled",
        settled_revision: output.dataset.revision === "" ? null : Number(output.dataset.revision),
    });
})();
"""

CASES = {
    "fresh_effect_and_settle": {
        "effect": "yes", "settle": "yes", "settled_revision": "", "marker": "Pending"
    },
    "preexisting_marker_no_effect": {
        "effect": "no", "settle": "no", "settled_revision": "0", "marker": "Settled"
    },
    "fresh_effect_missing_settle": {
        "effect": "yes", "settle": "no", "settled_revision": "", "marker": "Pending"
    },
}


def interpret(before, after):
    if after["trusted_clicks"] != before["trusted_clicks"] + 1:
        return "UNKNOWN"

    if (after["revision"] == before["revision"]
            and after["observed_revisions"] == before["observed_revisions"]):
        return "NO_CURRENT_EFFECT"

    fresh_revision = before["revision"] + 1
    if (after["revision"] == fresh_revision
            and after["observed_revisions"] == [*before["observed_revisions"], fresh_revision]
            and after["settled_marker"]
            and after["settled_revision"] == fresh_revision):
        return "CONFIRMED"

    return "UNKNOWN"


def run_case(browser, configuration):
    page_requests = 0

    def count_request(_request):
        nonlocal page_requests
        page_requests += 1

    context = browser.new_context(offline=True, service_workers="block")
    try:
        page = context.new_page()
        page.on("request", count_request)
        page.set_content(PAGE.format(script=FIXTURE_SCRIPT, **configuration), wait_until="load")
        before = page.evaluate("() => globalThis.readFixtureWitness()")
        page.get_by_role("button", name="Apply fixture change", exact=True).click()
        after = page.evaluate("() => globalThis.readFixtureWitness()")
    finally:
        context.close()

    return {
        "driver_click_calls": 1,
        "page_requests": page_requests,
        "before": before,
        "after": after,
        "marker_only_accepts": after["settled_marker"],
        "occurrence_outcome": interpret(before, after),
    }


def check_cases(cases):
    positive = cases["fresh_effect_and_settle"]
    stale = cases["preexisting_marker_no_effect"]
    unsettled = cases["fresh_effect_missing_settle"]
    return {
        "one_driver_call_and_one_observed_input_per_case": all(
            case["driver_click_calls"] == 1
            and case["before"]["trusted_clicks"] == 0
            and case["after"]["trusted_clicks"] == 1
            for case in cases.values()
        ),
        "fresh_effect_with_matching_settlement_confirms": (
            positive["before"]["observed_revisions"] == []
            and positive["before"]["settled_revision"] is None
            and positive["after"]["observed_revisions"] == [1]
            and positive["after"]["settled_revision"] == 1
            and positive["occurrence_outcome"] == "CONFIRMED"
        ),
        "preexisting_marker_is_insufficient": (
            stale["before"]["settled_marker"]
            and stale["marker_only_accepts"]
            and stale["before"]["revision"] == stale["after"]["revision"] == 0
            and stale["after"]["observed_revisions"] == []
            and stale["occurrence_outcome"] == "NO_CURRENT_EFFECT"
        ),
        "observed_effect_without_settlement_stays_unknown": (
            unsettled["after"]["observed_revisions"] == [1]
            and not unsettled["marker_only_accepts"]
            and unsettled["after"]["settled_revision"] is None
            and unsettled["occurrence_outcome"] == "UNKNOWN"
        ),
        "no_page_network_requests": all(case["page_requests"] == 0 for case in cases.values()),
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
            cases = {name: run_case(browser, config) for name, config in CASES.items()}
        finally:
            browser.close()

    checks = check_cases(cases)
    passed = all(checks.values())
    receipt = {
        "classification": "REAL_BROWSER_OWNED_SYNTHETIC",
        "scope": "Offline static HTML and a fixture-local event witness",
        "playwright": actual_playwright,
        "chromium": actual_chromium,
        "cases": cases,
        "checks": checks,
        "passed": passed,
    }
    print("OCCURRENCE_WITNESS_RECEIPT=" + json.dumps(receipt, sort_keys=True))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
