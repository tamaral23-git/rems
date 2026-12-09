"""Read-only energy counter accounting, by Saipan civil day.

Intervals with missing data > 30 minutes are excluded, not estimated.
Counter resets are excluded. Intervals crossing midnight are apportioned by time.
"""
from . import production_repository as measurements_repo
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import math
import sqlite3

TZ = ZoneInfo('Pacific/Saipan')
MAX_GAP_SECONDS = 30 * 60

def energy_report(db_path, devices, rate, days=7, now=None):
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(TZ).date()
    first = today - timedelta(days=days-1)
    month_start = today.replace(day=1)
    start = min(first, month_start)
    start_utc = datetime.combine(start, datetime.min.time(), TZ).astimezone(timezone.utc)
    # Include last counter preceding the reporting window for the first interval.
    cutoff = (start_utc - timedelta(seconds=MAX_GAP_SECONDS)).isoformat(timespec='seconds')
    end = now.astimezone(timezone.utc)
    energy_devices = [d for d in devices if d.get('type') == 'shelly_plug_gen4']
    by_device = {}
    totals = defaultdict(float)
    gaps = defaultdict(int)
    resets = defaultdict(int)
    with sqlite3.connect(f'file:{db_path}?mode=ro', uri=True) as db:
        for device in energy_devices:
            rows = measurements_repo.energy_counter_history(db, device['id'], cutoff, end.isoformat(timespec='seconds'))
            daily = defaultdict(float)
            missing = 0
            reset = 0
            previous = None
            for stamp, raw in rows:
                try:
                    t = datetime.fromisoformat(stamp)
                    if t.tzinfo is None: t = t.replace(tzinfo=timezone.utc)
                    t = t.astimezone(timezone.utc)
                    val = float(raw)
                    if not math.isfinite(val) or val < 0: continue
                except (ValueError, TypeError, OverflowError):
                    continue
                if previous is not None:
                    pt, pv = previous
                    secs = (t-pt).total_seconds()
                    if secs <= 0:
                        previous = (t,val)
                        continue
                    if val < pv:
                        reset += 1
                    elif secs > MAX_GAP_SECONDS:
                        missing += 1
                    else:
                        # Divide the measured interval across local midnight(s).
                        delta = (val-pv)/1000.0
                        cursor = pt
                        while cursor < t:
                            local_day = cursor.astimezone(TZ).date()
                            midnight = datetime.combine(local_day + timedelta(days=1), datetime.min.time(), TZ).astimezone(timezone.utc)
                            stop = min(t, midnight)
                            share = delta * (stop-cursor).total_seconds()/secs
                            if start <= local_day <= today:
                                daily[local_day.isoformat()] += share
                            cursor = stop
                previous = (t,val)
            for date, kwh in daily.items(): totals[date] += kwh
            gaps[device['id']] = missing
            resets[device['id']] = reset
            by_device[device['id']] = {
                'id':device['id'], 'label':device['label'], 'room':device.get('room',''),
                'today_kwh':round(daily.get(today.isoformat(),0),4),
                'month_kwh':round(sum(v for day,v in daily.items() if day >= month_start.isoformat()),4),
                'gap_count':missing,'reset_count':reset,'sample_count':len(rows),
            }
    def cost(kwh): return round(kwh*rate, 2) if rate is not None else None
    items=[]
    for d in energy_devices:
        item=by_device[d['id']]
        item['today_cost_usd']=cost(item['today_kwh'])
        item['month_cost_usd']=cost(item['month_kwh'])
        items.append(item)
    today_kwh=sum(d['today_kwh'] for d in items)
    month_kwh=sum(d['month_kwh'] for d in items)
    return {'timezone':'Pacific/Saipan','rate_usd_per_kwh':rate,
        'today':today.isoformat(),'month':month_start.strftime('%Y-%m'),
        'today_kwh':round(today_kwh,4),'today_cost_usd':cost(today_kwh),
        'month_kwh':round(month_kwh,4),'month_cost_usd':cost(month_kwh),
        'devices':items,'daily':[{'date':(first+timedelta(days=i)).isoformat(),
             'kwh':round(totals.get((first+timedelta(days=i)).isoformat(),0),4),
             'cost_usd':cost(totals.get((first+timedelta(days=i)).isoformat(),0))} for i in range(days)],
        'warning':'Recorded counter increments only; long gaps and resets are excluded, so totals may underestimate actual use.',
        'gap_count':sum(gaps.values()),'reset_count':sum(resets.values())}
