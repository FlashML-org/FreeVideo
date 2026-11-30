"""Restore data aliases in an owned PyInstaller onefile extraction on Windows."""


def restore_data_links(bundle):
    import json
    import os
    from pathlib import Path
    import shutil

    bundle = Path(bundle).resolve()
    rows = json.loads((bundle / '_freevideo-data-links.json').read_text(encoding='utf-8'))
    for row in rows:
        source, target = bundle / row['source'], bundle / row['path']
        if not source.resolve().is_relative_to(bundle) or not target.resolve().is_relative_to(bundle):
            raise ValueError('Data alias escapes the extracted bundle')
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            # A process this executable starts with its environment shares the
            # extraction and runs this hook again: the alias is already there.
            if os.path.samefile(source, target) or source.read_bytes() == target.read_bytes():
                continue
        else:
            try:
                os.link(source, target)
                continue
            except FileExistsError:
                if os.path.samefile(source, target):
                    continue
            except OSError:
                pass
        # FAT/exFAT or a policy forbidding hardlinks must still launch, and a
        # different file in the way is replaced whole. The archive contains
        # only one copy even if extraction needs a copy.
        temporary = target.with_name('%s.%d.restore' % (target.name, os.getpid()))
        try:
            try:
                os.link(source, temporary)
            except OSError:
                shutil.copyfile(source, temporary)
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()


if __name__ == '__main__':
    import sys
    restore_data_links(sys._MEIPASS)
