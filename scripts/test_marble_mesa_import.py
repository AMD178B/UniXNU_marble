"""Exercise the ZIP boundary with unrelated text files. No SDK or phone required."""
import hashlib
from pathlib import Path
import tempfile
import unittest
import warnings
import zipfile

from import_marble_mesa import FILES, read_zip, stage, verify_table
from target import digest


class ImportTests(unittest.TestCase):
    def test_manifest_is_an_exact_set(self):
        items = {p: hashlib.sha256(p.encode()).hexdigest() for p in sorted(FILES | {'manifest.json'})}
        lines = [f'{value}  {name}\n' for name, value in items.items()]
        table = ''.join(lines)
        self.assertEqual(verify_table(table), items)
        for bad in (table + lines[0], ''.join(lines[1:]), table.replace('manifest.json', '../manifest.json'),
                    table.replace('manifest.json', 'other'), table[1:]):
            with self.subTest(case=bad[-24:]), self.assertRaises(ValueError):
                verify_table(bad)

    def test_zip_digest_is_checked_before_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / 'one.txt'
            second = Path(tmp) / 'two.txt'
            first.write_text('first')
            second.write_text('second')
            with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
                read_zip(first, digest(second))

    def test_unknown_entries_and_duplicates_are_rejected_without_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'test.zip'
            for extra in ('../outside', 'dir/unexpected', 'SHA256SUMS', r'..\outside'):
                with zipfile.ZipFile(file, 'w') as out:
                    out.writestr('SHA256SUMS', 'text')
                    with warnings.catch_warnings():
                        warnings.simplefilter('ignore', UserWarning)
                        out.writestr(extra, 'text')
                with self.subTest(name=extra), self.assertRaisesRegex(ValueError, 'exact os27 Mesa'):
                    read_zip(file, digest(file))
                self.assertEqual(list(Path(tmp).iterdir()), [file])

    def test_incomplete_import_does_not_touch_previous_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path(tmp) / 'existing.txt'
            previous.write_text('keep')
            with self.assertRaisesRegex(ValueError, 'Incomplete payload'):
                stage({'existing.txt': b'other'}, previous.parent)
            self.assertEqual(previous.read_text(), 'keep')


if __name__ == '__main__':
    unittest.main()
