"""Experimental compact read repository; not wired into production.
Preserves legacy textual timestamp comparisons, including fractional seconds.
Caller owns connection and transaction; no database writes are performed.
"""
from .compact_schema import decode_timestamp, encode_timestamp

_PROJECTION = """WITH samples AS (
 SELECT observation_id AS id, observed_at_ms, received_at_ms, stream_id, device_id, room, metric, value, unit,
 rems_decode_timestamp(observed_at_ms) AS observed_at,
 rems_decode_timestamp(received_at_ms) AS received_at, source, label AS quality
 FROM observations JOIN measurement_streams USING(stream_id)
 JOIN observation_quality USING(quality_id)
) """

def _execute(db, sql, parameters=()):
    # Register on this connection only; does not modify the database.
    db.create_function('rems_decode_timestamp', 1, decode_timestamp, deterministic=True)
    # Native range is a conservative superset of the legacy lexical range.
    # Canonical whole-second text sorts before fractional text in the same second.
    import re
    bounds = []
    for match in re.finditer(r'observed_at(>=|<=|>)\?', sql):
        pos = sql[:match.start()].count('?')
        try:
            ms = encode_timestamp(parameters[pos])
        except (ValueError, TypeError):
            continue
        floor = ms // 1000 * 1000
        bounds.append((match.start(), match.end(), 'observed_at_ms>=?' if match[1] != '<=' else 'observed_at_ms<=?', floor if match[1] != '<=' else floor+999, pos))
    params = list(parameters)
    for start, end, predicate, value, pos in reversed(bounds):
        sql = sql[:start] + '(' + predicate + ' AND ' + sql[start:end] + ')' + sql[end:]
        params.insert(pos, value)
    return db.execute(_PROJECTION + sql, params)


def latest_by_stream(db):
    """Preserve legacy latest-by-insertion-ID semantics and row factory."""
    return _execute(db, '''SELECT s.id,s.device_id,s.room,s.metric,s.value,s.unit,s.observed_at,s.received_at,s.source,s.quality FROM samples s JOIN
        (SELECT device_id,metric,MAX((SELECT observation_id FROM observations o WHERE o.stream_id=m.stream_id ORDER BY observation_id DESC LIMIT 1)) AS latest_id FROM measurement_streams m GROUP BY device_id,metric) l
        ON s.id=l.latest_id ORDER BY s.device_id,s.metric''').fetchall()


def history(db, device_id, metric, cutoff):
    """Preserve legacy API ordering, inclusive cutoff and row limit."""
    return _execute(db, '''SELECT observed_at,value,unit,quality FROM samples
        WHERE device_id=? AND metric=? AND observed_at>=? ORDER BY id LIMIT 20000''',
        (device_id,metric,cutoff)).fetchall()


def energy_counter_history(db, device_id, cutoff, end):
    return _execute(db, "SELECT observed_at,value FROM samples\n                WHERE device_id=? AND metric='energy_wh_counter' AND observed_at>=?\n                AND observed_at<=? ORDER BY observed_at,id", (device_id, cutoff, end)).fetchall()


def latest_environment_observation(db, device_id, metric, *, include_source=False):
    return _execute(db, ('SELECT value,observed_at,quality'+(',source' if include_source else '')+' FROM samples WHERE id IN (SELECT (SELECT observation_id FROM observations o WHERE o.stream_id=m.stream_id ORDER BY observation_id DESC LIMIT 1) FROM measurement_streams m WHERE device_id=? AND metric=?) ORDER BY id DESC LIMIT 1'), (device_id, metric)).fetchone()


def environment_history(db, device_id, metric, cutoff, end, *, include_source=False):
    return _execute(db, ('SELECT observed_at,value,quality'+(',source' if include_source else '')+' FROM samples WHERE device_id=? AND metric=? AND observed_at>=? AND observed_at<=? ORDER BY observed_at,id LIMIT 20000'), (device_id, metric, cutoff, end)).fetchall()


def meter_observations(db, device_id, cutoff):
    return _execute(db, "SELECT metric, value, observed_at FROM samples\n                WHERE device_id=? AND metric IN ('power_w','energy_wh_counter')\n                AND observed_at>=? ORDER BY observed_at, id", (device_id, cutoff)).fetchall()


def relay_history(db, device_id, cutoff):
    return _execute(db, "SELECT observed_at,value FROM samples WHERE device_id=? AND metric='switch_output' AND observed_at>=? ORDER BY id", (device_id, cutoff)).fetchall()


def latest_relay(db, device_id):
    return _execute(db, """SELECT value, observed_at FROM samples
        WHERE stream_id IN (SELECT stream_id FROM measurement_streams WHERE device_id=? AND metric='switch_output')
        AND observed_at_ms >= (SELECT MAX((SELECT observed_at_ms FROM observations o
        WHERE o.stream_id=m.stream_id ORDER BY observed_at_ms DESC LIMIT 1))
        FROM measurement_streams m WHERE device_id=? AND metric='switch_output')-999
        ORDER BY observed_at DESC,id DESC LIMIT 1""", (device_id,device_id)).fetchone()


def recovery_counter_values(db, device_id, attempted_at, end):
    return _execute(db, "SELECT value FROM samples WHERE device_id=? AND metric='energy_wh_counter' AND observed_at>? AND observed_at<=? ORDER BY observed_at,id", (device_id, attempted_at, end)).fetchall()


def latest_reception_by_device(db):
    return _latest_receptions(db, False)


def latest_meter_reception(db, device_id):
    return _latest_receptions(db, True, device_id)


def _latest_receptions(db, meter, device_id=None):
    db.create_function('rems_decode_timestamp', 1, decode_timestamp, deterministic=True)
    group = 'metric' if meter else 'device_id'
    where = "WHERE device_id=? AND metric IN ('power_w','energy_wh_counter')" if meter else ''
    # Find the last chronological second using the reception index, then
    # preserve legacy lexical MAX within that second (including fractions).
    return db.execute(f"""WITH maxima AS MATERIALIZED (
        SELECT {group}, stream_id, (SELECT received_at_ms FROM observations o
        WHERE o.stream_id=m.stream_id ORDER BY received_at_ms DESC LIMIT 1) AS last_ms
        FROM measurement_streams m {where})
        SELECT {group}, MAX((SELECT MAX(rems_decode_timestamp(received_at_ms))
        FROM observations o WHERE o.stream_id=maxima.stream_id
        AND received_at_ms BETWEEN last_ms-((last_ms%1000+1000)%1000) AND last_ms))
        AS {'last_sample' if not meter else '"MAX(received_at)"'}
        FROM maxima WHERE last_ms IS NOT NULL GROUP BY {group}""", (device_id,) if meter else ()).fetchall()


def insert_many(db, rows):
    """Insert nine-field legacy records; caller owns commit and rollback.

    Only unversioned streams are supported until validity policy is implemented.
    No connection-local registry cache survives a rollback.
    """
    from .compact_schema import encode_timestamp
    if db.isolation_level is None and not db.in_transaction:
        raise ValueError('explicit transaction required for autocommit connection')
    for device, room, metric, value, unit, observed, received, source, quality in rows:
        observed_ms = encode_timestamp(observed)
        received_ms = encode_timestamp(received)
        key = (device, room, metric, unit, source)
        # Acquire the SQLite writer lock before resolving registry entries.
        db.execute('''INSERT INTO measurement_streams(device_id,room,metric,unit,source)
            VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING''', key)
        if db.execute('SELECT 1 FROM measurement_streams WHERE device_id=? AND room=? AND metric=? AND unit=? AND source=? AND valid_from_ms IS NOT NULL', key).fetchone():
            raise ValueError('versioned stream writes not supported')
        stream = db.execute('''SELECT stream_id,valid_to_ms FROM measurement_streams
            WHERE device_id=? AND room=? AND metric=? AND unit=? AND source=?
            AND valid_from_ms IS NULL''', key).fetchone()
        if stream is None or stream[1] is not None:
            raise ValueError('unsupported stream validity')
        db.execute('INSERT INTO observation_quality(label) VALUES (?) ON CONFLICT(label) DO NOTHING', (quality,))
        quality_id = db.execute('SELECT quality_id FROM observation_quality WHERE label=?', (quality,)).fetchone()[0]
        db.execute('''INSERT INTO observations(stream_id,observed_at_ms,received_at_ms,value,quality_id)
            VALUES (?,?,?,?,?)''', (stream[0], observed_ms, received_ms, value, quality_id))
