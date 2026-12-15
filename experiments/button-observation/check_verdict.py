"""Refuse a clean result on ambiguous, unsuccessful or missing wait evidence."""
from tree_trial import validate_scope, SCOPE_BUDGET, WORKER_BUDGET, JOIN_BUDGET, DRAIN_BUDGET, CLEANUP_BUDGET

def main():
    if SCOPE_BUDGET <= WORKER_BUDGET + JOIN_BUDGET + DRAIN_BUDGET + CLEANUP_BUDGET:
        raise AssertionError('supervisor could lose its cleanup window')
    good = dict(empty_wait_set=True, supervisor_exit=0, worker_exit=0,
                adopted_exit_codes=[0, 0])
    validate_scope(good)
    validate_scope({**good, 'adopted_exit_codes': []})
    cases = [('empty_wait_set', 1), ('empty_wait_set', False),
             ('worker_exit', None), ('worker_exit', False), ('worker_exit', -9),
             ('supervisor_exit', 1), ('adopted_exit_codes', [0, 7]),
             ('adopted_exit_codes', [-9]), ('adopted_exit_codes', [False]),
             ('adopted_exit_codes', None)]
    for key, value in cases:
        try:
            validate_scope({**good, key: value})
        except AssertionError:
            continue
        raise AssertionError('unsound receipt accepted: ' + key)
    print('PASS 10 rejected lifetime receipts and 2 positives')

if __name__ == '__main__':
    main()
