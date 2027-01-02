"""The small program FreeVideo's icon starts: a window at once, then FreeVideo.exe. (Windows)

    python scripts/start_window.py --out FILE          compile it, on any system; the same source gives the same bytes
    python scripts/start_window.py --data FILE         only write the words and the picture that go into it

It is a file of its own on a release's page and seldom changes: freevideo_engine/start_program.json says which one this FreeVideo takes
(--out writes that too with --note). The compiler is Zig's, which the package index has for every system (`pip install ziglang`)."""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent / 'start_window'
sys.path.insert(0, str(ROOT))
COMPILER = '0.17.1'
NOTE = ROOT / 'freevideo_engine/start_program.json'
NAMES = ('OPENING_WORD', 'SLOW', 'NOT_OPENED', 'FULL', 'RIGHTS', 'MISSING', 'ALONE', 'OTHER', 'RETRY_WORD', 'EXPORT_WORD', 'EXPORTED_WORD', 'REPORT_WORD', 'CLOSE_WORD',
         'DOWNLOAD', 'PAGE_WORD')  # start_window.WORDS, in its order
FACES = {'zh-Hans': 'Microsoft YaHei UI', 'zh-Hant': 'Microsoft JhengHei UI'}
ISSUES = 'https://github.com/FlashML-org/FreeVideo/issues/new'
RELEASES = 'https://github.com/FlashML-org/FreeVideo/releases/latest'
WIDE, SCALE = 180, 3                # the name's width on the screen, and how much larger it is carried for screens with more points


def words():
    """[(tag, face, [word, ...])] of every language FreeVideo has, English first."""
    from freevideo_engine import i18n
    from freevideo_engine.start_window import WORDS
    rows = [('en', [en for en, _ in WORDS]), ('zh-Hans', [zh for _, zh in WORDS])]
    for tag in i18n.available_languages():
        if tag not in ('en', 'zh-Hans'):
            have = i18n.catalog(tag)
            rows.append((tag, [have.get(en + '\u241f' + zh) or have.get(en) or en for en, zh in WORDS]))     # one English word with two meanings has both in its key
    return [(tag, FACES.get(tag, 'Segoe UI'), said) for tag, said in rows]


def text(value):
    """As C writes it, whatever the compiler takes the file's letters for."""
    units = value.encode('utf-16-le')
    return '{' + ','.join('0x%x' % int.from_bytes(units[at:at + 2], 'little') for at in range(0, len(units), 2)) + ',0}'


def picture(file):
    """(width, height, bytes): blue, green, red, covered of every point, the colours multiplied by how much is covered."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    image = QImage(str(file))
    if image.isNull():
        raise SystemExit('Not a picture: ' + str(file))
    image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied).scaledToWidth(WIDE * SCALE, Qt.TransformationMode.SmoothTransformation)
    image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    return image.width(), image.height(), bytes(image.constBits())[:image.width() * image.height() * 4]


def light_picture(folder):
    from PySide6.QtCore import QSize, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    drawn = QSvgRenderer(str(ROOT / 'freevideo_engine/assets/wordmark-light.svg'))
    size = QSize(WIDE * SCALE * 2, round(WIDE * SCALE * 2 * drawn.defaultSize().height() / drawn.defaultSize().width()))
    image = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    drawn.render(painter)
    painter.end()
    image.save(str(folder / 'light.png'))
    return folder / 'light.png'


def data():
    rows = words()
    longest = max(len(word.encode('utf-16-le')) // 2 for _, _, said in rows for word in said) + 1
    with tempfile.TemporaryDirectory() as folder:
        dark, light = picture(ROOT / 'freevideo_engine/assets/wordmark@2x.png'), picture(light_picture(Path(folder)))
    if dark[0] != light[0] or abs(dark[1] - light[1]) > 2:
        raise SystemExit('The two pictures of the name are not alike')
    high = min(dark[1], light[1])
    lines = ['/* Made by scripts/start_window.py. */', 'enum { %s, WORD_COUNT };' % ', '.join(NAMES), '#define LANGUAGES %d' % len(rows),
             '#define ISSUES L"%s"' % ISSUES, '#define RELEASES L"%s"' % RELEASES, '#define NAME_WIDTH %d' % dark[0], '#define NAME_HEIGHT %d' % high, '#define NAME_SCALE %d' % SCALE,
             'static const wchar_t *const TAGS[LANGUAGES] = {%s};' % ', '.join('L"%s"' % tag for tag, _, _ in rows),
             'static const wchar_t *const FACES[LANGUAGES] = {%s};' % ', '.join('L"%s"' % face for _, face, _ in rows),
             'static const wchar_t WORDS[LANGUAGES][WORD_COUNT][%d] = {' % longest,
             *('  {%s},' % ', '.join(text(word) for word in said) for _, _, said in rows), '};']
    for name, (wide, _, points) in (('NAME_DARK', dark), ('NAME_LIGHT', light)):
        points = points[:wide * high * 4]
        lines += ['static const unsigned char %s[%d] = {' % (name, len(points)),
                  *(','.join(map(str, points[at:at + 64])) + ',' for at in range(0, len(points), 64)), '};']
    return '\n'.join(lines) + '\n'


RESOURCES = """1 ICON "icon.ico"
1 24 "program.manifest"
1 VERSIONINFO
FILEVERSION 1,0,0,0
PRODUCTVERSION 1,0,0,0
FILEOS 0x40004
FILETYPE 1
BEGIN
  BLOCK "StringFileInfo"
  BEGIN
    BLOCK "040904b0"
    BEGIN
      VALUE "CompanyName", "FlashML"
      VALUE "FileDescription", "FreeVideo"
      VALUE "FileVersion", "1.0.0.0"
      VALUE "InternalName", "FreeVideo-start"
      VALUE "OriginalFilename", "FreeVideo.exe"
      VALUE "ProductName", "FreeVideo"
      VALUE "ProductVersion", "1.0.0.0"
    END
  END
  BLOCK "VarFileInfo"
  BEGIN
    VALUE "Translation", 0x409, 1200
  END
END
"""
MANIFEST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>
    <requestedExecutionLevel level="asInvoker" uiAccess="false"/></requestedPrivileges></security></trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1"><application>
    <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/></application></compatibility>
  <application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>
    <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware></windowsSettings></application>
</assembly>
"""


def build(out):
    """Compile it to `out`."""
    if importlib.metadata.version('ziglang') != COMPILER:
        raise SystemExit('The bytes are those of ziglang ' + COMPILER)
    zig = [sys.executable, '-m', 'ziglang']
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        for name in ('start.c', 'start_window.c', 'start_window.h'):
            (folder / name).write_bytes((HERE / name).read_bytes().replace(b'\r\n', b'\n'))
        (folder / 'start_window_data.h').write_text(data(), encoding='ascii', newline='\n')
        shutil.copyfile(ROOT / 'freevideo_engine/assets/icon.ico', folder / 'icon.ico')
        (folder / 'program.manifest').write_text(MANIFEST, encoding='ascii', newline='\n')
        (folder / 'program.rc').write_text(RESOURCES, encoding='ascii', newline='\n')
        env = dict(os.environ, ZIG_LOCAL_CACHE_DIR=str(folder / 'cache'), SOURCE_DATE_EPOCH='0')
        # Names relative to this folder: the folder's own would be in the program.
        subprocess.run([*zig, 'rc', '/:no-preprocess', '/fo', 'program.res', 'program.rc'], cwd=folder, env=env, check=True)
        subprocess.run([*zig, 'cc', '-target', 'x86_64-windows-gnu', '-Os', '-s', '-g0', '-Wall', '-Wextra', '-Werror', '-Wno-cast-function-type-mismatch',
                        '-municode', '-Wl,--subsystem,windows', 'start.c', 'start_window.c', 'program.res', '-o', 'made.exe',
                        *('-l' + name for name in ('user32', 'kernel32', 'advapi32', 'gdi32', 'shell32', 'ole32', 'uuid'))], cwd=folder, env=env, check=True)
        out.write_bytes((folder / 'made.exe').read_bytes())
    return dict(sha256=hashlib.sha256(out.read_bytes()).hexdigest(), bytes=out.stat().st_size)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--data', type=Path)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--note', action='store_true', help='Write which one it is to freevideo_engine/start_program.json')
    args = parser.parse_args()
    if args.data:
        args.data.write_text(data(), encoding='ascii', newline='\n')
    if args.out:
        made = build(args.out.resolve())
        if args.note:
            NOTE.write_text(json.dumps(dict(json.loads(NOTE.read_text(encoding='utf-8')), **made), indent=1) + '\n', encoding='utf-8', newline='\n')
        print(json.dumps(made))


if __name__ == '__main__':
    main()
