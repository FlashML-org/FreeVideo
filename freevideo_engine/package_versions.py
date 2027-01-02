"""Whether a version of a package is one that a line of a requirements.txt allows: names, versions and markers as pip reads them
(packaging.python.org, "Version specifiers" and "Dependency specifiers"). The standard library alone, as the page's own Python has
neither packaging nor pip (page_environment).

What is not understood is a ValueError, never a guess: the caller then leaves it to pip."""
import os
import platform
import re
import sys

VERSION = re.compile(r'''v?(?:(?P<epoch>\d+)!)?(?P<release>\d+(?:\.\d+)*)
    (?:[-_.]?(?P<pre>alpha|beta|preview|pre|a|b|c|rc)[-_.]?(?P<pre_n>\d*))?
    (?:-(?P<post_only>\d+)|[-_.]?(?P<post>post|rev|r)[-_.]?(?P<post_n>\d*))?
    (?:[-_.]?(?P<dev>dev)[-_.]?(?P<dev_n>\d*))?
    (?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?''', re.X | re.I | re.A)
STAGE = dict(alpha='a', beta='b', c='rc', pre='rc', preview='rc')
ONE = re.compile(r'(~=|===|==|!=|<=|>=|<|>)\s*([^\s,()]+)')
LINE = re.compile(r'([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:\[[^\]]*\])?\s*\(?([^();]*)\)?\s*(?:;(.*))?')
TOKEN = re.compile(r'''\s*(?:(?P<text>'[^']*'|"[^"]*")|(?P<sign>~=|===?|!=|<=|>=|<|>|\(|\))|(?P<word>[a-z_.]+))''')
LAST = (1,)     # stands after every number of a stage: a final version after its release candidates


class Version:
    """One version; `key` orders them."""

    def __init__(self, text):
        found = VERSION.fullmatch(text.strip())
        if found is None:
            raise ValueError('not a version: %s' % text[:40])
        number = lambda name: int(found[name] or 0)     # noqa: E731
        self.epoch, self.release = number('epoch'), tuple(map(int, found['release'].split('.')))
        stage = (found['pre'] or '').lower()
        self.pre = (STAGE.get(stage, stage), number('pre_n')) if stage else None
        self.post = int(found['post_only']) if found['post_only'] else number('post_n') if found['post'] else None
        self.dev = number('dev_n') if found['dev'] else None
        self.local = re.split('[-_.]', found['local'].lower()) if found['local'] else None
        self.base = (self.epoch, self._cut(self.release))
        # 1.dev1 < 1a1.dev1 < 1a1 < 1a1.post1 < 1rc1 < 1 < 1.post1.dev1 < 1.post1
        pre = (0, *self.pre) if self.pre else (-1,) if self.post is None and self.dev is not None else LAST
        self.public = (*self.base, pre, (-1,) if self.post is None else (0, self.post), LAST if self.dev is None else (0, self.dev))
        self.key = (*self.public, (-1,) if self.local is None else (0, *((1, int(part), '') if part.isdigit() else (0, 0, part) for part in self.local)))

    @staticmethod
    def _cut(release):
        while len(release) > 1 and not release[-1]:
            release = release[:-1]
        return release


def _starts(have, epoch, release):
    return have.epoch == epoch and (have.release + (0,) * len(release))[:len(release)] == release


def _one(have, sign, text):
    if sign == '===':
        raise ValueError('=== compares texts, not versions')
    if text.endswith('.*'):
        wanted = Version(text[:-2])
        if sign not in ('==', '!=') or wanted.public != Version('%d!%s' % (wanted.epoch, '.'.join(map(str, wanted.release)))).public or wanted.local:
            raise ValueError('not a range: %s%s' % (sign, text[:40]))
        return _starts(have, wanted.epoch, wanted.release) == (sign == '==')
    wanted = Version(text)
    if sign in ('==', '!='):
        same = have.key == wanted.key if wanted.local else have.public == wanted.public
        return same == (sign == '==')
    if wanted.local:
        raise ValueError('a local version has no order: %s' % text[:40])
    if sign == '~=':
        if len(wanted.release) < 2:
            raise ValueError('~= takes two numbers at the least')
        return have.public >= wanted.public and _starts(have, wanted.epoch, wanted.release[:-1])
    if sign == '<=':
        return have.public <= wanted.public
    if sign == '>=':
        return have.public >= wanted.public
    early = lambda version: version.pre is not None or version.dev is not None      # noqa: E731
    if sign == '<':         # 2.0rc1 is not what <2.0 asks for
        return have.key < wanted.key and not (early(have) and not early(wanted) and have.base == wanted.base
                                                and (wanted.post is None or have.pre is None and have.post == wanted.post))
    # nor is 2.0.post1, or 2.0+cu130, what >2.0 asks for
    same = have.base == wanted.base and have.pre == wanted.pre and wanted.dev is None
    return have.key > wanted.key and not (same and have.post is not None and wanted.post is None or have.local and have.public == wanted.public)


def allows(ranges, have):
    """Whether the version `have` is one that `ranges` (">=1.20,<2") allows; early versions count."""
    have, rest = Version(have), ranges.strip()
    parts = [part.strip() for part in rest.split(',') if part.strip()]
    found = [ONE.fullmatch(part) for part in parts]
    if not all(found):
        raise ValueError('not a range: %s' % rest[:40])
    answers = [_one(have, one[1], one[2]) for one in found]       # each is read, so that one not understood is always said
    return all(answers)


def _here():
    full = platform.python_version()
    return dict(os_name=os.name, sys_platform=sys.platform, platform_machine=platform.machine(), platform_system=platform.system(),
                platform_python_implementation=platform.python_implementation(), implementation_name=sys.implementation.name,
                python_version='.'.join(full.split('.')[:2]), python_full_version=full, extra='')


def applies(marker, here=None):
    """Whether a marker (what follows the ;) is true here."""
    here, tokens, at = _here() if here is None else here, [], 0
    while marker[at:].strip():
        found = TOKEN.match(marker, at)
        if found is None:
            raise ValueError('not a marker: %s' % marker[:60])
        tokens.append((found.lastgroup, found[found.lastgroup]))
        at = found.end()

    def take(*wanted):
        if tokens and tokens[0][1] in wanted and tokens[0][0] != 'text':
            return tokens.pop(0)[1]
        return None

    def value():
        kind, text = tokens.pop(0) if tokens else ('', '')
        if kind == 'text':
            return None, text[1:-1]
        if kind == 'word' and text in here:
            return text, here[text]
        raise ValueError('not known in a marker: %s' % text[:40])

    def compared():
        if take('('):
            answer = either()
            if not take(')'):
                raise ValueError('not a marker: %s' % marker[:60])
            return answer
        name, left = value()
        sign = take('~=', '==', '!=', '<=', '>=', '<', '>', 'in') or ('not in' if take('not') and take('in') else None)
        other, right = value()
        if sign is None or (name is None) == (other is None):
            raise ValueError('not a marker: %s' % marker[:60])
        if sign in ('in', 'not in'):
            return (left in right) == (sign == 'in')
        if (name or other).startswith('python_'):
            if name is None:        # '3.10' <= python_version
                if sign == '~=':
                    raise ValueError('~= is about the version on its left: %s' % marker[:60])
                left, right, sign = right, left, {'<': '>', '>': '<', '<=': '>=', '>=': '<='}.get(sign, sign)
            return _one(Version(left), sign, right)
        if sign not in ('==', '!='):
            raise ValueError('a name has no order: %s' % marker[:60])
        return (left == right) == (sign == '==')

    def both():
        answer = compared()
        while take('and'):
            answer = compared() and answer
        return answer

    def either():
        answer = both()
        while take('or'):
            answer = both() or answer
        return answer

    answer = either()
    if tokens:
        raise ValueError('not a marker: %s' % marker[:60])
    return answer


def read(line):
    """(name, ranges, marker or None) of a plain package line."""
    found = LINE.fullmatch(line.strip())
    if found is None:
        raise ValueError('not a package line: %s' % line[:60])
    return found[1], found[2].strip(), found[3]
