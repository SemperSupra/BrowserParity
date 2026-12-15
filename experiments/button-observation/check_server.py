"""Local protocol checks using synthetic loopback traffic only."""
import multiprocessing as mp
from http.client import HTTPConnection
from effect_lab import serve, receive, check

def main(disposition):
    ctx = mp.get_context('spawn')
    pipe, child = ctx.Pipe()
    worker = ctx.Process(target=serve, args=(child, 'trial', disposition))
    worker.start()
    child.close()
    try:
        port = receive(pipe)
        pipe.send('sample')
        check(receive(pipe) == '', 'initial state')
        for path, data, status, expected in [
            ('/trial/apply', b'increment', 200, 'A'),
            ('/trial/apply', b'increment', 200, 'AA'),
            ('/trial/other', b'increment', 409, 'AAR'),
            ('/different/apply', b'increment', 409, 'AARX'),
            ('/trial/apply', b'other', 409, 'AARXX'),
            ('/trial/queue', b'increment', 202, 'AARXXQ'),
        ]:
            client = HTTPConnection('127.0.0.1', port, timeout=3)
            try:
                client.request('POST', path, data)
                check(client.getresponse().status == status, 'unexpected status')
            finally:
                client.close()
            pipe.send('sample')
            check(receive(pipe) == expected, 'event order')
        pipe.send('close')
        check(receive(pipe) == ('AARXXQA' if disposition == 'apply' else 'AARXXQC'), 'final state')
        worker.join(8)
        check(worker.exitcode == 0, 'exit')
        print('PASS server controls')
    finally:
        pipe.close()
        if worker.is_alive():
            worker.kill()
            worker.join(5)

if __name__ == '__main__':
    main("cancel")
    main("apply")
