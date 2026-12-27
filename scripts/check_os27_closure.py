#!/usr/bin/env python3
"""Validate the upstream fileset reader and prelink dependency metadata, without linking."""
import json
import sys
from pathlib import Path
import tempfile

import prelink
from target import ROOT, SDK, KERNEL, digest, save


def main():
    cache = SDK / 'kernelcache.decompressed'
    key = digest(cache)
    if key != KERNEL['kernel']['prelink']['kernelcache_sha256']:
        raise ValueError('Select the pinned 24B119 collection')
    roots, _, _, _ = prelink.load_profile()
    with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as tmp:
        toolkit, applied = prelink.stage_toolkit(Path(tmp))
        sys.path.insert(0, str(toolkit))
        from kc_image import Image
        from fileset_emit import dependency_closure, prelink_info
        fixture = toolkit / 'fixtures' / f"fileset-{KERNEL['ipsw']['build']}-symbols.json"
        pins = json.loads(fixture.read_bytes())['inputs']
        collection = Image(cache.read_bytes())
        if (collection.kind != 12 or pins.get('kernelcache_sha256') != key or
                pins.get('entry') != 'com.apple.kernel' or pins['entry'] not in collection.entries):
            raise ValueError('Unexpected fileset or fixture')
        # Personality-only kexts can have a plist entry without an LC_FILESET_ENTRY.
        rows = prelink_info(collection)[1]['_PrelinkInfoDictionary']
        metadata = {e['CFBundleIdentifier']: e for e in rows}
        closure = dependency_closure(collection, roots)
        if not set(roots) <= closure or not closure <= metadata.keys():
            raise ValueError('Missing dependency metadata')
        only = closure - collection.entries.keys()
        for name in only:
            if metadata[name].get('_PrelinkExecutableSize'):
                raise ValueError('Declared executable has no fileset entry: ' + name)
        save(ROOT / 'reports/closure.json', dict(
            stock_sha256=key, fileset_entries=len(collection.entries), metadata_count=len(rows),
            overlays=applied, fixture_sha256=digest(fixture), roots=roots, closure=sorted(closure),
            metadata_only=sorted(only), symbol_mapping_checked=False, linked=False))
        print('Stock collection:', len(roots), 'roots,', len(closure), 'dependencies including',
              len(only), 'metadata-only entries. No kernel linked.')


if __name__ == '__main__':
    main()
