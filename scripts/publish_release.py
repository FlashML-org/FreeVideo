"""Publish the built launchers: the rolling nightly, or a stable vX.Y.Z release for every platform.

The release workflow runs this after the Windows, Mac and Linux jobs. A stable release also refreshes
the platform tags (windows-preview, macos-preview) that launchers from before combined releases read;
Linux has no such launchers.
Writes go through the gh CLI with retries. Update metadata is uploaded last and bound to the
immutable asset IDs, so a reader never pairs new metadata with an old executable.
Usage: publish_release.py --track stable|nightly --windows DIR --macos DIR --linux DIR --sha COMMIT [--expected-sha256 FILE] --step publish|offer (stable)

With --expected-sha256 (lines "<sha256>  <file name>", the files the release gates tested), every launcher about to be
published must be one of those files, byte for byte, and every listed file must be published; otherwise nothing is
written and the run stops.

Launchers offer the release GitHub calls Latest, and older ones what the platform tags carry. --step publish makes the
release public without touching either, so that an update from its real addresses can be tried before anybody is offered
it; --step offer, with the same files, then makes it Latest and refreshes the platform tags. No single step does both.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from freevideo_engine.launcher_update import (CHANNEL, LINUX_CHANNEL, MAC_CHANNEL, MAX_MANIFEST_BYTES,  # noqa: E402
                                              NIGHTLY_TAG, WINDOWS_ARM64_CHANNEL, RELEASE_ASSETS, asset_url, build_identity, build_track,
                                              manifest)
from freevideo_engine.release_notes import notes, version_key  # noqa: E402

PLATFORMS = (CHANNEL, MAC_CHANNEL, LINUX_CHANNEL)
LEGACY_PLATFORMS = (CHANNEL, MAC_CHANNEL)
NAMES = {CHANNEL: 'Windows', MAC_CHANNEL: 'Mac', LINUX_CHANNEL: 'Linux', WINDOWS_ARM64_CHANNEL: 'Windows ARM64'}


def platforms(builds):
    """The platforms of this release: the three always, Windows ARM64 only when its build succeeded."""
    return PLATFORMS + ((WINDOWS_ARM64_CHANNEL,) if WINDOWS_ARM64_CHANNEL in builds else ())
PAGE = 'https://github.com/FlashML-org/FreeVideo'
LOGO = '''<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://freevideo-community.pages.dev/logo-dark.svg">
    <img alt="FreeVideo" src="https://freevideo-community.pages.dev/logo-light.svg" width="55%">
  </picture>
</div>
'''
COMMUNITY = ('[Discord](https://discord.gg/MsA277cJzZ) · [QQ Group / QQ 群](https://freevideo-community.pages.dev/qq)'
             ' · [WeChat Group / 微信群](https://freevideo-community.pages.dev/wechat)')


def gh(label, *args, parse=False):
    """Run gh; retry transient failures, including empty or truncated JSON."""
    for attempt in range(1, 4):
        print('%s (attempt %d/3)' % (label, attempt), file=sys.stderr, flush=True)
        try:
            done = subprocess.run(['gh', *args], capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired:
            done = None
        if done is not None and done.returncode == 0:
            if not parse:
                return done.stdout
            try:
                return json.loads(done.stdout)
            except ValueError:
                print('%s returned incomplete JSON; retrying the read' % label, file=sys.stderr)
        elif done is not None:
            sys.stderr.write(done.stderr)
        if attempt < 3:
            time.sleep(2 * attempt)
    raise SystemExit('::error::%s failed after 3 attempts' % label)


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            value.update(block)
    return value.hexdigest()


def load_builds(windows, macos, linux, windows_arm64=None):
    builds = {}
    folders = [(CHANNEL, Path(windows)), (MAC_CHANNEL, Path(macos)), (LINUX_CHANNEL, Path(linux))]
    if windows_arm64:
        folders.append((WINDOWS_ARM64_CHANNEL, Path(windows_arm64)))
    for channel, folder in folders:
        raw = json.loads((folder / 'launcher-build.json').read_text(encoding='utf-8'))
        identity = build_identity(raw)
        if identity['channel'] != channel:
            raise SystemExit('%s holds a %s build' % (folder, identity['channel']))
        executable = folder / RELEASE_ASSETS[channel][0]
        if not executable.is_file():
            raise SystemExit('Missing %s' % executable)
        builds[channel] = dict(raw=raw, identity=identity, path=executable, sha256=digest(executable))
    versions = {b['identity'].get('product_version') for b in builds.values()}
    tracks = {build_track(b['identity']) for b in builds.values()}
    if len(versions) != 1 or None in versions:
        raise SystemExit('The Windows, Mac and Linux builds must carry the same product version: %s' % sorted(map(str, versions)))
    if len(tracks) != 1:
        raise SystemExit('The Windows, Mac and Linux builds come from different release tracks')
    return builds


def escape(text):
    return re.sub(r'([\\`*_{}\[\]()#+.!<>|~-])', r'\\\1', text)


def whats_new(raw):
    release = notes(raw.get('release_notes'))
    if not release:
        raise SystemExit('The build has no bilingual release notes')
    rows = []
    for language, heading in (('en', "What's new"), ('zh', '更新内容')):
        rows += ['## ' + heading, '', escape(release[language]['summary']), '']
        rows += ['- ' + escape(item) for item in release[language]['changes']] + ['']
    return rows


def downloads(base, builds=None):
    rows = ['| | |', '|---|---|',
            '| **Windows** 10/11 · NVIDIA GPU | [FreeVideo.exe](%sFreeVideo.exe) |' % base,
            '| **macOS** 14+ · Apple silicon | [FreeVideo-Mac-arm64.dmg](%sFreeVideo-Mac-arm64.dmg) |' % base,
            '| **Linux** x86_64 · NVIDIA GPU | [FreeVideo-Linux-x86_64.AppImage](%sFreeVideo-Linux-x86_64.AppImage) |' % base]
    if builds and WINDOWS_ARM64_CHANNEL in builds:
        name = RELEASE_ASSETS[WINDOWS_ARM64_CHANNEL][0]
        rows.append('| **Windows** ARM64 · NVIDIA GPU (experimental) | [%s](%s%s) |' % (name, base, name))
    return rows + ['']


def checksums(builds):
    return ['<details><summary>sha256</summary>', '', '```',
            *('%s  %s' % (builds[c]['sha256'], builds[c]['path'].name) for c in platforms(builds)), '```', '</details>', '']


# The same offline packages, mirrored to ModelScope for downloads from China (anonymous folder page).
OFFLINE_MODELSCOPE = 'https://modelscope.cn/models/BowenXue/FreeVideo-releases/tree/master/offline'


def stable_body(builds, tag):
    # Visitors come to download: the files come first, then what changed.
    rows = [LOGO, '## Download / 下载', ''] + downloads(PAGE + '/releases/download/' + tag + '/', builds)
    rows += ['**Windows:** run FreeVideo.exe, choose where to install, then click '
             '**Install**. Offline packages are on [Quark](https://pan.quark.cn/s/c51235b84618) and [ModelScope](%s).' % OFFLINE_MODELSCOPE,
             '',
             '**macOS:** open the DMG and drag FreeVideo.app into Applications. If macOS asks you to confirm the first '
             'launch, see the [first-open steps](%s/blob/main/docs/Mac.md#first-open).' % PAGE,
             '',
             '**Linux:** make the AppImage executable (`chmod +x FreeVideo-Linux-x86_64.AppImage`) and open it, as on '
             'Windows. On a server or from a terminal, see [Linux](%s/blob/main/docs/Linux.md).' % PAGE,
             '',
             '**Windows：** 运行 FreeVideo.exe，选择安装位置，点击 **安装**。'
             '离线包见[夸克网盘](https://pan.quark.cn/s/c51235b84618)或[魔搭](%s)。' % OFFLINE_MODELSCOPE,
             '',
             '**macOS：** 打开 DMG，将 FreeVideo.app 拖入「应用程序」。首次打开如需确认，请参考'
             '[首次打开步骤](%s/blob/main/docs/Mac.zh-CN.md#首次打开)。' % PAGE,
             '',
             '**Linux：** 给 AppImage 加上可执行权限（`chmod +x FreeVideo-Linux-x86_64.AppImage`）后打开，用法与 Windows 相同。'
             '在服务器或终端中使用请参考 [Linux 说明](%s/blob/main/docs/Linux.zh-CN.md)。' % PAGE,
             '']
    rows += whats_new(builds[CHANNEL]['raw'])
    rows += checksums(builds)
    rows += [COMMUNITY, '']
    return '\n'.join(rows)


def nightly_body(builds, sha):
    built = time.strftime('%Y-%m-%d %H:%M', time.gmtime(max(b['identity']['built_at'] for b in builds.values())))
    size = {c: '%.1f MB' % (builds[c]['path'].stat().st_size / 1e6) for c in platforms(builds)}
    rows = ['## FreeVideo nightly (rolling)', '',
            'Automated build of `main`, refreshed after every merge. For everyday use, download the '
            '[latest release](%s/releases/latest).' % PAGE,
            '',
            '基于 `main` 的自动构建，每次合并后更新。日常使用请下载[最新正式版](%s/releases/latest)。' % PAGE,
            '']
    rows += downloads(PAGE + '/releases/download/' + NIGHTLY_TAG + '/', builds)
    rows += ['| commit | built (UTC) | version | Windows | macOS | Linux |', '|---|---|---|---|---|---|',
             '| [`%s`](%s/commit/%s) | %s | %s | %s | %s | %s |' % (sha[:9], PAGE, sha, built,
                                                                 escape('v' + builds[CHANNEL]['identity']['product_version']),
                                                                 size[CHANNEL], size[MAC_CHANNEL], size[LINUX_CHANNEL]), '']
    rows += checksums(builds)
    return '\n'.join(rows)


class Releases:
    def __init__(self, repository):
        self.repository = repository

    def api(self, label, path, *args, parse=True):
        return gh(label, 'api', *args, 'repos/%s/%s' % (self.repository, path), parse=parse)

    def tag_exists(self, tag):
        refs = self.api('Read tag %s' % tag, 'git/matching-refs/tags/' + tag)
        return any(r.get('ref') == 'refs/tags/' + tag for r in refs)

    def tag_is(self, tag, sha):
        refs = self.api('Read tag %s' % tag, 'git/matching-refs/tags/' + tag)
        return any(r.get('ref') == 'refs/tags/' + tag and r['object']['sha'] == sha for r in refs)

    def point_tag(self, tag, sha):
        if self.tag_exists(tag):
            self.api('Move tag %s' % tag, 'git/refs/tags/' + tag, '-X', 'PATCH', '-f', 'sha=' + sha, '-F', 'force=true')
        else:
            gh('Create tag %s' % tag, 'api', '-X', 'POST', 'repos/%s/git/refs' % self.repository,
               '-f', 'ref=refs/tags/' + tag, '-f', 'sha=' + sha, parse=True)

    def find(self, tag):
        pages = gh('Read releases including drafts', 'api', '--paginate', '--slurp',
                   'repos/%s/releases?per_page=100' % self.repository, parse=True)
        return next((r for page in pages for r in page if r.get('tag_name') == tag), None)

    def assets(self, tag):
        release = self.find(tag)
        if release is None:
            raise SystemExit('Release %s disappeared while publishing' % tag)
        return {a['name']: a for a in self.api('Read %s assets' % tag, 'releases/%d' % release['id'])['assets']}


# A launcher stops reading update metadata at MAX_MANIFEST_BYTES (64 KiB) and then cannot update at all. The file is kept
# well under that: earlier notes are left out down to MANIFEST_TARGET_BYTES, and no file over MANIFEST_LIMIT_BYTES is
# published (this version's own notes would have to be shortened).
MANIFEST_TARGET_BYTES = 40 * 1024
MANIFEST_LIMIT_BYTES = 48 * 1024


def fitted(value, name):
    """The update metadata as uploaded, well within what every released launcher reads.

    While the file would be over MANIFEST_TARGET_BYTES, the notes of the oldest earlier version are left out, and the
    log names each one; a file still over MANIFEST_LIMIT_BYTES with no earlier notes left stops the release."""
    value = dict(value)
    data, left_out = json.dumps(value, indent=2).encode('utf-8'), []
    while len(data) > min(MANIFEST_TARGET_BYTES, MAX_MANIFEST_BYTES):
        earlier = sorted(value.get('release_history') or [], key=lambda row: version_key(row['product_version']))
        if not earlier:
            break
        left_out.append(earlier[0]['product_version'])
        value['release_history'] = earlier[:0:-1]
        if not value['release_history']:
            del value['release_history']
        data = json.dumps(value, indent=2).encode('utf-8')
    limit = min(MANIFEST_LIMIT_BYTES, MAX_MANIFEST_BYTES)
    if len(data) > limit:
        raise SystemExit('::error::%s is %d bytes, more than the %d allowed (released launchers read %d). '
                         'Shorten the release notes of this version.' % (name, len(data), limit, MAX_MANIFEST_BYTES))
    if left_out:
        print('%s: left out the notes of %s to stay within %d bytes (now %d)'
              % (name, ', '.join(left_out), MANIFEST_TARGET_BYTES, len(data)))
    if manifest(json.loads(data))['asset'].get('url') != value['asset']['url']:
        raise SystemExit('::error::%s names a download address that launchers do not accept' % name)
    # The picture or video above the notes (url, poster, sha256) travels only when release_notes.json names one.
    if manifest(json.loads(data)).get('media') != value.get('media'):
        raise SystemExit('::error::%s names release media that launchers do not accept' % name)
    return data


def metadata(build, asset, path, tag):
    if asset['size'] != build['path'].stat().st_size:
        raise SystemExit('Uploaded %s differs in size from the built file' % asset['name'])
    value = dict(build['raw'], asset=dict(id=asset['id'], bytes=asset['size'], sha256=build['sha256'],
                                         url=asset_url(tag, build['path'].name)))
    Path(path).write_bytes(fitted(value, Path(path).name))
    return path


def write(folder, name, text):
    path = Path(folder) / name
    path.write_text(text, encoding='utf-8')
    return str(path)


def bind_metadata(releases, tag, builds, channels, folder, names):
    """Upload update metadata for each platform, bound to the assets now on the release."""
    uploaded = releases.assets(tag)
    files = [metadata(builds[c], uploaded[builds[c]['path'].name], Path(folder) / names[c], tag) for c in channels]
    gh('Upload update metadata to %s' % tag, 'release', 'upload', tag, *map(str, files), '--clobber')


def check_tested(builds, path):
    """Stop before any write unless the launchers are exactly the files the release gates tested."""
    expected = {}
    for number, line in enumerate(Path(path).read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip():
            continue
        match = re.fullmatch(r'([0-9a-f]{64}) [ *]?(\S.*)', line.strip())
        if not match or match.group(2) in expected:
            raise SystemExit('::error::%s line %d is not "<sha256>  <file name>" or repeats a file' % (path, number))
        expected[match.group(2)] = match.group(1)
    published = {builds[c]['path'].name: builds[c]['sha256'] for c in platforms(builds)}
    problems = ['%s was not tested' % name for name in sorted(set(published) - set(expected))]
    problems += ['%s was tested but is not in this run' % name for name in sorted(set(expected) - set(published))]
    problems += ['%s is %s, the tested file is %s' % (name, published[name], expected[name])
                 for name in sorted(set(published) & set(expected)) if published[name] != expected[name]]
    if problems:
        raise SystemExit('::error::Not the tested files, nothing was published: ' + '; '.join(problems))
    for name in sorted(published):
        print('%s  %s  (tested)' % (published[name], name))


def publish_stable(releases, builds, sha, folder):
    """The release with every file, public at its own address. Not Latest: no launcher offers it yet."""
    tag = 'v' + builds[CHANNEL]['identity']['product_version']
    if releases.tag_exists(tag) or releases.find(tag) is not None:
        raise SystemExit('::error::%s is already released. Bump product_version and the notes in '
                         'freevideo_engine/release_notes.json, merge, then publish again.' % tag)
    sums = write(folder, 'SHA256SUMS.txt', ''.join('%s  %s\n' % (builds[c]['sha256'], builds[c]['path'].name) for c in platforms(builds)))
    body = write(folder, 'release-body.md', stable_body(builds, tag))
    title = 'FreeVideo ' + tag
    releases.point_tag(tag, sha)
    gh('Create draft %s' % tag, 'release', 'create', tag, '--verify-tag', '--draft', '--title', title, '--notes-file', body)
    gh('Upload launchers to %s' % tag, 'release', 'upload', tag, *(str(builds[c]['path']) for c in platforms(builds)), sums, '--clobber')
    bind_metadata(releases, tag, builds, platforms(builds), folder, {c: RELEASE_ASSETS[c][1] for c in platforms(builds)})
    # GitHub makes a newly published release Latest unless it is told not to.
    gh('Publish %s' % tag, 'release', 'edit', tag, '--draft=false', '--prerelease=false', '--latest=false',
       '--title', title, '--notes-file', body)
    print('Published %s/releases/tag/%s' % (PAGE, tag))


def published(releases, builds, sha, folder):
    """Why the release of these builds cannot be offered; [] when what is public is exactly these files at this commit."""
    tag = 'v' + builds[CHANNEL]['identity']['product_version']
    release = releases.find(tag)
    if release is None or release.get('draft') or release.get('prerelease'):
        return ['%s is not a public release' % tag]
    problems = []
    if not releases.tag_is(tag, sha):
        problems.append('the tag %s is not at %s' % (tag, sha))
    there = releases.assets(tag)
    wanted = {builds[c]['path'].name: builds[c]['sha256'] for c in platforms(builds)}
    problems += ['%s is not on the page' % name for name in wanted if name not in there]
    if not problems:
        for channel in platforms(builds):
            name = RELEASE_ASSETS[channel][1]
            wanted[name] = digest(metadata(builds[channel], there[builds[channel]['path'].name], Path(folder) / name, tag))
        problems += ['%s on the page is not the file of this run' % name for name, value in wanted.items()
                     if there.get(name, {}).get('digest') != 'sha256:' + value]
    now = releases.api('Read the latest release', 'releases/latest')['tag_name']
    if not re.fullmatch(r'v\d+(\.\d+)+', now) or version_key(now[1:]) > version_key(tag[1:]):
        problems.append('%s is offered now, and %s is not newer' % (now, tag))
    return problems


# What a release says of itself. Everything else in the update metadata binds the package.
WORDS = ('release_notes', 'release_history', 'media')


def with_words(value, words):
    """Update metadata (or a build record) with other words; the order stays, so that the same words give the same bytes."""
    rest = {k: v for k, v in value.items() if k != 'asset' and (k not in WORDS or k in words)}
    return {**rest, **words, **({'asset': value['asset']} if 'asset' in value else {})}


def online(tag, name):
    """Update metadata as it is on a release now."""
    return gh('Read %s of %s' % (name, tag), 'release', 'download', tag, '--pattern=' + name, '--output=-', parse=True)


def take_words(builds, tag):
    """The notes may have been corrected on the page since it was published (reword_release.py): the release is offered with
    those. Only the words are taken; published() still wants everything else to be this run's. A file that only leaves out the
    oldest notes (fitted) was not corrected: this run's own stay, and are fitted, and the log names what goes, as always."""
    for channel in platforms(builds):
        value, raw = online(tag, RELEASE_ASSETS[channel][1]), builds[channel]['raw']
        words, mine = {k: value[k] for k in WORDS if k in value}, {k: raw[k] for k in WORDS if k in raw}
        kept = (mine.pop('release_history', None) or [])[:len(words.get('release_history') or [])]
        if words != dict(mine, **({'release_history': kept} if kept else {})):
            builds[channel]['raw'] = with_words(raw, words)


def offer_stable(releases, builds, sha, folder):
    """Every launcher offers the release from here on."""
    there = releases.find('v' + builds[CHANNEL]['identity']['product_version'])
    if there is not None and {RELEASE_ASSETS[c][1] for c in platforms(builds)} <= {a['name'] for a in there['assets']}:
        take_words(builds, there['tag_name'])
    problems = published(releases, builds, sha, folder)
    if problems:
        raise SystemExit('::error::Nothing was offered: ' + '; '.join(problems))
    tag = 'v' + builds[CHANNEL]['identity']['product_version']
    gh('Make %s the latest release' % tag, 'release', 'edit', tag, '--latest')
    # Launchers from before combined releases read the platform tags; keep them current.
    for channel in LEGACY_PLATFORMS:
        build = builds[channel]
        name = NAMES[channel]
        legacy = write(folder, 'legacy-%s.md' % channel,
                       'The latest FreeVideo is on the [latest release](%s/releases/latest) page.\n\n'
                       '最新版本请前往[最新正式版](%s/releases/latest)下载。\n' % (PAGE, PAGE))
        legacy_sums = write(folder, 'SHA256SUMS-%s.txt' % channel, '%s  %s\n' % (build['sha256'], build['path'].name))
        releases.point_tag(channel, sha)
        if releases.find(channel) is None:
            gh('Create %s' % channel, 'release', 'create', channel, '--verify-tag', '--prerelease', '--latest=false',
               '--title', 'FreeVideo %s for %s' % (tag, name), '--notes-file', legacy)
        staged = Path(folder) / channel
        staged.mkdir(exist_ok=True)
        (staged / 'SHA256SUMS.txt').write_bytes(Path(legacy_sums).read_bytes())
        gh('Upload %s launcher' % channel, 'release', 'upload', channel, str(build['path']),
           str(staged / 'SHA256SUMS.txt'), '--clobber')
        bind_metadata(releases, channel, builds, (channel,), staged, {channel: 'update.json'})
        gh('Describe %s' % channel, 'release', 'edit', channel, '--draft=false', '--prerelease', '--latest=false',
           '--title', 'FreeVideo %s for %s' % (tag, name), '--notes-file', legacy)
    print('Launchers now offer %s' % tag)


def ignored(path):
    # Changes that never trigger a build (see the workflow's push paths-ignore).
    return path.endswith('.md') or path.startswith('.github/')


def superseded(releases, sha):
    main = releases.api('Read current main', 'git/ref/heads/main')['object']['sha']
    if main == sha:
        return False
    comparison = releases.api('Compare with current main', 'compare/%s...%s' % (sha, main))
    files = comparison.get('files')
    later_only_ignored = (comparison.get('status') == 'ahead'
                          and comparison.get('merge_base_commit', {}).get('sha') == sha
                          and isinstance(files, list) and files
                          and all(ignored(f.get('filename', '')) and ignored(f.get('previous_filename', f.get('filename', '')))
                                  for f in files))
    return not later_only_ignored


def publish_nightly(releases, builds, sha, folder):
    if superseded(releases, sha):
        print('main moved on; the newer build publishes the nightly')
        return
    sums = write(folder, 'SHA256SUMS.txt', ''.join('%s  %s\n' % (builds[c]['sha256'], builds[c]['path'].name) for c in platforms(builds)))
    body = write(folder, 'release-body.md', nightly_body(builds, sha))
    releases.point_tag(NIGHTLY_TAG, sha)
    if releases.find(NIGHTLY_TAG) is None:
        gh('Create nightly', 'release', 'create', NIGHTLY_TAG, '--verify-tag', '--draft', '--prerelease', '--latest=false',
           '--title', 'Nightly (rolling)', '--notes-file', body)
    gh('Upload nightly launchers', 'release', 'upload', NIGHTLY_TAG, *(str(builds[c]['path']) for c in platforms(builds)), sums, '--clobber')
    bind_metadata(releases, NIGHTLY_TAG, builds, platforms(builds), folder, {c: RELEASE_ASSETS[c][1] for c in platforms(builds)})
    keep = {builds[c]['path'].name for c in platforms(builds)} | {RELEASE_ASSETS[c][1] for c in platforms(builds)} | {'SHA256SUMS.txt'}
    for name in sorted(set(releases.assets(NIGHTLY_TAG)) - keep):
        gh('Remove stale %s' % name, 'release', 'delete-asset', NIGHTLY_TAG, name, '--yes')
    gh('Publish nightly', 'release', 'edit', NIGHTLY_TAG, '--draft=false', '--prerelease', '--latest=false',
       '--title', 'Nightly (rolling)', '--notes-file', body)
    print('Published %s/releases/tag/%s' % (PAGE, NIGHTLY_TAG))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--track', choices=('stable', 'nightly'), required=True)
    parser.add_argument('--windows', type=Path, required=True)
    parser.add_argument('--macos', type=Path, required=True)
    parser.add_argument('--linux', type=Path, required=True)
    parser.add_argument('--windows-arm64', type=Path, help='the ARM64 build folder; leave out when that build failed')
    parser.add_argument('--sha', required=True)
    parser.add_argument('--repository', default=os.environ.get('GH_REPO', 'FlashML-org/FreeVideo'))
    parser.add_argument('--expected-sha256', type=Path, help='publish only if the launchers are exactly these tested files')
    parser.add_argument('--step', choices=('publish', 'offer'), help='stable, required: make it public, or offer the public release to launchers')
    args = parser.parse_args()
    if (args.track == 'stable') != bool(args.step):
        parser.error('a stable release needs --step publish or --step offer; the nightly has no steps')
    builds = load_builds(args.windows, args.macos, args.linux, args.windows_arm64)
    if build_track(builds[CHANNEL]['identity']) != args.track:
        raise SystemExit('The builds are %s builds, not %s' % (build_track(builds[CHANNEL]['identity']), args.track))
    if args.expected_sha256:
        check_tested(builds, args.expected_sha256)
    releases = Releases(args.repository)
    with tempfile.TemporaryDirectory(prefix='freevideo-publish-') as folder:
        {None: publish_nightly, 'publish': publish_stable, 'offer': offer_stable}[args.step](releases, builds, args.sha, folder)


if __name__ == '__main__':
    main()
