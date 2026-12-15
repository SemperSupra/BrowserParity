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
    # Observe the real controller commands and replies, independently of
    # the trial's returned fields. A pre-exit sample can also contain Q.
    trace = []
    receive = effect_lab.receive

    def observe_receive(pipe):
        value = receive(pipe)
        if isinstance(value, int):
            send = pipe.send
            def observe_send(command):
                trace.append(command)
                send(command)
            pipe.send = observe_send
        else:
            trace.append(value)
        return value

    with patch.object(effect_lab, 'exercise', preset), patch.object(effect_lab, 'receive', observe_receive):
        for order, expected in [('cancel-on-close', 'QC'), ('apply-on-close', 'QA')]:
            trace.clear()
            row = effect_lab.trial(None, 'control', 'driver', order, False,
                                   before_drain=lambda: trace.append('exit'))
            effect_lab.check(trace == ['exit', 'sample', 'Q', 'close', expected], 'wrong barrier order')
            effect_lab.check(row['events'] == ['', '', 'Q', 'Q', 'Q', expected], 'wrong journal')

        trace.clear()
        def refuse():
            trace.append('refuse')
            raise RuntimeError('missing exit')
        try:
            effect_lab.trial(None, 'control', 'driver', 'apply-on-close', False,
                             before_drain=refuse)
        except RuntimeError as err:
            effect_lab.check(str(err) == 'missing exit', 'wrong failure')
            effect_lab.check(trace == ['refuse'], 'continued after missing exit')
        else:
            raise AssertionError('missing retirement evidence accepted')
    print('PASS queue barrier: cancel, apply and refused exit')
if __name__ == '__main__':
    main()
