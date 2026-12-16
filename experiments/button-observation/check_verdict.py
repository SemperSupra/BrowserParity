"""Refuse a clean result on ambiguous, unsuccessful or missing wait evidence."""
import hashlib
import itertools
import io
import os
import tempfile
import json
from pathlib import Path
import re
import sys
import tarfile
from effect_lab import check, unique_object, verify_terminal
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

def retain_report(report_path, archive_path):
    report_path = Path(report_path)
    check(not report_path.is_symlink() and report_path.is_file(),
          'report is not an ordinary retained file')
    root = report_path.parent
    report = json.loads(report_path.read_bytes(), object_pairs_hook=unique_object)
    rows = report['rows']
    expected = set(itertools.product((False, True), ('driver', 'script'),
                                     ('cancel-on-close', 'apply-on-close')))
    check(len(rows) == len(expected), 'wrong trial count')
    seen, directories, receipts = set(), set(), set()
    wrapped_by_pair = {}
    for row in rows:
        key = (row['traced'], row['route'], row['order'])
        check(type(row['traced']) is bool and key in expected, 'wrong or repeated matrix cell')
        expected.remove(key)
        occurrence = row['occurrence']
        check(re.fullmatch(r'[0-9a-f]{32}', occurrence) and occurrence not in seen,
              'invalid or repeated occurrence')
        seen.add(occurrence)
        rel = row['terminal_receipt']
        check(re.fullmatch(r'terminal-[a-z0-9_]{8}/' + occurrence + r'\.json', rel),
              'invalid retained receipt path')
        path = root / rel
        check(not path.parent.is_symlink() and not path.is_symlink() and path.is_file(),
              'receipt is not an ordinary retained file')
        directories.add(path.parent)
        receipts.add(path)
        validate_scope(row)
        # Recheck the controller's visible and retirement claims before
        # marking the archive verified; these are not independent witnesses.
        for field in ('root_live_before_close', 'disconnected', 'browser_exited',
                      'launcher_exited', 'child_set_restored', 'root_exit_before_drain'):
            check(row.get(field) is True, 'invalid root evidence: ' + field)
        samples = row.get('samples')
        check(type(samples) is list and len(samples) == 4 and
              all(type(value) is int and value == 0 for value in samples),
              'unexpected displayed state')
        check(row.get('marks') == ([row['route'], row['route']] if row['traced'] else []),
              'unexpected delivery trace')
        wrapped = row.get('wrapped')
        check(type(wrapped) is bool, 'invalid wrapper observation')
        pair = (row['route'], row['order'])
        check(wrapped_by_pair.setdefault(pair, wrapped) == wrapped, 'trace changed wrapper')
        check(type(row['server_exit']) is int and row['server_exit'] == 0, 'bad server exit')
        policy = 'apply' if row['order'] == 'apply-on-close' else 'cancel'
        final = 'QA' if policy == 'apply' else 'QC'
        check(row['events'] == ['', '', 'Q', 'Q', 'Q', final], 'wrong terminal events')
        verify_terminal(path, occurrence, policy, final)
    check(not expected and len(directories) == 1, 'incomplete or split matrix')
    check(set(next(iter(directories)).iterdir()) == receipts, 'unexpected retained files')
    # The job uses a trusted disposable directory; no concurrent writers are admitted.
    with tarfile.open(archive_path, 'x:gz') as archive:
        archive.add(report_path, arcname='report.json', recursive=False)
        for path in sorted(receipts):
            archive.add(path, arcname=str(path.relative_to(root)), recursive=False)
    print('PASS retained report + 8 receipts', hashlib.sha256(Path(archive_path).read_bytes()).hexdigest())

def retain_partial(root, archive_path):
    # Only the owned synthetic receipt schema is permitted; never retain an
    # unverified report, arbitrary file, name, or diagnostic payload.
    root = Path(root)
    files = {}
    rejected = 0
    directories = list(itertools.islice(root.glob('terminal-*'), 2))
    if len(directories) == 1:
        directory = directories[0]
        if (directory.is_symlink() or not directory.is_dir() or
                not re.fullmatch(r'terminal-[a-z0-9_]{8}', directory.name)):
            rejected += 1
        else:
            entries = list(itertools.islice(directory.iterdir(), 10))
            if len(entries) > 9:
                rejected += 1  # overflow; no arbitrary subset retained
            else:
                for path in entries:
                    try:
                        check(not path.is_symlink() and path.is_file() and
                              re.fullmatch(r'[0-9a-f]{32}\.json', path.name),
                              'not a terminal receipt')
                        with path.open('rb') as stream:
                            raw = stream.read(4097)
                        check(len(raw) <= 4096, 'oversize receipt')
                        observed = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object)
                        check(type(observed) is dict and
                              set(observed) == {'occurrence', 'events', 'disposition'} and
                              observed['occurrence'] == path.stem and
                              observed['disposition'] in ('apply', 'cancel') and
                              isinstance(observed['events'], str) and
                              re.fullmatch(r'[AQCR]{0,16}', observed['events']),
                              'not bounded synthetic receipt data')
                        files[str(path.relative_to(root))] = raw
                    except (AssertionError, OSError, UnicodeError, ValueError, TypeError):
                        rejected += 1
    elif directories:
        rejected += 1
    if len(files) > 8:
        files.clear()
        rejected += 1
    manifest = dict(grade='PARTIAL_TERMINAL_RECEIPTS_ONLY',
                    retained=len(files), rejected=rejected,
                    complete_matrix=False)
    files['partial.json'] = (json.dumps(manifest, sort_keys=True) + '\n').encode()
    archive_path = Path(archive_path)
    fd, staged = tempfile.mkstemp(prefix='.partial-', dir=archive_path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            with tarfile.open(fileobj=stream, mode='w:gz') as archive:
                for name, raw in sorted(files.items()):
                    member = tarfile.TarInfo(name)
                    member.size = len(raw)
                    archive.addfile(member, io.BytesIO(raw))
            stream.flush()
            os.fsync(stream.fileno())
        os.link(staged, archive_path)
    finally:
        os.unlink(staged)
    print('PARTIAL', manifest)

if __name__ == '__main__':
    if len(sys.argv) == 1:
        main()
    elif len(sys.argv) == 3:
        retain_report(*sys.argv[1:])
    elif len(sys.argv) == 4 and sys.argv[1] == '--partial':
        retain_partial(*sys.argv[2:])
    else:
        raise SystemExit('usage: check_verdict.py [report.json evidence.tar.gz | --partial root archive]')
