#!/usr/bin/env python3
"""Read-only four-week scientific ZIP export from REMS compact schema v1.

No REMS imports, dependencies, device requests, database backup or schema writes.
"""
import argparse
import csv
import io
import json
import os
import sqlite3
import tempfile
import zipfile
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UTC = timezone.utc
LOCAL = ZoneInfo("Pacific/Saipan")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
STATE_KEYS = ("applianceState", "mode", "fanSpeedSetting", "waterTankFull",
              "filterState", "upgradeState")
OBS = ("observation_id", "stream_id", "observed_at_ms", "received_at_ms",
       "value", "quality_id")
STREAM = ("stream_id", "device_id", "room", "metric", "unit", "source",
          "valid_from_ms", "valid_to_ms")


def millis(t):
    delta = t.astimezone(UTC) - EPOCH
    return delta.days * 86400000 + delta.seconds * 1000 + delta.microseconds // 1000


def stamp(ms):
    return (EPOCH + timedelta(milliseconds=ms)).isoformat(timespec="milliseconds")


def parse_end(value):
    if value is None:
        return datetime.now(UTC)
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError("--end must include a timezone offset")
    return dt.astimezone(UTC)


@contextmanager
def snapshot(path):
    # A normal read-only URI sees committed WAL records; immutable=1 would not.
    if not path.is_file():
        raise ValueError(f"Existing SQLite database not found: {path.name}")
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        try:
            yield db
        finally:
            db.rollback()


def table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (name,)).fetchone() is not None


def compact_check(db):
    for name in ("compact_schema_version", "measurement_streams",
                 "observations", "observation_quality"):
        if not table_exists(db, name):
            raise ValueError("This exporter requires the production compact schema v1")
    if db.execute("SELECT version FROM compact_schema_version").fetchall() != [(1,)]:
        raise ValueError("Unsupported compact schema version")


@contextmanager
def csv_writer(z, name, header):
    with z.open(name, "w", force_zip64=True) as raw:
        with io.TextIOWrapper(raw, encoding="utf-8", newline="") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(header)
            yield writer


def write_csv(z, name, header, rows):
    count = 0
    with csv_writer(z, name, header) as writer:
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def include_csv(z, manifest, db, table, header, sql, params=(), *, name=None):
    name = name or table + ".csv"
    if not table_exists(db, table):
        manifest["unavailable"].append(name)
        return
    manifest["files"][name] = write_csv(z, name, header, db.execute(sql, params))


def measurement_export(z, db, start, end, manifest):
    compact_check(db)
    streams = db.execute("SELECT " + ",".join(STREAM) +
                         " FROM measurement_streams ORDER BY stream_id").fetchall()
    manifest["files"]["streams.csv"] = write_csv(z, "streams.csv", STREAM, streams)
    manifest["files"]["quality.csv"] = write_csv(
        z, "quality.csv", ("quality_id", "label"),
        db.execute("SELECT quality_id,label FROM observation_quality ORDER BY quality_id"))
    projection = ",".join(OBS)
    coverage, preceding = [], []
    with csv_writer(z, "observations.csv", OBS) as writer:
        for s in streams:
            sid = s[0]
            count, first, last = 0, None, None
            quality_counts = {}
            largest_gap = 0
            # Native indexed range per stream; no global sorting or API row caps.
            for row in db.execute(f"""SELECT {projection} FROM observations
                     WHERE stream_id=? AND observed_at_ms>=? AND observed_at_ms<?
                     ORDER BY observed_at_ms,observation_id""", (sid, start, end)):
                writer.writerow(row)
                t = row[2]
                if first is None:
                    first = t
                if last is not None:
                    largest_gap = max(largest_gap, t - last)
                last = t
                count += 1
                q = str(row[5])
                quality_counts[q] = quality_counts.get(q, 0) + 1
            coverage.append(dict(stream_id=sid, count=count,
                                 first_observed_at_ms=first,
                                 last_observed_at_ms=last,
                                 largest_internal_gap_ms=largest_gap if count > 1 else None,
                                 count_by_quality_id=quality_counts))
            # The last actual pre-window sample is separate, not counted in-window.
            row = db.execute(f"""SELECT {projection} FROM observations
                    WHERE stream_id=? AND observed_at_ms<?
                    ORDER BY observed_at_ms DESC,observation_id DESC LIMIT 1""",
                    (sid, start)).fetchone()
            if row:
                preceding.append(row)
    manifest["stream_coverage"] = coverage
    manifest["files"]["observations.csv"] = sum(c["count"] for c in coverage)
    manifest["files"]["preceding_observations.csv"] = write_csv(
        z, "preceding_observations.csv", OBS, preceding)


def main_history(z, db, start, end, manifest):
    start_text, end_text = stamp(start), stamp(end)
    marks = ",".join("?" for _ in STATE_KEYS)
    transitions = ("id", "device_id", "state_key", "previous_value",
                   "new_value", "observed_at", "previous_observed_at", "event_kind")
    # Keep transition history before and during the window. Typically very small;
    # earlier baselines are needed to interpret a setting that never changed.
    include_csv(z, manifest, db, "frigidaire_state_transitions", transitions,
                f"""SELECT {','.join(transitions)} FROM frigidaire_state_transitions
                    WHERE state_key IN ({marks}) AND julianday(observed_at)<julianday(?)
                    ORDER BY device_id,state_key,julianday(observed_at),id""",
                (*STATE_KEYS, end_text))
    include_csv(z, manifest, db, "device_states",
                ("device_id", "state_key", "state_value", "observed_at"),
                f"""SELECT device_id,state_key,state_value,observed_at FROM device_states
                   WHERE state_key IN ({marks}) AND julianday(observed_at)<julianday(?)
                   ORDER BY device_id,state_key""", (*STATE_KEYS, end_text),
                name="frigidaire_latest_states.csv")
    include_csv(z, manifest, db, "command_audit",
                ("id", "at", "device_id", "action", "outcome"),
                """SELECT id,at,device_id,action,outcome FROM command_audit
                   WHERE julianday(at)>=julianday(?) AND julianday(at)<julianday(?)
                   ORDER BY julianday(at),id""", (start_text, end_text))
    # E4.2c refinement: old operator context is archived in its original
    # database, and intentionally excluded from new scientific exports.


def schedule_history(z, path, end, manifest):
    for device, suffix in (("shelly-vornado-lv", ".schedule.sqlite3"),
                           ("shelly-vornado-br", ".shelly-vornado-br.schedule.sqlite3")):
        side = Path(str(path.resolve()) + suffix)
        prefix = f"schedules/{device}/"
        if not side.is_file():
            manifest["unavailable"].append(prefix)
            continue
        # Independent read snapshot; no Schedule() constructor (which writes).
        with snapshot(side) as db:
            manifest["schedule_snapshot_utc"][device] = datetime.now(UTC).isoformat()
            include_csv(z, manifest, db, "schedule_configs",
                        ("revision", "effective_at", "anchor", "phase_base",
                         "on_seconds", "off_seconds"),
                        """SELECT revision,effective_at,anchor,phase_base,on_seconds,off_seconds
                           FROM schedule_configs WHERE effective_at IS NULL OR effective_at<?
                           ORDER BY revision""", (end / 1000,),
                        name=prefix + "schedule_configs.csv")
            include_csv(z, manifest, db, "override_history",
                        ("at", "event", "desired", "expires", "outcome"),
                        """SELECT at,event,desired,expires,outcome
                           FROM override_history WHERE at<? ORDER BY at,rowid""",
                        (end / 1000,), name=prefix + "override_history.csv")
            include_csv(z, manifest, db, "recovery_events", ("at", "event"),
                        "SELECT at,event FROM recovery_events WHERE at<? ORDER BY at,rowid",
                        (end / 1000,), name=prefix + "recovery_events.csv")


def config_excerpt(config):
    # Explicit allowlist: no addresses, network/auth data, raw config or secrets.
    if config is None:
        return None
    c = json.loads(config.read_text(encoding="utf-8"))
    keys = ("id", "label", "room", "type", "enabled", "poll_seconds")
    devices = c.get("devices", []) + ([c["frigidaire"]] if c.get("frigidaire") else [])
    return {"timezone": c.get("timezone"), "poll_seconds": c.get("poll_seconds"),
            "stale_after_seconds": c.get("stale_after_seconds"),
            "current_tariff_usd_per_kwh": c.get("electricity", {}).get("usd_per_kwh"),
            "devices": [{k: d[k] for k in keys if k in d} for d in devices]}


def export(path, output, days, end_time, config=None):
    if not 1 <= days <= 90:
        raise ValueError("--days must be between 1 and 90")
    end = millis(end_time)
    start = end - days * 86400000
    if not path.is_file():
        raise ValueError("Existing production database required")
    if output.exists():
        raise ValueError("Output already exists; choose a new filename")
    excerpt = config_excerpt(config)
    manifest = {"format": "rems-scientific-export-v1", "repository": "compact-v1",
                "window_days": days, "start_utc_inclusive": stamp(start),
                "end_utc_exclusive": stamp(end),
                "start_chst": datetime.fromtimestamp(start/1000, LOCAL).isoformat(),
                "end_chst": datetime.fromtimestamp(end/1000, LOCAL).isoformat(),
                "main_snapshot_utc": None, "schedule_snapshot_utc": {},
                "files": {}, "unavailable": [],
                "notes": [
                    "Raw observed-time range. Original received times retained, including late archive imports.",
                    "All qualities, stream identities, duplicates and gaps retained without interpolation.",
                    "Join observations to streams on stream_id and quality on quality_id. Times ending _ms are Unix UTC milliseconds.",
                    "preceding_observations: last recorded sample before start per stream, not a statement of state at window start.",
                    "Frigidaire transitions and schedule history include earlier history where available. Retired environmental context is intentionally excluded; its original database records are preserved.",
                    "Schedule timestamps are Unix UTC seconds. Schedule and desired output are not verified execution; use measured relay/power observations.",
                    "Config excerpt describes current settings only, not historical tariff/configuration. Separate databases and config are not a single atomic snapshot.",
                    "No inferred runtime, energy, sampling coverage or forecasts. Empty CSVs and missing files are distinct.",
                    "Coverage counts include all qualities; largest gap is internal to each stream and is not availability/coverage percentage."
                ]}
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".rems-export-", suffix=".tmp",
                                     dir=output.parent)
    os.close(fd)
    tmp = Path(temp_name)
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED,
                             compresslevel=3) as z:
            with snapshot(path) as db:
                compact_check(db)  # Establish main DB snapshot before recording time.
                manifest["main_snapshot_utc"] = datetime.now(UTC).isoformat()
                measurement_export(z, db, start, end, manifest)
                main_history(z, db, start, end, manifest)
            schedule_history(z, path, end, manifest)
            if excerpt is not None:
                z.writestr("device_config_excerpt.json",
                           json.dumps(excerpt, indent=2, ensure_ascii=False))
            z.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        # No replacement: publish completed archive only when final name is free.
        os.link(tmp, output)
    finally:
        tmp.unlink(missing_ok=True)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path, help="Active REMS compact database")
    parser.add_argument("--days", type=int, default=28)
    parser.add_argument("--end", help="Exclusive end, ISO 8601 with timezone; default now")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--config", type=Path, default=Path("config/config.json"),
                        help="Optional config for allowlisted analytical metadata")
    args = parser.parse_args()
    try:
        end = parse_end(args.end)
        output = args.output or Path("data/investigations/E4") / (
            "REMS_science_" + str(args.days) + "d_" +
            datetime.now(LOCAL).strftime("%Y%m%d-%H%M%S") + ".zip")
        manifest = export(args.db, output, args.days, end,
                          args.config if args.config.is_file() else None)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"Export failed: {exc}\n")
    print("Window (ChST):", manifest["start_chst"], "to", manifest["end_chst"])
    print("Measurements:", manifest["files"]["observations.csv"])
    print("Streams:", manifest["files"]["streams.csv"])
    print("Other files:", ", ".join(k for k in manifest["files"] if k != "observations.csv"))
    if manifest["unavailable"]:
        print("Unavailable:", ", ".join(manifest["unavailable"]))
    print("ZIP:", output.resolve(), f"({output.stat().st_size / 1048576:.2f} MiB)")


if __name__ == "__main__":
    main()
