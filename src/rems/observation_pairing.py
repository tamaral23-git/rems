"""Conservative same-device pairing of separately received T/RH observations.

The timestamp of a pair is the later timestamp, never a synthetic common
timestamp. Each endpoint must have exactly one eligible counterpart within
the tolerance. Ambiguous neighborhoods are rejected instead of guessing.
Eligibility is supplied by the caller (as-of receipt for forecasting).
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict

LEGACY = 'exact-v1'
METHOD = 'mqtt-pair-15s-v1'
MQTT_TOLERANCE_MS = 15_000


def tolerance(source, method=METHOD):
    if method not in (LEGACY, METHOD):
        raise ValueError('Unsupported observation pairing method')
    return MQTT_TOLERANCE_MS if source == 'mqtt' and method == METHOD else 0


class PairIndex:
    """Timestamp-only candidate index; candidates are *not* qualified pairs.

    Future/unreceived candidates do not influence a match at an earlier
    cutoff. Invalid but received timestamps remain candidates so invalid
    evidence cannot silently be substituted by a nearby reading.
    """
    def __init__(self, left, right, tolerance_ms):
        self.left = sorted(set(left))
        self.right = sorted(set(right))
        self.tolerance_ms = tolerance_ms
        self.by_at = defaultdict(list)
        for t in self.left:
            for h in self.neighbors(0, t):
                self.by_at[max(t, h)].append((t, h))
        self.times = sorted(self.by_at)

    def neighbors(self, side, at):
        other = self.right if side == 0 else self.left
        t = self.tolerance_ms
        return other[bisect_left(other, at-t):bisect_right(other, at+t)]

    def endpoints(self, at):
        return self.by_at.get(at, ())

    def match(self, at, present):
        candidates = []
        for t, h in self.endpoints(at):
            if not present(0, t) or not present(1, h):
                continue
            if sum(present(1, x) for x in self.neighbors(0, t)) != 1:
                continue
            if sum(present(0, x) for x in self.neighbors(1, h)) != 1:
                continue
            candidates.append((t, h))
        return candidates[0] if len(candidates) == 1 else None

    def matches(self):
        """Retrospective matching when all supplied timestamps are known."""
        for at in self.times:
            pair = self.match(at, lambda side, t: True)
            if pair is not None:
                yield at, *pair
