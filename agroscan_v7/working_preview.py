"""Render a private preview from settled checkpoints; no inference or delivery."""

import argparse
from copy import deepcopy
from datetime import datetime
import os
from pathlib import Path
import re
import socket
import sqlite3
from zoneinfo import ZoneInfo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', required=True)
    parser.add_argument('--max-user', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--jurisdiction', choices=('RU',), help='Country explicitly selected for this private preview')
    args = parser.parse_args()
    if not re.fullmatch('[a-f0-9]{32}', args.case) or not re.fullmatch('[1-9][0-9]{0,19}', args.max_user):
        parser.error('invalid case or identity')
    def deny(*args, **kwargs):
        raise RuntimeError('Preview forbids network access')
    socket.socket.connect = socket.socket.connect_ex = deny
    from . import phenology, report, working_differential
    from .store import Store
    with sqlite3.connect('file:/run/agro-v7-pilot/state/data.sqlite?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        if not db.execute('SELECT 1 FROM admissions WHERE case_id=? AND identity=?',
                          (args.case, args.max_user)).fetchone():
            raise SystemExit('Case does not belong to this MAX identity')
        normalized = Store._checkpoint(db, args.case, 'NORMALIZING', None)
        observed = Store._checkpoint(db, args.case, 'OBSERVING', None)
        reasoning = Store._checkpoint(db, args.case, 'REASONING', None)
        result = deepcopy(Store._checkpoint(db, args.case, 'VALIDATING', None))
    if not all((normalized, observed, reasoning, result)):
        raise SystemExit('Settled diagnostic checkpoints are missing')
    if args.jurisdiction:
        normalized['recommendation_jurisdiction'] = args.jurisdiction
    if observed['data'] != result['observations']:
        raise SystemExit('This preview supports unprojected preliminary evidence only')
    projected = working_differential.build(normalized, observed['data'], reasoning['data'], result['quality_gate'])
    if projected is None:
        raise SystemExit('No supported working differential for this preview')
    result['working_differential'] = projected
    from . import decision_analysis
    analysis = decision_analysis.build(observed['data'], reasoning['data'], projected)
    if analysis:
        result['decision_analysis'] = analysis
    result['photo_assessment'] = phenology.select(normalized, observed['data'])
    label = datetime.now(ZoneInfo('Asia/Yekaterinburg')).strftime('%d.%m.%Y') + ' · Предпросмотр'
    pdf = report.render(args.case, 1, normalized, result, report_date=label, restricted=True)
    fd = os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(pdf)
    print('PRIVATE_PREVIEW_SAVED', args.out)
    print('No inference, quota changes, database writes or MAX delivery.')


if __name__ == '__main__':
    main()
