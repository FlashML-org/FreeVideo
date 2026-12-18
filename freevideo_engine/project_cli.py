"""./freevideo project-file: save works or a timeline as a FreeVideo project, pack, unpack and inspect it.

    ./freevideo project-file export --work 2026-11-17/<id> --work ... -o Trip.fvproj
    ./freevideo project-file export --editor-project <id> -o Cut.fvproj
    ./freevideo project-file info Trip.fvproj
    ./freevideo project-file unpack Trip.fvproj ~/Projects/Trip
    ./freevideo project-file pack ~/Projects/Trip -o Trip.fvproj

A project file carries the prompts of its shots; export says so. info checks every file and tells, shot by shot,
whether this computer can make it again bit for bit or what would differ.
"""
import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile

from . import project_file as pf


def output_root(root):
    from .comfy_service import installed
    record = installed(root)
    if record is None:
        raise pf.ProjectError('not_a_project', 'FreeVideo is not set up in %s yet; run ./setup.sh first' % root)
    return Path(record['root']) / 'output'


def describe(summary, out):
    same = sum(shot['same'] for shot in summary['shots'])
    out.write('%s: %d shot%s%s\n' % (summary['name'], len(summary['shots']), '' if len(summary['shots']) == 1 else 's',
                                     ', with a timeline' if summary['timeline'] else ''))
    for shot in summary['shots']:
        if shot['same']:
            out.write('  %s  can be made again bit for bit on this computer\n' % shot['id'])
            continue
        reasons = sorted({'%s %s' % (row['what'], row['name']) for row in shot['differences']})
        out.write('  %s  the result will differ: %s\n' % (shot['id'], ', '.join(reasons[:4])
                                                          + (' and %d more' % (len(reasons) - 4) if len(reasons) > 4 else '')))
    if summary['contains_prompts']:
        out.write('The project contains the prompts of its shots.\n')


def main(argv=None, *, out=None, err=None):
    out, err = out or sys.stdout, err or sys.stderr
    parser = argparse.ArgumentParser(prog='./freevideo project-file', description=__doc__.split('\n')[0])
    parser.add_argument('--root', type=Path, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest='command', required=True)
    export = commands.add_parser('export', help='Save works and/or a timeline as a project')
    export.add_argument('--work', action='append', default=[], help='Saved video id (repeatable)')
    export.add_argument('--editor-project', help='Editor project id: its timeline and every clip in it')
    export.add_argument('--name', help='Project name (default: the file name)')
    export.add_argument('-o', '--output', type=Path, required=True, help='Project file (.fvproj), or folder with --folder')
    export.add_argument('--folder', action='store_true', help='Write an unpacked project folder')
    export.add_argument('--hash-models', action='store_true',
                        help='Hash model files that have no valid receipt (reads them in full; slow)')
    info = commands.add_parser('info', help='Check a project and compare it with this computer')
    info.add_argument('path', type=Path)
    info.add_argument('--json', action='store_true')
    unpack = commands.add_parser('unpack', help='Unpack a project file into a new folder')
    unpack.add_argument('path', type=Path)
    unpack.add_argument('folder', type=Path)
    pack = commands.add_parser('pack', help='Pack a project folder into one file')
    pack.add_argument('folder', type=Path)
    pack.add_argument('-o', '--output', type=Path)
    args = parser.parse_args(argv)
    root = (args.root or Path('.')).expanduser().resolve()
    try:
        if args.command == 'export':
            from .project_export import export as write_project, ExportError
            source = output_root(root)
            editor = None
            if args.editor_project:
                editor = pf.read_json(pf.inside(source / 'FreeVideo' / '.editor' / 'projects',
                                                '%s/project.json' % args.editor_project))
            name = args.name or args.output.stem
            try:
                if args.folder:
                    target = args.output.expanduser()
                    if target.exists() and (not target.is_dir() or (any(target.iterdir())
                                                                    and not (target / pf.PROJECT_FILE).is_file())):
                        err.write('Choose an empty folder or an existing project folder: %s holds other files.\n' % target)
                        return 1
                    report = write_project(args.output, source, name=name, works=args.work, editor_project=editor,
                                           hash_models=args.hash_models)
                else:
                    with tempfile.TemporaryDirectory(dir=args.output.expanduser().resolve().parent,
                                                     prefix='.fvproj-') as work:
                        report = write_project(Path(work) / 'project', source, name=name, works=args.work,
                                               editor_project=editor, hash_models=args.hash_models)
                        report['bytes'] = pf.pack(Path(work) / 'project', args.output)
                        report['path'] = str(args.output.resolve())
            except ExportError as error:
                err.write('The project could not be saved: %s\n' % error)
                return 1
            out.write(report['path'] + '\n')
            if report['contains_prompts']:
                err.write('The project contains the prompts of its shots. Share it only with people who may read them.\n')
            if report.get('unverified_shots'):
                err.write('Some model files of %s could not be identified from their receipts; reopening cannot '
                          'promise the same result for them (--hash-models checks them in full).\n'
                          % ', '.join(report['unverified_shots']))
            return 0
        if args.command == 'info':
            from .project_open import summary, lora_folders_of
            value = summary(args.path, root, lora_folders=lora_folders_of(root))
            if args.json:
                out.write(json.dumps(value, ensure_ascii=False) + '\n')
            else:
                describe(value, out)
            return 0
        if args.command == 'unpack':
            loaded = pf.unpack(args.path, args.folder)
            out.write('%s (%d shots)\n' % (args.folder.resolve(), len(loaded['project']['shots'])))
            return 0
        target = args.output or args.folder.with_suffix(pf.SUFFIX)
        if target.resolve() == args.folder.resolve():
            target = args.folder.with_name(args.folder.name + '-packed' + pf.SUFFIX)
        pf.pack(args.folder, target)
        out.write(str(target.resolve()) + '\n')
        return 0
    except pf.ProjectError as error:
        err.write('%s\n' % error)
        return 1
    except OSError as error:
        err.write('The project file could not be written: %s\n' % error)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
