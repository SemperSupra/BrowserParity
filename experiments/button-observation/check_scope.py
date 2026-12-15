"""Exercise the bridge and orphan adoption without a browser."""
import os
from tree_trial import run_isolated
from effect_lab import check

class Journal:
    def __init__(self):
        self.index = 0

    def send(self, command):
        check(command == 'sample', 'unexpected command')
        self.index += 1

    def poll(self, timeout):
        return True

    def recv(self):
        return self.index

def stub(engine, item, url, samples, reply):
    for i in range(4):
        samples.send('sample')
        check(samples.recv() == i + 1, 'sample order')
    if os.fork() == 0:
        os._exit(7)
    reply.send(('fixture', {'events': [1, 2, 3, 4] if not item else [1, 2, 3, 3]}))

def main():
    server = Journal()
    result = run_isolated('fixture', (), None, server, stub)
    check(server.index == 4 and result == ('fixture', {'events': [1, 2, 3, 4]}, [7]), 'lost child status')
    try:
        run_isolated('fixture', ('drift',), None, Journal(), stub)
    except AssertionError as error:
        check(str(error) == 'worker and controller samples differ', 'unexpected rejection')
    else:
        raise AssertionError('sample mismatch accepted')
    print('PASS isolated bridge, adopted nonzero status retained')

if __name__ == '__main__':
    main()
