"""Build poster metadata from a verified OS tree and its launchd catalog."""
from target import DEVICE
import json
import plistlib
import re
import struct


def write_providers(system, cache, work):
    register_posters(system, cache, None)
    directory = '/System/Library/ExtensionKit/Extensions/'
    records = []
    for bundle, entry in sorted(cache['AppExtensions'].items()):
        info = entry['_infoPlist']
        point = info.get('EXAppExtensionAttributes', {}).get('EXExtensionPointIdentifier')
        if point != 'com.apple.posterkit.provider' or not bundle.startswith(directory):
            continue
        executable = entry['_executablePath']
        if executable != bundle + '/' + info['CFBundleExecutable']:
            raise ValueError(f'Unexpected poster executable: {executable}')
        records.append('    {' + json.dumps(info['CFBundleIdentifier']) + ', ' + json.dumps(executable) + '},')
    if not records:
        raise ValueError('Missing poster records')
    (work / 'MarblePosterProviders.inc').write_text('\n'.join(records) + '\n')


def register_posters(system, cache, files):
    metadata = system / 'System/Library/Posters/DownloadablePosterAppMetadata'
    providers = {}
    for path in metadata.glob('*.dpmb/Info.plist'):
        manifest = plistlib.loads(path.read_bytes())
        for preview in manifest['previews']:
            if preview['deviceClass'] == 'iPhone':
                providers[preview['extensionBundleIdentifier']] = manifest['CFBundleIdentifier']
    if not providers:
        raise ValueError('Missing iPhone poster metadata')
    staged = system / 'private/var/staged_system_apps'
    extensions = cache['AppExtensions']
    registered = {}
    for app, ext in re.findall(r'^    POSTER\((\w+), (\w+)\),',
                               (DEVICE / 'package/MarbleMetal.c').read_text(), re.MULTILINE):
        bundle = staged / f'{app}.app'
        source = bundle / 'Extensions' / f'{ext}.appex'
        info = plistlib.loads((source / 'Info.plist').read_bytes())
        parent = plistlib.loads((bundle / 'Info.plist').read_bytes())['CFBundleIdentifier']
        name = info['CFBundleIdentifier']
        exe = info['CFBundleExecutable']
        if (providers.get(name) != parent or not (source / exe).is_file() or
                info['EXAppExtensionAttributes']['EXExtensionPointIdentifier'] != 'com.apple.posterkit.provider'):
            raise ValueError(f'Invalid poster provider: {source}')
        target = '/System/Library/ExtensionKit/Extensions/' + source.name
        extensions[target] = dict(_executablePath=target + '/' + exe, _infoPlist=info)
        registered[name] = parent
        if files is None:
            continue
        # CoreFoundation discovers languages via .lproj directories even
        # when every string lives in the bundle's top-level .loctable files.
        for language in sorted(source.glob('*.lproj')):
            if language.is_dir():
                files[f'posters-local/{source.name}/{language.name}/'] = (0o755, b'')
        for path in sorted(source.rglob('*')):
            if not path.is_file():
                continue
            if path.is_symlink():
                raise ValueError(f'Unexpected symlink: {path}')
            rel = path.relative_to(source.parent).as_posix()
            # The large kaleidoscope textures come from the mounted, signed app.
            if path.suffix == '.art' and ext == 'KaleidoscopePoster':
                files['poster-art/' + path.name] = (0o644, struct.pack('<Q', path.stat().st_size))
            else:
                files['posters-local/' + rel] = (0o755 if path.name == exe else 0o644, path.read_bytes())
    if registered != providers:
        raise ValueError(f'Poster catalog mismatch: {providers.keys() ^ registered.keys()}')
    return sorted(registered)
