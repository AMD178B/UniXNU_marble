"""OS27 host-side regression tests. These do not require network or device data."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib import request

from check_os27 import inspect_file, valid_recipe
from check_os27_ipsw import BoundedIPSW, d37_identity, stage
from target import digest
from verify_os27_mesa import ios_archive, ios_object


class InputTests(unittest.TestCase):
    def test_stage_refuses_mismatch_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, target = root / 'a.txt', root / 'b.txt'
            source.write_text('first')
            first = digest(source)
            self.assertEqual(inspect_file(target), 'missing')
            stage(source, target, first)
            stage(source, target, first)
            self.assertEqual(inspect_file(target, first, 5), 'verified')
            source.write_text('later content')
            with self.assertRaises(ValueError):
                stage(source, target, first)
            with self.assertRaises(ValueError):
                stage(source, target, digest(source))
            self.assertEqual(inspect_file(target, digest(source)), 'hash-mismatch')
            self.assertEqual(inspect_file(target, size=9), 'size-mismatch')
            self.assertEqual(target.read_text(), 'first')

    def test_relocatable_recipe(self):
        item = dict(source='foo.c', directory='/work/outputs/target/tree/build/sub',
                    arguments=['clang', 'foo.c', '-o', 'foo.o'])
        self.assertTrue(valid_recipe(item, root=True))
        for bad in [None, {}, dict(item, source=3), dict(item, directory=''),
                    dict(item, directory='/tmp'), dict(item, arguments=['foo.c', '-o']),
                    dict(item, arguments=['clang', 'x.c', '-o', 'x.o'])]:
            self.assertFalse(valid_recipe(bad, root=True))

    def test_wrong_archive_and_object_types(self):
        for data in (b'', b'!<arch>\n', b'!<thin>\n', b'!<arch>\ntruncated'):
            with self.assertRaises(ValueError):
                ios_archive(data)
        with self.assertRaises(ValueError):
            ios_object(Path(__file__).read_bytes())

    def test_d37_only_takes_the_requested_erase_identity(self):
        cfg = dict(version='27.2', build='24B119', product='iPhone15,4')
        item = {'Info': dict(DeviceClass='D37AP', RestoreBehavior='Erase'),
                'Manifest': dict(DeviceTree=dict(Info=dict(Path='a')))}
        manifest = dict(ProductVersion=cfg['version'], ProductBuildVersion=cfg['build'],
                        SupportedProductTypes=[cfg['product']], BuildIdentities=[item])
        self.assertIs(d37_identity(cfg, manifest), item)
        other = dict(item, Manifest=dict(DeviceTree=dict(Info=dict(Path='b'))))
        for bad in [dict(manifest, ProductBuildVersion='24C101'), dict(manifest, SupportedProductTypes=[]),
                    dict(manifest, BuildIdentities=[item, other]), dict(manifest, BuildIdentities=[])]:
            with self.assertRaises(ValueError):
                d37_identity(cfg, bad)

    def test_rejects_unbounded_reads_and_inconsistent_ranges(self):
        with mock.patch.object(request, 'urlopen') as fetch:
            response = fetch.return_value.__enter__.return_value
            response.headers = {'Content-Length': str(200 << 20)}
            for url in ('http://updates.cdn-apple.com/a', 'https://example.org/'):
                with self.assertRaises(ValueError):
                    BoundedIPSW(url)
            fetch.assert_not_called()
            with BoundedIPSW('https://updates.cdn-apple.com/a') as stream:
                for status, span in [(200, ''), (206, 'bytes 0-42/123')]:
                    response.status, response.headers = status, {'Content-Range': span}
                    with self.assertRaises(ValueError):
                        stream._block(0)
                response.read.assert_not_called()
                count = fetch.call_count
                stream.transferred = 128 << 20
                for bad in [-1, 0, 200]:
                    with self.assertRaises(ValueError):
                        stream._block(bad)
                self.assertEqual(fetch.call_count, count)


if __name__ == '__main__':
    unittest.main()
