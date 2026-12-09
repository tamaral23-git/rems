"""Schema-bound repository dispatch; no process-global backend selection."""
from . import measurement_repository as legacy, compact_repository as compact

INDEXES = {
    'observations_stream_id': ('stream_id', 'observation_id'),
    'observations_stream_reception': ('stream_id', 'received_at_ms'),
    'observations_stream_time': ('stream_id', 'observed_at_ms'),
}
COMPACT_TABLES = {'compact_schema_version', 'measurement_streams', 'observation_quality', 'observations'}


def architecture(db, *, allow_empty=False):
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if names & COMPACT_TABLES:
        if 'samples' in names or not COMPACT_TABLES <= names:
            raise ValueError('mixed or incomplete measurement schema')
        if [r[0] for r in db.execute('SELECT version FROM compact_schema_version')] != [1]:
            raise ValueError('unsupported compact schema version')
        return 'compact'
    if 'samples' in names:
        return 'legacy'
    if allow_empty and not (names - {'sqlite_sequence'}):
        return None
    raise ValueError('missing measurement schema')


def validate(db, expected, *, allow_empty=False):
    if expected not in ('legacy', 'compact'):
        raise ValueError('repository must be legacy or compact')
    actual = architecture(db, allow_empty=allow_empty)
    if actual != expected and not (actual is None and expected == 'legacy'):
        raise ValueError(f'repository mismatch: configured {expected}, database {actual}')
    if actual == 'compact':
        indexes = {r[1]: r for r in db.execute('PRAGMA index_list(observations)')}
        for name, columns in INDEXES.items():
            if name not in indexes or indexes[name][4] or tuple(r[2] for r in db.execute(f'PRAGMA index_info({name})')) != columns:
                raise ValueError(f'missing or invalid compact index: {name}')
    return actual


def _dispatch(name):
    def call(db, *args, **kwargs):
        backend = compact if architecture(db) == 'compact' else legacy
        if backend is compact and name == 'insert_many':
            if not db.in_transaction:
                db.execute('PRAGMA foreign_keys=ON')
            if not db.execute('PRAGMA foreign_keys').fetchone()[0]:
                raise ValueError('compact writes require foreign keys enabled before transaction')
        return getattr(backend, name)(db, *args, **kwargs)
    return call


for _name in ('insert_many', 'latest_by_stream', 'history', 'energy_counter_history',
              'latest_environment_observation', 'environment_history', 'meter_observations',
              'relay_history', 'latest_relay', 'recovery_counter_values',
              'latest_reception_by_device', 'latest_meter_reception'):
    globals()[_name] = _dispatch(_name)
