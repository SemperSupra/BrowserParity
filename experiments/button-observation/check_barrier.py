"""Verify that the worker stays queued through the retirement callback."""
from unittest.mock import patch
import effect_lab

def preset(browser, url, pipe, route, order, traced):
    from http.client import HTTPConnection
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    client = HTTPConnection('127.0.0.1', parts.port, timeout=3)
    try:
        client.request('POST', parts.path + 'queue', b'increment')
        effect_lab.check(client.getresponse().status == 202, 'missing queue')
    finally:
        client.close()
    return [0, 0, 0, 0], ['', '', 'Q', 'Q'], []

def main():
    with patch.object(effect_lab, 'exercise', preset):
        for order, expected in [('cancel-on-close', 'QC'), ('apply-on-close', 'QA')]:
            calls = []
            row = effect_lab.trial(None, 'control', 'driver', order, False,
                                   before_drain=lambda: calls.append('done'))
            effect_lab.check(calls == ['done'], 'barrier count')
            effect_lab.check(row['events'] == ['', '', 'Q', 'Q', 'Q', expected], 'wrong order')
        def refuse():
            raise RuntimeError('missing exit')
        try:
            effect_lab.trial(None, 'control', 'driver', 'apply-on-close', False,
                             before_drain=refuse)
        except RuntimeError as err:
            effect_lab.check(str(err) == 'missing exit', 'wrong failure')
        else:
            raise AssertionError('missing retirement evidence accepted')
    print('PASS queue barrier: cancel, apply and refused exit')
if __name__ == '__main__':
    main()
