"""Offline synthetic storage demo: python -m agroscan_v7. No external calls."""
import json
from pathlib import Path
import tempfile
from .store import Store
from .worker import run_once


def main():
    with tempfile.TemporaryDirectory(prefix='agroscan-v7-offline-') as directory:
        store = Store.create(Path(directory).resolve() / 'v7.sqlite')
        case = store.accept(source='synthetic-fixture', message_id='demo-1',
                            payload={'text':'Синтетическая проверка очереди', 'photos':[]})
        run_once(store, {'NORMALIZING': lambda store, case: {
            'schema':'agro.v7.normalized/v1', 'synthetic':True,
            'missing_evidence':['photos', 'crop', 'context']}})
        restored = store.backup(Path(directory).resolve() / 'restore.sqlite')
        print(json.dumps({'version':'7.0.0.dev1', 'mode':'offline',
                          'case': restored.inspect(case), 'network_calls':0,
                          'note':'Stopped before inference; no diagnosis or PDF generated.'},
                         ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
