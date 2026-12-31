"""Legacy measurement repository. Caller owns connection and transaction."""

INSERT_SQL = '''INSERT INTO samples
(device_id,room,metric,value,unit,observed_at,received_at,source,quality)
VALUES (?,?,?,?,?,?,?,?,?)'''


def insert_many(db, rows):
    """Insert original nine-field records without normalization or commit."""
    db.executemany(INSERT_SQL, rows)


def latest_by_stream(db):
    """Preserve legacy latest-by-insertion-ID semantics and row factory."""
    return db.execute('''SELECT s.* FROM samples s JOIN
        (SELECT device_id,metric,MAX(id) AS latest_id FROM samples GROUP BY device_id,metric) l
        ON s.id=l.latest_id ORDER BY s.device_id,s.metric''').fetchall()


def history(db, device_id, metric, cutoff):
    """Preserve legacy API ordering, inclusive cutoff and row limit."""
    return db.execute('''SELECT observed_at,value,unit,quality FROM samples
        WHERE device_id=? AND metric=? AND observed_at>=? ORDER BY id LIMIT 20000''',
        (device_id,metric,cutoff)).fetchall()


def energy_counter_history(db, device_id, cutoff, end):
    return db.execute("SELECT observed_at,value FROM samples\n                WHERE device_id=? AND metric='energy_wh_counter' AND observed_at>=?\n                AND observed_at<=? ORDER BY observed_at,id", (device_id, cutoff, end)).fetchall()


def latest_environment_observation(db, device_id, metric, *, include_source=False):
    return db.execute(('SELECT value,observed_at,quality'+(',source' if include_source else '')+' FROM samples WHERE device_id=? AND metric=? ORDER BY id DESC LIMIT 1'), (device_id, metric)).fetchone()


def environment_history(db, device_id, metric, cutoff, end, *, include_source=False):
    return db.execute(('SELECT observed_at,value,quality'+(',source' if include_source else '')+' FROM samples WHERE device_id=? AND metric=? AND observed_at>=? AND observed_at<=? ORDER BY observed_at,id LIMIT 20000'), (device_id, metric, cutoff, end)).fetchall()


def meter_observations(db, device_id, cutoff):
    return db.execute("SELECT metric, value, observed_at FROM samples\n                WHERE device_id=? AND metric IN ('power_w','energy_wh_counter')\n                AND observed_at>=? ORDER BY observed_at, id", (device_id, cutoff)).fetchall()


def relay_history(db, device_id, cutoff):
    return db.execute("SELECT observed_at,value FROM samples WHERE device_id=? AND metric='switch_output' AND observed_at>=? ORDER BY id", (device_id, cutoff)).fetchall()


def latest_relay(db, device_id):
    return db.execute("SELECT value, observed_at FROM samples\n                WHERE device_id=? AND metric='switch_output'\n                ORDER BY observed_at DESC, id DESC LIMIT 1", (device_id,)).fetchone()


def recovery_counter_values(db, device_id, attempted_at, end):
    return db.execute("SELECT value FROM samples WHERE device_id=? AND metric='energy_wh_counter' AND observed_at>? AND observed_at<=? ORDER BY observed_at,id", (device_id, attempted_at, end)).fetchall()


def latest_reception_by_device(db):
    return db.execute('SELECT device_id, MAX(received_at) AS last_sample FROM samples GROUP BY device_id').fetchall()


def latest_meter_reception(db, device_id):
    return db.execute("SELECT metric,MAX(received_at) FROM samples WHERE device_id=? AND metric IN ('power_w','energy_wh_counter') GROUP BY metric", (device_id,)).fetchall()
