from ..observation_handlers import Handler, ObservationHandlers, project
from .. import production_repository as measurements_repo
"""Event-driven Shelly H&T MQTT collector, sharing REMS SQLite storage."""
import json
import logging
import math
import sqlite3
import threading
from datetime import datetime, timezone

LOG = logging.getLogger('rems.mqtt')


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def parse_measurements(topic, payload, topic_devices):
    """Return (device, [(metric,value,unit),...]) or None. Ignore duplicate RPC mirrors."""
    prefix, sep, suffix = topic.partition('/')
    device = topic_devices.get(prefix)
    if not device or not sep:
        return None
    fields = {'status/temperature:0': ('tC', 'temperature_c', 'C'),
              'status/humidity:0': ('rh', 'relative_humidity_pct', '%')}
    if suffix not in fields:
        return None
    try:
        data = json.loads(payload)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    key, metric, unit = fields[suffix]
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    if metric == 'relative_humidity_pct' and not (0 <= value <= 100):
        return None
    return device, [(metric, float(value), unit)]


def save_measurements(db_path, device, measurements, now=None):
    now = now or utc_now()
    with sqlite3.connect(db_path, timeout=15) as db:
        measurements_repo.insert_many(db, project(device, measurements, now, 'mqtt'))
        db.execute("""INSERT INTO device_health VALUES (?,?,?,NULL)
            ON CONFLICT(device_id) DO UPDATE SET last_attempt=excluded.last_attempt,
            last_success=excluded.last_success,error=NULL""", (device['id'], now, now))


class MQTTCollector:
    def __init__(self, config, db_path, discovery=None, handlers=None):
        self.handlers = handlers if handlers is not None else ObservationHandlers((Handler('mqtt', 'passive', parse_measurements),))
        self.db_path = db_path
        self.discovery = discovery
        self.config = config.get('mqtt', {})
        self.devices = {d['mqtt_topic']: d for d in config['devices']
                        if d.get('mqtt_topic') and d['type'] == 'shelly_ht_gen3'}
        self.client = None

    def start(self):
        if not self.devices:
            return
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            LOG.error('MQTT collector unavailable: install paho-mqtt')
            return
        import os
        password = os.environ.get('REMS_MQTT_PASSWORD')
        if not password:
            LOG.error('MQTT collector not started: REMS_MQTT_PASSWORD is unset')
            return
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id='rems-collector')
        client.username_pw_set(self.config.get('username', 'rems_sensor'), password)
        def on_connect(client, userdata, flags, reason_code, properties):
            if reason_code.is_failure:
                LOG.error('MQTT connection refused: %s', reason_code)
                return
            for topic in self.devices:
                client.subscribe(topic + '/status/+', qos=0)
                client.subscribe(topic + '/events/rpc', qos=0)
            if self.discovery: client.subscribe('+/announce', qos=0)
            LOG.info('MQTT subscribed to %s', ', '.join(self.devices))
        def on_message(client, userdata, msg):
            if self.discovery and not msg.retain:
                try:
                    self.discovery(msg.topic,msg.payload)
                except Exception:
                    LOG.exception("MQTT discovery evidence failed; continuing collection")
            parsed = self.handlers.invoke('mqtt', 'passive', msg.topic, msg.payload, self.devices)
            if parsed:
                try:
                    save_measurements(self.db_path, *parsed)
                except sqlite3.Error:
                    LOG.exception('MQTT database write failed')
        client.on_connect = on_connect
        client.on_message = on_message
        self.client = client
        try:
            client.connect_async(self.config.get('host', '127.0.0.1'), int(self.config.get('port', 1883)))
            client.loop_start()
        except Exception:
            LOG.exception('MQTT startup failed')
