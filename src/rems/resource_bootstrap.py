"""Explicit one-time resource enrollment; never modifies existing settings."""
import argparse
import copy
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from .dm_interfaces import ConfiguredInventory
from .dm_registry import DEFAULT_REGISTRY
from .managed_resources import ManagedResources
from .resource_relationships import instant


def prepare(config, template, at):
    result = copy.deepcopy(config)
    if 'managed_resources' in result:
        raise ValueError('Managed resources already configured; refusing replacement')
    spec = copy.deepcopy(template['managed_resources'])
    inventory = ConfiguredInventory(result)
    for key, kind in template['expected_devices'].items():
        if inventory.devices.get(key, {}).get('type') != kind:
            raise ValueError(f'Expected device missing or incompatible: {key}')
    for relation in spec['relationships']:
        relation['effective_from'] = instant(at).isoformat()
    result['managed_resources'] = spec
    ManagedResources(result, inventory, DEFAULT_REGISTRY)
    return result


def install(path, template, *, apply=False):
    path = Path(path)
    original = path.read_bytes()
    result = prepare(json.loads(original), template, datetime.now(timezone.utc))
    if not apply:
        return result
    backup = path.with_name(path.name + '.pre-a41')
    # Exclusive backup, private permissions; never replace a previous backup.
    with os.fdopen(os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
        f.write(original)
        f.flush(); os.fsync(f.fileno())
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.resources-')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(result, f, indent=2); f.write('\n'); f.flush(); os.fsync(f.fileno())
        if path.read_bytes() != original:
            raise ValueError('Configuration changed during preparation; refusing replacement')
        os.replace(temp, path)
    finally:
        if os.path.exists(temp): os.unlink(temp)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='config/config.json')
    parser.add_argument('--template', default='config/managed-resources.production.json')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    result = install(args.config, json.loads(Path(args.template).read_text()), apply=args.apply)
    spec = result['managed_resources']
    print(f"{'Applied' if args.apply else 'Preview only'}: {len(spec['resources'])} supplemental resources, {len(spec['relationships'])} relationships")
    for r in spec['relationships']:
        print(r['source'], r['kind'], r['target'], r['effective_from'])

if __name__ == '__main__': main()
