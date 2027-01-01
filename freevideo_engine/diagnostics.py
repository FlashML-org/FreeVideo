"""Collect bounded local support files, even when setup or CUDA cannot start.

Python 3.9 stdlib only. Nothing is uploaded; original reports and media are kept.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from urllib.parse import quote
import zipfile
import platform

from . import execution_paths
from . import long_paths
from . import host_arch
from . import engine_text
from .long_paths import io_path, resolved, plain, plain_text, AUTHORIZATION, EMAIL
from . import report_addresses
from . import log_tail
from . import network
from . import __version__
from .bootstrap import DEFAULT_ROOT
from .installed_entry import INSTALLED_ONLY
from .system import windows, venv_python, system_memory, nvidia_smi, bootstrap_root


FILE_LIMIT = 512 * 1024
TOTAL_LIMIT = 12 * 1024 * 1024
FILE_COUNT = 256
NAMES = {'report.json', 'report.csv', 'inventory.json', 'case.json', 'status.json',
         'prompt-rewrite.json',
         'plan.json', 'machine.before.json', 'comparison.json', 'profile.json',
         'result.json', 'gpu.csv', 'ram.jsonl', 'network.jsonl', 'optimization.json', 'storage.json', 'kernel-capabilities.json'}
SENSITIVE_FILES = frozenset(('lan-password.json', 'lan-devices.json', 'lan-assistant.json', 'lan-programs.json'))
# What stands before the @ in the address of a site or a proxy, up to the last one before the host: the name and the
# password may each hold an @, and a name alone may be a token.
SIGN_IN = re.compile(r'(?i)((?:https?|socks[45]?[ah]?)://)[^\s/\x27\x22]+@')
GPU_UUID = re.compile(r'\b(?:GPU|MIG)-[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\b')
SENSITIVE = re.compile(r'(?:^|[_-])(?:token|password|secret|credential|api[_-]?key)(?:$|[_-])', re.I)
# Path-bearing fields are retained only as installation-relative names (when a
# known report root is available) or as a basename under ``<PATH>``.  Reports
# are often collected from an installation whose model/config paths live
# elsewhere, so replacing only the current installation root is insufficient.
PATH_KEYS = frozenset(('base', 'checkpoint', 'encoder', 'output', 'directory',
                       'retained', 'sample_csv', 'path', 'root', 'command'))
# Shared with the download error text, which is redacted before it reaches a report.
ABSOLUTE_PATH = long_paths.ABSOLUTE_PATH


SHORT_PROMPT = 4
# Scripts written without spaces between words (Myanmar, Hangul, Khmer, CJK, kana, Thai,
# Lao and others): a short prompt in one is removed at any position. web/error_panel.js
# has the same ranges (NO_WORD_BOUNDARY); a test compares the two.
NO_WORD_BOUNDARY_RANGES = (
    (0x0e00, 0x0eff), (0x1000, 0x109f), (0x1100, 0x11ff), (0x1780, 0x17ff), (0x19e0, 0x19ff),
    (0x2e80, 0x2fdf), (0x3005, 0x3007), (0x3021, 0x3029), (0x3038, 0x303b), (0x3040, 0x30ff),
    (0x3130, 0x318f), (0x31f0, 0x31ff), (0x3400, 0x4dbf), (0x4e00, 0x9fff), (0xa960, 0xa97f),
    (0xa9e0, 0xa9ff), (0xaa60, 0xaa7f), (0xac00, 0xd7ff), (0xf900, 0xfaff), (0xff66, 0xff9f),
    (0xffa0, 0xffdc), (0x1b000, 0x1b16f), (0x20000, 0x3134f))
NO_WORD_BOUNDARY = re.compile('[%s]' % ''.join('%s-%s' % (chr(low), chr(high)) for low, high in NO_WORD_BOUNDARY_RANGES))


LORA_FILE_ERROR = re.compile(r'(\bThe LoRA \\*")[^\n]*?(\\*" is (?:not in your ComfyUI loras folders|not a \.safetensors file))')

LORA_FILE_PLACEHOLDER = re.compile(r'\bThe LoRA "<LoRA file>"( is (?:not in your ComfyUI loras folders|not a \.safetensors file))')


# A LoRA file is named by the person (often after a face or a client). Its field says what it is, and so does the
# folder it is read from: `loras`, whatever stands under it. Other weight files (the models) keep their names.
LORA_LABEL = '<LoRA>'
LORA_KEYS = frozenset(('lora', 'loras', 'lora_name', 'lora_names', 'lora_file', 'lora_files', 'lora_path', 'lora_paths'))
LORA_ROW_KEYS = frozenset(('name', 'file', 'path', 'lora'))
LORA_SUFFIX = r'\.(?:safetensors|ckpt|pt)\b'
_PART = r'[^\\/\n"\'<>|:*?]+'   # one component of a path, spaces included
LORA_IN_FOLDER = re.compile(r'(?i)(?<![A-Za-z0-9])(loras[\\/]+)(?:' + _PART + r'[\\/]+)*?' + _PART + '?(' + LORA_SUFFIX + ')')

# Loads the page service without starting it. One that hangs says where it stands and ends, before the time a command has.
PAGE_SERVICE_LOADS = (INSTALLED_ONLY + "import faulthandler,time;faulthandler.dump_traceback_later(10,exit=True);began=time.monotonic();"
                      "sys.path.insert(0,sys.argv[1]);import freevideo_engine.page_service;"
                      "print('The page service loaded in %.1f s'%(time.monotonic()-began))")


def plain_lora_file(text):
    """A report keeps the placeholder; text a person reads says "the selected LoRA file" instead of a template mark."""
    return LORA_FILE_PLACEHOLDER.sub(r'The selected LoRA file\1', text)


# Fields a person fills in (a folder, a scene, a work, a character); the same fields of a request the report is made from.
NAME_KEYS = frozenset(('title', 'scene', 'scene_name', 'character', 'character_name', 'library', 'library_name', 'folder',
                       'folder_name', 'work', 'work_title', 'project', 'project_name'))
# Their descriptions and lines: text the person wrote, hidden like a prompt (inside a screenplay only: the engine's own
# records have an `action` too).
TEXT_KEYS = frozenset(('look', 'voice', 'style', 'action', 'framing', 'camera', 'sound', 'line', 'how'))
# Records the engine writes about itself: a `name` there is a model, a node, a preset or a graphics card, which a report keeps.
MACHINE_KEYS = frozenset(('gpu', 'gpus', 'machine', 'system', 'models', 'nodes', 'preset', 'presets', 'resources', 'devices'))

MEDIA_KEYS = frozenset(('image', 'images', 'audio', 'video', 'filename', 'file_name', 'reference', 'references',
                        'reference_image', 'reference_audio', 'reference_video', 'first_frame', 'last_frame', 'input_file', 'media'))


TRUNCATED = '<TRUNCATED: middle omitted>'        # between the two ends read_bounded keeps


def _own_record(path):
    """(what a small record of this installation holds, whether that is all of it). Windows refuses a file for the moment
    another program has it open."""
    for wait in (.1, .3, .6, None):
        try:
            value = json.loads(io_path(path).read_text(encoding='utf-8'))
            return (value, True) if isinstance(value, dict) else ({}, False)
        except FileNotFoundError:
            return {}, True
        except PermissionError:
            if wait is None:
                return {}, False
            time.sleep(wait)
        except (OSError, ValueError, RecursionError):
            return {}, False


class Redactor:
    def __init__(self, replacements=()):
        self.replacements = sorted(((str(a), b) for a, b in replacements if len(str(a)) > 1),
                                   key=lambda pair: len(pair[0]), reverse=True)
        self.prompts = set()
        self.secrets = set()
        self.files = set()
        self.loras = set()
        self.names = set()
        from . import download_mirror
        self.addresses = download_mirror.hidden()       # of a person's own source of models
        self.known = set()   # what a person called things, as written (lower case, spaces joined)

    NAME_LABEL = '<NAME REMOVED>'
    # The fields the engine fills with its own fixed sentences and labels (read from the reports it writes). Any other
    # field may hold what a person wrote or an error that quotes it: it counts as theirs, and hides more.
    ENGINE_FIELDS = re.compile(r'(?:.*_(?:scope|metric|note|notes|policy|mode|config|observation)|notes|reasons|evidence|alignment|'
                               r'accounting|precision|summary|free_line|gpu_report|gpu|gpu_name|[\w.-]+\.log)', re.I)

    @classmethod
    def engine_field(cls, key):
        """Whether the field called `key` holds only what the engine wrote."""
        return bool(cls.ENGINE_FIELDS.fullmatch(str(key)))

    def _own_name(self, text):
        return isinstance(text, str) and ' '.join(text.split()).lower() in self.known

    def structured(self, value, parent=None):
        """The report's data with prompts, paths and file names taken out. A name a person gave (learn_names)
        is replaced where it is written, in its field, a character's key or a cast list; it is searched for in text
        only where no field says so."""
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if parent == 'characters' and self._own_name(key):
                    key = self.NAME_LABEL if self.NAME_LABEL not in value else key
                lowered = str(key).lower()
                if self._own_name(item) and (lowered in NAME_KEYS or (lowered == 'name' and parent not in MACHINE_KEYS)):
                    result[key] = self.NAME_LABEL
                    continue
                if lowered in LORA_KEYS or (parent in ('loras', 'adapters') and lowered in LORA_ROW_KEYS):
                    if isinstance(item, str):
                        result[key] = self._lora(item)
                        continue
                    if isinstance(item, list):
                        result[key] = [self._lora(one) if isinstance(one, str) else self.structured(one, 'loras')
                                       for one in item]
                        continue
                if key.lower() in ('prompt', 'negative_prompt', 'prompt_text'):
                    if isinstance(item, str) and item:
                        self.prompts.add(item)
                    result[key] = '<PROMPT REMOVED>'
                elif lowered == 'skills' and not isinstance(item, list):
                    result[key] = self.NAME_LABEL if item else item
                elif lowered == 'skills':
                    # Writing styles: their names and texts are somebody's own words, and learned so that an error that repeats them
                    # loses them too. What is said of them (how much was read) stays.
                    for row in item:
                        if isinstance(row, dict):
                            self._learn_name(row.get('name'))
                            if isinstance(row.get('text'), str) and row['text'].strip():
                                # Its short lines are anybody's words ("video"): a log keeps those.
                                self.prompts.update(self._spellings(row['text']))
                                self.prompts.update(line for line in row['text'].splitlines() if len(line.strip()) >= 20)
                    result[key] = [{part: self.NAME_LABEL if part in ('name', 'text') else held for part, held in row.items()}
                                   if isinstance(row, dict) else self.NAME_LABEL for row in item]
                elif lowered == 'plugin_node' and isinstance(item, dict):
                    # What an edit was asked with, the description it used, and what its work was called: fields a plugin named itself, so no name tells
                    # which of them hold somebody's words or files. Left out whole, and learned for a log that repeats them.
                    self._learn_name(item.get('title'))
                    self._learn_given([item.get('given'), item.get('answer')])
                    result[key] = self.structured({part: held for part, held in item.items() if part not in ('given', 'title', 'answer')}, lowered)
                elif SENSITIVE.search(key) or key.lower() in (
                        'gpu_uuid', 'machine_id', 'device_uuid', 'hostname', 'username', 'computer_name'):
                    if isinstance(item, str) and len(item) >= 8:
                        self.secrets.add(item)
                    result[key] = '<REDACTED>'
                elif key.lower() in MEDIA_KEYS and self._media(item):
                    result[key] = self._media(item, learn=True)
                elif self._path_key(key) and isinstance(item, str):
                    result[key] = self.path(item)
                else:
                    result[key] = self.structured(item, str(key).lower())
            return result
        if isinstance(value, list):
            return [self.NAME_LABEL if parent == 'cast' and self._own_name(item) else self.structured(item, parent)
                    for item in value]
        return value

    def learn_names(self, value, key=None):
        """Learn what a person called things in a request (a work, a folder, a scene, a character) and wrote about them.

        A name is hidden where it appears in the report's text; a Latin one needs 4 characters (as a prompt does, and
        only as a whole word), one in a script without word boundaries 2. A `name` is learned only inside a screenplay,
        a character or a cast, never in the engine's own records (MACHINE_KEYS)."""
        if isinstance(value, dict):
            screenplay = 'characters' in value or 'shots' in value
            for field, item in value.items():
                lowered = str(field).lower()
                if lowered in MACHINE_KEYS:
                    continue
                if lowered == 'characters' and isinstance(item, dict):
                    for ident, person in item.items():
                        self._learn_name(ident)
                        if isinstance(person, dict):
                            self._learn_name(person.get('name'))
                        self.learn_names(person, 'characters')
                elif isinstance(item, str):
                    if lowered in NAME_KEYS or (lowered == 'name' and screenplay) or (lowered == 'name' and key == 'characters'):
                        self._learn_name(item)
                    elif lowered in TEXT_KEYS and (key in ('characters', 'shots', 'lines') or (lowered == 'style' and screenplay)):
                        self._learn_text(item)
                elif lowered == 'cast' and isinstance(item, list):
                    for one in item:
                        self._learn_name(one)
                else:
                    self.learn_names(item, lowered)
        elif isinstance(value, list):
            for item in value:
                self.learn_names(item, key)

    def _learn_given(self, value):
        """The words and the files among what an edit was asked with. Short ones are anybody's ("video"): a log keeps those."""
        if isinstance(value, (dict, list)):
            self.structured(value)      # a field called prompt, whatever its length
            for one in value.values() if isinstance(value, dict) else value:
                self._learn_given(one)
        elif self._is_media(value):
            self._media(value, learn=True)
        elif isinstance(value, str) and (' ' in value.strip() or not value.isascii()):      # an id or a choice has neither
            least = 20 if value.isascii() else 8
            if len(value.strip()) >= least:
                self.prompts.update(self._spellings(value))
                self.prompts.update(line for line in value.splitlines() if len(line.strip()) >= least)

    def _learn_name(self, name):
        if isinstance(name, str):
            name = ' '.join(name.split())
            # A name that is only digits and dots reads like a version or a size ("1.5.2", "12.0"): not learned.
            if re.fullmatch(r'[\d.,\s]*', name):
                return
            if len(name) >= SHORT_PROMPT or (len(name) >= 2 and NO_WORD_BOUNDARY.search(name)):
                self.known.add(name.lower())
                self.names.update(self._spellings(name))
                self.names.add(name.replace(' ', '%20'))
                self.names.add(quote(name))     # as an address writes it

    @staticmethod
    def _hide_name(value, name, engine=False):
        """Hide a name wherever it stands but in the engine's own sentences (engine_text, read from the code): a script
        without word boundaries anywhere; one word only as a whole word (a letter next to it keeps it, a digit or an
        underscore does not: `Jonq_wedding`); several words in any case, with any spaces between. Only in a section the
        engine wrote itself (`engine`: a log, a diagnostic field) its sentences and labels keep their words; a field that
        may quote what a person wrote is not one, and hides the name everywhere."""
        label = '<NAME REMOVED>'
        if NO_WORD_BOUNDARY.search(name) or '\\u' in name:
            pattern, flags = re.escape(name), 0
        else:
            words = re.split(r'(?:\s|%20)+', name)
            body = r'(?:\s|%20)+'.join(re.escape(word) for word in words)
            flags = re.I
            if len(words) == 1:
                pattern = ((r'(?<![^\W\d_])' if name[0].isalnum() else '') + body
                           + (r'(?![^\W\d_])' if name[-1].isalnum() else ''))
            else:
                pattern = body
        if not re.search(pattern, value, flags):
            return value
        if not engine:
            return re.sub(pattern, label, value, flags=flags)
        covered = {}
        def keep(found):
            # What is covered is worked out once for the text and the spelling that stands there.
            spelling = found.group(0).lower()
            if spelling not in covered:
                covered[spelling] = engine_text.covered(value, spelling)
            return found.group(0) if found.start() in covered[spelling] else label
        return re.sub(pattern, keep, value, flags=flags)

    def learn_acceleration(self, root):
        """Learn what a person called the levels they saved on the acceleration page, and the LoRAs they added there or on the
        models page, with where those came from. What FreeVideo itself offers keeps its name. False when one of the two records
        is there and cannot be read: a log could then repeat a name nobody knows. They are read here as they are written, for
        their own readers take a damaged one for empty and leave out rows of a later version."""
        from .accel_sets import Sets, named
        from .lora_repo import GENERIC, Added
        kept, known = _own_record(Sets(root).path)
        loras, too = _own_record(Added(root).path)
        rows = lambda value, kind: value if isinstance(value, kind) else kind()
        for row in rows(kept.get('sets'), list):
            name = row.get('name') if isinstance(row, dict) else None
            if isinstance(name, str):
                self._learn_name(name)
                self._learn_name(named(name))
        pieces = [(row, row['piece'].get('source'), row['piece'].get('show')) for row in rows(kept.get('added'), list)
                  if isinstance(row, dict) and isinstance(row.get('piece'), dict)]
        for row, source, shown in [*pieces, *((row, row.get('source'), row) for row in rows(loras.get('loras'), dict).values() if isinstance(row, dict))]:
            if row.get('official') is True:
                continue
            source, shown = (value if isinstance(value, dict) else {} for value in (source, shown))
            self._learn_name(source.get('repo'))
            for text in (source.get('file'), shown.get('name'), shown.get('file')):
                base = re.split(r'[\\/]', text)[-1] if isinstance(text, str) else ''
                if base and re.sub('(?i)' + LORA_SUFFIX + '$', '', base).lower() not in GENERIC:
                    self._lora(base)
        # One that was damaged and set aside is not read any more, though older logs may still name what stood in it: what can be made out.
        for path in sorted(Sets(root).path.parent.glob('accel-unreadable-*.json'))[-5:]:
            try:
                text = io_path(path).read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            for key, said in re.findall(r'"(name|file|repo)"\s*:\s*("(?:[^"\\]|\\.)*")', text):
                try:
                    said = json.loads(said)
                except ValueError:
                    continue
                stem = re.sub('(?i)' + LORA_SUFFIX + '$', '', re.split(r'[\\/]', said)[-1])
                self._learn_name(said if key == 'repo' else None if stem.lower() in GENERIC else stem)
        shaped = lambda value, kind: isinstance(value, kind) and all(isinstance(row, dict) for row in (value.values() if kind is dict else value))
        return (known and too and shaped(kept.get('sets', []), list) and shaped(kept.get('added', []), list)
                and all(isinstance(row.get('piece'), dict) for row in kept.get('added', ())) and shaped(loras.get('loras', {}), dict))

    def _learn_text(self, text):
        if text.strip():
            self.prompts.update(self._spellings(text))
            self.prompts.update(line for line in text.splitlines() if line.strip())

    def _lora(self, item):
        """The value of a field that names a LoRA, as `<LoRA>` with its extension; the name is learned, so that logs
        and errors that repeat it lose it too."""
        base = re.split(r'[\\/]', item.rstrip('\\/'))[-1]
        if not base or base.startswith('<') or base == 'None':
            return item
        found = re.search('(?i)' + LORA_SUFFIX + '$', base)
        suffix = found.group(0) if found else ''
        stem = base[:len(base) - len(suffix)]
        if suffix and len(base) > len(suffix):
            self.loras.update((spelling, LORA_LABEL + suffix) for spelling in (*self._spellings(base), quote(base)))
        self._learn_name(stem)
        return LORA_LABEL + suffix

    @staticmethod
    def _spellings(text):
        return {text, repr(text)[1:-1], json.dumps(text, ensure_ascii=True)[1:-1], json.dumps(text, ensure_ascii=False)[1:-1]}

    @staticmethod
    def _is_media(item):
        return isinstance(item, str) and 0 < len(item) <= 260 and '\n' not in item and long_paths.MEDIA_NAME.match(item) is not None

    def _media(self, item, learn=False):
        """The value of a field that names a picture, clip or sound, as `<FILE>.ext`; a list of them the same way."""
        if isinstance(item, list):
            found = [self._media(one, learn) or one for one in item]
            return found if any(self._is_media(one) for one in item) else None
        if not self._is_media(item):
            return None
        if learn:
            base = re.split(r'[\\/]', item.rstrip('\\/'))[-1]
            if long_paths.media_name(base) != base and len(base) > 3:
                self.files.update((base, json.dumps(base, ensure_ascii=False)[1:-1], json.dumps(base)[1:-1], repr(base)[1:-1]))
        return long_paths.media_name(re.split(r'[\\/]', item.rstrip('\\/'))[-1]) if not item.startswith('<') else item

    def text(self, value, engine=False):
        """The text with what must not leave removed. `engine`: the text is a section the engine wrote (a log, a diagnostic
        field), where its own sentences keep a name's word (engine_text); any other text hides a name wherever it stands."""
        # A log end taken by log_tail has its home folder hidden as <HOME>; the rules below know it as a path.
        value = log_tail.restore_home(plain_text(value))
        for name, label in sorted(self.loras, key=lambda pair: len(pair[0]), reverse=True):
            value = value.replace(name, label)
        value = LORA_IN_FOLDER.sub(r'\1<LoRA>\2', value)
        for name in sorted(self.files, key=len, reverse=True):
            value = value.replace(name, long_paths.media_name(name) if name in self.files and name[-1:] != '\\' else name)
        forms = self._forms()
        if TRUNCATED in value:
            before, after = value.split(TRUNCATED, 1)
            value = self._hide_cut(before, forms, end=True) + TRUNCATED + self._hide_cut(after, forms)
        for prompt in forms:
            value = self._hide_prompt(value, prompt)
        value = self._hide_pieces(value, forms)
        for name in sorted(self.names, key=len, reverse=True):
            value = self._hide_name(value, name, engine)
        for secret in sorted(self.secrets, key=len, reverse=True):
            value = value.replace(secret, '<REDACTED>')
        for pattern, label in self.addresses:
            value = pattern.sub(label, value)
        for source, target in self.replacements:
            value = value.replace(source, target)
        # The error for a LoRA that cannot be found names the file in the app; a report keeps the reason only
        # (the same rule as the page's report in web/error_panel.js).
        value = LORA_FILE_ERROR.sub(r'\1<LoRA file>\2', value)
        # An address keeps the path report_addresses keeps (on a repository host only FreeVideo's own
        # repositories), with no query or fragment; then no user or password, authorization or email.
        value = report_addresses.sub_addresses(report_addresses.URL, report_addresses.record, value)
        value = SIGN_IN.sub(r'\1<REDACTED>@', value)
        value = AUTHORIZATION.sub(r'\1\2\3<REDACTED>', value)
        value = EMAIL.sub('<REDACTED>', value)
        value = GPU_UUID.sub('<REDACTED>', value)
        value = re.sub(r'\b(?:hf|fvp)_[A-Za-z0-9_-]{8,}\b', '<REDACTED>', value)
        value = re.sub(r'(?i)(Bearer\s+)[A-Za-z0-9._~+/-]+', r'\1<REDACTED>', value)
        value = re.sub(r'(?i)(\b[\w-]{0,64}(?:token|password|secret|api[_-]?key)\s*[=:]\s*)[^\s,;&]+',
                       r'\1<REDACTED>', value)
        # Keep diagnostics useful without exposing arbitrary user directories.
        # The callback returns only a stable placeholder and the final path
        # component, which is enough to identify a binary/config/log while
        # removing usernames, drive letters, mounts and parent directories.
        value = long_paths.media_references_removed(value)
        value = ABSOLUTE_PATH.sub(self._path_match, value)
        # A picture, clip or sound a person named: its kind and the reason stay, the name does not.
        return long_paths.media_names_removed(value)

    def _forms(self):
        return sorted({form for prompt in self.prompts for form in self._written(prompt)}, key=len, reverse=True)

    def begun_inside(self, value):
        """The text of a log that was cut before it, without the rest of a prompt the cut went through."""
        return self._hide_cut(value, self._forms())

    @staticmethod
    def _hide_cut(value, forms, end=False, label='<PROMPT REMOVED>'):
        """Remove what a cut left of a prompt at the beginning of `value` (its last lines or words), or at its `end` (its first ones),
        however short: next to a cut it is no accident that the words are the same. Blanks and line ends may differ."""
        longest = 0
        for form in forms:
            words = ' '.join(form.split())
            near = value[-2 * len(form) - 256:] if end else value[:2 * len(form) + 256]
            places = [(found.start(), found.end()) for found in re.finditer(r'[\s\ufffd]+|\S', near)]       # \ufffd: half a letter
            if places and re.match(r'[\s\ufffd]', near[places[0][0]]):
                places = places[1:]
            if places and re.match(r'[\s\ufffd]', near[places[-1][0]]):
                places = places[:-1]
            shown = ''.join(' ' if re.match(r'[\s\ufffd]', near[start]) else near[start] for start, _ in places)
            for left in range(len(words)):
                piece = words[:len(words) - left] if end else words[left:]
                if len(piece) < (2 if NO_WORD_BOUNDARY.search(piece) else 3):
                    break
                if not (shown.endswith(piece) if end else shown.startswith(piece)):
                    continue
                beside = shown[-len(piece) - 1:-len(piece)] if end else shown[len(piece):len(piece) + 1]
                edge = piece[0] if end else piece[-1]
                if beside.isalnum() and edge.isalnum() and not NO_WORD_BOUNDARY.search(beside + edge):
                    continue            # only a part of a longer word
                longest = max(longest, len(near) - places[len(places) - len(piece)][0] if end else places[len(piece) - 1][1])
                break
        if not longest:
            return value
        return value[:-longest] + label if end else label + value[longest:]

    @staticmethod
    def _written(prompt):
        """The prompt as it is, and as a quoted value in an error or a JSON line shows it: a line break as \\n, a quote
        with a backslash, letters outside ASCII as they are or as \\u codes."""
        return {prompt, repr(prompt)[1:-1], json.dumps(prompt)[1:-1], json.dumps(prompt, ensure_ascii=False)[1:-1]}

    @staticmethod
    def _hide_pieces(value, prompts, label='<PROMPT REMOVED>'):
        """Remove what is left of a prompt that is not there whole: its lines written one by one, only its beginning, or
        what the cut of a long log left of it. A piece counts from about 25 characters on, from about 10 in a script
        without word boundaries; fewer may be anybody's words."""
        gone = bytearray(len(value))     # over all ways a prompt is written: where one stops, another may go on
        for prompt in prompts:
            size, step = (48, 12) if '\\u' in prompt else (8, 2) if NO_WORD_BOUNDARY.search(prompt) else (20, 5)
            if len(value) < size:
                continue
            # Most of a report's values are short: see from their side whether anything can be found at all.
            if len(value) < len(prompt) and not any(value[at:at + size] in prompt for at in range(len(value) - size + 1)):
                continue
            seen, mine = set(), None
            for start in range(0, len(prompt) - size + 1, step):
                piece = prompt[start:start + size]
                if piece in seen or not any(ch.isalnum() for ch in piece):
                    continue
                seen.add(piece)
                at = value.find(piece)
                while at >= 0:
                    mine = mine or bytearray(len(value))
                    if mine[at] and mine[at + size - 1]:      # found from an earlier piece: go on behind it
                        after = mine.find(0, at)
                    else:
                        first, after, left, right = at, at + size, start, start + size
                        while first and left and value[first - 1] == prompt[left - 1]:
                            first, left = first - 1, left - 1
                        while after < len(value) and right < len(prompt) and value[after] == prompt[right]:
                            after, right = after + 1, right + 1
                        mine[first:after] = gone[first:after] = b'\1' * (after - first)
                    at = value.find(piece, after) if after > 0 else -1
        kept, at = [], 0
        while (first := gone.find(1, at)) >= 0:
            after = gone.find(0, first)
            kept += value[at:first], label
            at = after if after >= 0 else len(value)
        return ''.join(kept) + value[at:] if kept else value

    @staticmethod
    def _hide_prompt(value, prompt, label='<PROMPT REMOVED>'):
        """Remove a prompt; one under 4 characters only as a whole word.

        "2" must not turn "2.00 GiB" into "<PROMPT REMOVED>.00 GiB". A short prompt is
        not removed next to a letter (digits and underscores do not protect it:
        "cat_0001", "Li2024@example.com"); a prompt of digits only is not removed next
        to a digit or inside a decimal number. A side that is itself a symbol ("@xy",
        "C++") has no such limit; a prompt in a script without word boundaries goes
        everywhere, and so does any prompt of 4 characters or more."""
        if len(prompt) >= SHORT_PROMPT or NO_WORD_BOUNDARY.search(prompt):
            return value.replace(prompt, label)
        if not any(ch.isalnum() for ch in prompt):
            return value  # spaces, ".", "-": nothing to hide, and removing them would ruin the text
        digits = prompt.isascii() and prompt.strip('0123456789.,') == '' and any(ch.isdigit() for ch in prompt)
        near = r'\d' if digits else r'[^\W\d_]'
        left = '(?<!%s)' % near if prompt[0].isalnum() or prompt[0] == '_' else ''
        right = '(?!%s)' % near if prompt[-1].isalnum() or prompt[-1] == '_' else ''
        if digits:
            left += r'(?<!\d[.,])'
            right += r'(?![.,]\d)'
        return re.sub(left + re.escape(prompt) + right, label, value)

    @staticmethod
    def _path_match(match):
        return long_paths.path_match(match)

    @staticmethod
    def _path_key(key):
        lowered = str(key).lower()
        return lowered in PATH_KEYS or lowered.endswith(('_path', '_paths', '_dir', '_root', '_report'))

    _path_placeholder = staticmethod(long_paths.path_placeholder)

    def path(self, value):
        """Return a slash-normalized relative path safe for a shared report."""
        cleaned = self.text(value)
        # ``text`` already handles arbitrary absolute paths.  Keep known
        # placeholders such as <RUN>/video.mp4 and ordinary relative paths.
        return cleaned.replace('\\', '/')

    def data(self, raw, suffix):
        # Windows PowerShell 5.1 redirects native output as UTF-16 by default.
        encoding = 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
        value = raw.decode(encoding, errors='replace')
        def clean(item, key=''):
            if isinstance(item, dict):
                return {self.text(k): (self.path(v) if self._path_key(k) and isinstance(v, str)
                                       else clean(v, k)) for k, v in item.items()}
            if isinstance(item, list):
                return [clean(v, key) for v in item]
            return self.text(item, engine=self.engine_field(key)) if isinstance(item, str) else item
        if suffix in ('.json', '.jsonl'):
            try:
                if suffix == '.json':
                    value = json.dumps(clean(self.structured(json.loads(value))), ensure_ascii=False, indent=2) + '\n'
                else:
                    rows = [self.structured(json.loads(line)) for line in value.splitlines()]
                    value = '\n'.join(json.dumps(clean(row)) for row in rows) + '\n'
                return value.encode('utf-8')
            except (ValueError, TypeError):
                # Keep corrupt failure reports readable; do not discard the evidence.
                value = re.sub(r'(?i)("(?:negative_)?prompt"\s*:\s*)"(?:[^"\\]|\\.)*"',
                               r'\1"<PROMPT REMOVED>"', value)
        return self.text(value, engine=True).encode('utf-8')


def read_bounded(path, limit=FILE_LIMIT):
    path = io_path(path)
    if windows():
        from .win32 import open_regular
        descriptor = open_regular(path)
    else:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('Not a regular file')
        if info.st_size <= limit:
            return stream.read(limit), False
        # Logs/telemetry retain both startup and the final failure, with a visible gap.
        # The home folder is hidden in what is read, a window beyond each cut, before the cut is made: a cut inside
        # a path would leave a part of it that nothing recognizes afterwards.
        half = limit // 2
        head = log_tail.head_of(stream.read(half + log_tail.WINDOW), half)
        start = max(half, info.st_size - half)
        stream.seek(max(half, start - log_tail.WINDOW))
        return head + b'\n' + TRUNCATED.encode() + b'\n' + log_tail.end_of(stream.read(half + 2 * log_tail.WINDOW), half), True


def read_complete(path):
    """Read one regular diagnostic file in full for an explicit user export."""
    path = io_path(path)
    if windows():
        from .win32 import open_regular
        descriptor = open_regular(path)
    else:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('Not a regular file')
        return stream.read(), False


def is_link(path):
    try:
        info = path.lstat()
        return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)
    except OSError:
        return True


def report_files(directory):
    for current, directories, files in os.walk(directory, followlinks=False):
        directories[:] = sorted(name for name in directories
                                if not name.startswith('.') and not name.endswith('.artifacts')
                                and not is_link(Path(current) / name)
                                and name not in ('models', 'envs', 'vendor', 'downloads', 'compiler', 'kernel-cache'))
        for name in sorted(files, key=lambda n: (not n.endswith('.json'), n)):
            # Include every small diagnostic sidecar written by a generation
            # worker.  Media, tensors, model weights and prompt.txt stay out
            # of the bundle through the directory and suffix filters above.
            if name in NAMES or name.endswith(('.log', '.jsonl', '.request.json', '.debug.json',
                                               '.encoding.json', '.engine.json', '.memory.json',
                                               '.gpu.json', '.sampling-memory.json', '.comfy-request.json',
                                               'comfy-request.json', 'agent-generation-poll.json')):
                yield Path(current) / name


def latest(root, category):
    parent = root / category
    if not parent.is_dir() or is_link(parent):
        return None
    directories = [p for p in parent.iterdir() if p.is_dir() and not is_link(p)]
    return max(directories, key=lambda p: p.name) if directories else None


def web_files(root, machine):
    """FreeVideo's page files in the source ComfyUI served, against that source's manifest."""
    sources = []
    try:
        sources.append(json.loads((root / 'logs/page-check.json').read_text(encoding='utf-8')).get('source'))
    except (OSError, ValueError, AttributeError):
        pass
    sources.append(machine.get('source'))
    for source in sources:
        if not isinstance(source, str) or not source:
            continue
        source = io_path(source)
        try:
            rows = json.loads((source / 'launcher-source.json').read_text(encoding='utf-8'))['sha256']
            rows = rows if isinstance(rows, dict) else None
        except (OSError, ValueError, KeyError, TypeError):
            rows = None
        if not (source / 'web').is_dir():
            return dict(source=plain(source), error='The web folder is missing')
        present = {p.relative_to(source).as_posix(): p for p in (source / 'web').rglob('*') if p.is_file()}
        expected = {k: v for k, v in (rows or {}).items() if k.startswith('web/')}
        changed = []
        for name in sorted(set(expected) & set(present)):
            try:
                if hashlib.sha256(present[name].read_bytes()).hexdigest() != expected[name]:
                    changed.append(name)
            except OSError:
                changed.append(name)
        return dict(source=plain(source), manifest=rows is not None, files=len(present),
                    missing=sorted(set(expected) - set(present)), changed=changed,
                    extra=sorted(set(present) - set(expected)) if rows is not None else [])
    return dict(error='No FreeVideo source is recorded')


def windows_state(bootstrap):
    """The system section of a Windows report."""
    return {'platform': platform.platform(),
            'windows_version': platform.win32_ver(), 'machine': platform.machine(),
            'host_arch': host_arch.detect(),
            'memory': system_memory(), 'cpu': platform.processor(),
            'executables': {name: shutil.which(name) for name in ('git', 'curl', 'cl', 'nvcc')},
            'cuda_paths': {k: v for k, v in os.environ.items() if k == 'CUDA_PATH' or k.startswith('CUDA_PATH_V')},
            'bootstrap_log': plain(bootstrap / 'bootstrap.log') if bootstrap is not None else None}


GENERATIONS_ENTRY = 'generations/recent.json'
GENERATIONS_KEPT = 5
GENERATION_FILE_LIMIT = 32 * 1024 * 1024


def _generation_outputs(root, comfy):
    """The ComfyUI output folders this installation can have written into."""
    folders = []
    if comfy is not None:
        folders += [Path(comfy) / 'output', Path(comfy) / 'ComfyUI' / 'output']
    if root is not None:
        try:
            raw, truncated = read_bounded(io_path(Path(root) / 'machine.json'))
            recorded = None if truncated else json.loads(raw).get('comfy_root')
        except (OSError, ValueError, AttributeError):
            recorded = None
        if isinstance(recorded, str) and recorded:
            folders.append(Path(recorded) / 'output')
        if Path(root).name == 'FreeVideo-engine':
            folders.append(Path(root).parent / 'output')
    return folders


def _invalid_pixels(report, message):
    """A decode that returned non-numbers: by what the engine recorded, not by the wording shown to the user."""
    return bool((report.get('engine') or {}).get('decode_invalid')
                or str(message).startswith(('InvalidPixels(', 'DecoderFilesDamaged('))
                or 'video decoder produced invalid pixels' in str(message))


def recent_generations(root, comfy=None):
    """The newest generations' technical record, newest first. Each row is built field by field from numbers and
    fixed labels (diagnostic_summary.summary_report); no text of a request, error or file name is carried over."""
    from . import finished_records, report_later
    from .diagnostic_summary import summary_report, _failure_kind, _label
    found = {}
    for folder in _generation_outputs(root, comfy):
        try:
            for run in io_path(Path(folder) / 'FreeVideo').glob('*/*'):
                if is_link(run) or is_link(run.parent):
                    continue
                report_later.wait(run / 'video.mp4', 5.)
                for name in ('video.debug.json', finished_records.PACKED, 'video.live.debug.json'):
                    path = run / name
                    if path.is_file() and not is_link(path):
                        found[os.path.normcase(str(path.resolve()))] = (path.stat().st_mtime, path)
                        break
        except OSError:
            continue
    rows = []
    for written, path in sorted(found.values(), key=lambda item: item[0], reverse=True):
        try:
            if path.stat().st_size > GENERATION_FILE_LIMIT:
                continue
            report = json.loads(finished_records.report(path.parent) or b'' if path.name == finished_records.PACKED else path.read_bytes())
            row = summary_report(report)
            version = (report.get('runtime_code') or {}).get('version')
            row.pop('version', None)
            if _label(version):
                row['version'] = version
            message = ((report.get('engine') or {}).get('error') or (report.get('bridge') or {}).get('error'))
            if message:
                row['error_kind'] = ('invalid_pixels' if _invalid_pixels(report, message) else _failure_kind(message))
        except Exception:
            # A damaged or unfamiliar report is left out; the export itself must not fail over one.
            continue
        row['written_epoch'] = int(written)
        rows.append(row)
        if len(rows) == GENERATIONS_KEPT:
            break
    return rows


def generations_record(root, comfy=None):
    """The exact bytes of the report's generations entry; empty when there is none. A caller that shows them
    before saving passes the same bytes to collect, so what was read is what is written."""
    rows = recent_generations(root, comfy)
    if not rows:
        return b''
    return (json.dumps(dict(generations=rows), ensure_ascii=False, indent=1, sort_keys=True) + '\n').encode('utf-8')


def last_starts(folder, most=5):
    """What the launcher noted of its last starts of the page service, newest first: what another program did to the new
    process, what the checks found and how far it got. Not the command, the address or a folder."""
    try:
        # connected-* there are the logs of a ComfyUI the launcher did not start (comfy_console).
        runs = sorted((path for path in folder.iterdir() if path.name[:1].isdigit() and path.is_dir()), key=lambda path: path.name, reverse=True)[:most]
    except OSError:
        return []
    found = []
    for run in runs:
        try:
            noted = json.loads((run / 'launch.json').read_text(encoding='utf-8'))
            wrote = (run / 'comfy.log').stat().st_size if (run / 'comfy.log').is_file() else None
        except (OSError, ValueError):
            continue
        if isinstance(noted, dict):
            found.append(dict({name: noted[name] for name in ('start_note', 'started_again', 'start_checks') if name in noted},
                              started=run.name.split('-')[0], log_bytes=wrote))
    return found


def collect(root, config, run, output, *, complete=False, extra_files=(), notes='', progress=None, generations=None):
    """root None: no installation folder has been chosen. The report then holds only what belongs to the launcher and this
    computer (its logs, the error shown, the graphics and system summary); nothing is read from any installation folder."""
    installed = root is not None
    if installed:
        root, config = resolved(root.expanduser()), io_path(config.expanduser().absolute())
    run = io_path(run) if run is not None else None
    output = io_path(output)
    if run is not None and (not run.is_dir() or is_link(run)):
        raise ValueError('--run must be a real report directory')
    if output.suffix.lower() != '.zip':
        raise ValueError('--out must name a new .zip file')
    # Refuse overwriting evidence before invoking any discovery commands.
    output.parent.mkdir(parents=True, exist_ok=True)
    setup = latest(root, 'setup-runs') if installed else None
    selected = run.resolve() if run else latest(root, 'test-runs') if installed else None
    optimized = latest(root, 'optimization-runs') if installed else None
    redactor = Redactor([(Path.home(), '<HOME>'), *([(plain(root), '<INSTALL>')] if installed else []),
                         *((plain(p), '<' + label.upper() + '>') for label, p in [('setup', setup), ('run', selected), ('optimization', optimized)] if p)])
    names_known = redactor.learn_acceleration(root) if installed else True
    manifest = {'schema_version': 1, 'engine_version': __version__, 'created_epoch': time.time(),
                'files': [], 'omitted': [], 'errors': [], 'payload_bytes': 0,
                'scope': ('Complete eligible local diagnostics. ' if complete else 'Local bounded diagnostics. ') +
                         'No media, tensors, model weights, environment dump or automatic upload. '
                         'Archive entries are relative labels. Absolute paths, prompts and credentials are redacted; review before sharing. ' +
                         ('No eligible report files are truncated; originals are unchanged.' if complete else
                          'Truncated files contain a marker; originals are unchanged.') +
                         ('' if installed else ' No installation folder was chosen: nothing from an installation is included.')}
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        def add(name, raw, truncated=False):
            if not names_known and Path(name).suffix == '.log':
                manifest['omitted'].append({'file': name, 'reason': 'The names of added LoRAs could not be read, so logs are left out'})
                return
            data = redactor.data(raw, Path(name).suffix)
            if (not complete and (len(manifest['files']) >= FILE_COUNT or
                                  manifest['payload_bytes'] + len(data) > TOTAL_LIMIT)):
                manifest['omitted'].append({'file': name, 'reason': 'Diagnostic size/file limit reached'})
                return
            archive.writestr(name, data)
            manifest['files'].append({'file': name, 'bytes': len(data), 'truncated': truncated,
                                      'sha256': hashlib.sha256(data).hexdigest()})
            manifest['payload_bytes'] += len(data)
            if progress is not None:
                progress(len(manifest['files']))

        # Written as given, not rewritten: these are the bytes the person was shown. First, so that a bounded
        # collection never leaves them out.
        if generations is None:
            generations = generations_record(root) if installed else b''
        if generations:
            archive.writestr(GENERATIONS_ENTRY, generations)
            manifest['files'].append({'file': GENERATIONS_ENTRY, 'bytes': len(generations), 'truncated': False,
                                      'sha256': hashlib.sha256(generations).hexdigest()})
            manifest['payload_bytes'] += len(generations)

        def add_path(name, path):
            if Path(path).name.lower() in SENSITIVE_FILES:
                manifest['omitted'].append({'file': name, 'reason': 'Private LAN authentication record'})
                return
            try:
                data, truncated = read_complete(path) if complete else read_bounded(path)
                add(name, data, truncated)
            except (OSError, ValueError) as error:
                manifest['errors'].append({'file': name, 'error': redactor.text(str(error))})

        machine = {}
        # Without an installation folder, nothing below one is read.
        if installed:
            try:
                raw, truncated = read_complete(config) if complete else read_bounded(config)
                if not truncated:
                    machine = json.loads(raw)
                    if not isinstance(machine, dict):
                        machine = {}
                add('installation/machine.json', raw, truncated)
            except (OSError, ValueError) as error:
                manifest['errors'].append({'file': 'machine.json', 'error': redactor.text(str(error))})
                if config.is_file() and not is_link(config):
                    add_path('installation/machine.json', config)
            tuning_state = root / 'tuning/state.json'
            kernels = root / 'kernel-capabilities.json'
            if kernels.is_file():
                add_path('installation/kernel-capabilities.json', kernels)
            prompt_report = root / 'prompt-vlm-report.json'
            if prompt_report.is_file():
                add_path('installation/prompt-vlm-report.json', prompt_report)
            prompt_runs = root / 'prompt-vlm-runs'
            if prompt_runs.is_dir() and not is_link(prompt_runs):
                for path in sorted(prompt_runs.glob('*/prompt-rewrite.json'), key=lambda p: p.stat().st_mtime, reverse=True):
                    if not is_link(path) and not is_link(path.parent):
                        add_path('prompt-vlm/' + path.parent.name + '.json', path)
            if tuning_state.is_file():
                add_path('installation/tuning.json', tuning_state)
            # What the quality levels are made with now, and what is being downloaded for them or was not.
            try:
                from .accel_report import packed
                levels = packed(root)
                if levels:
                    add('installation/acceleration.json', levels)
            except Exception as error:      # noqa: BLE001 - the report goes without it, and says so
                manifest['errors'].append({'file': 'acceleration.json', 'error': type(error).__name__})
            download_ownership = root / '.freevideo/downloaded-models.json'
            if download_ownership.is_file():
                add_path('installation/downloaded-models.json', download_ownership)
            # Where the desktop and Start menu shortcuts point, or why Windows refused them.
            shortcut = root / 'launcher/desktop-shortcut.json'
            if shortcut.is_file() and not is_link(shortcut):
                add_path('installation/desktop-shortcut.json', shortcut)
            shortcut_failure = root / 'launcher/desktop-shortcut-failure.json'
            if shortcut_failure.is_file() and not is_link(shortcut_failure):
                add_path('installation/desktop-shortcut-failure.json', shortcut_failure)
        for label, directory in [('setup', setup), ('run', selected), ('optimization', optimized)]:
            if directory:
                for path in report_files(directory):
                    if not complete and (len(manifest['files']) >= FILE_COUNT or manifest['payload_bytes'] >= TOTAL_LIMIT):
                        manifest['omitted'].append({'file': label + '/*', 'reason': 'Collection limit reached'})
                        break
                    add_path(label + '/' + path.relative_to(directory).as_posix(), path)
        # No CUDA initialization or ready runtime is needed. Failures become evidence.
        try:
            smi = nvidia_smi()
        except RuntimeError:
            smi = 'nvidia-smi'
        git, source = machine.get('git') or 'git', Path(__file__).resolve().parent.parent
        own_folder = network.checkout_environment(source, None)  # this code's own folder, whoever owns it
        commands = [('nvidia-smi', [smi, '-q']),
                    ('git-head', [git, '-C', str(source), 'rev-parse', 'HEAD']),
                    ('git-status', [git, '-C', str(source), 'status', '--porcelain'])]
        pythons = {str(p) for key in ('python', 'comfy_python') if (p := machine.get(key))}
        pythons.update(str(p) for name in ('unified', 'engine', 'encoder')
                       if installed and (p := venv_python(root / 'envs' / name)).is_file())
        code = INSTALLED_ONLY + 'import importlib.metadata as m,json; print(json.dumps({"python":sys.version,"packages":{d.metadata["Name"]:d.version for d in m.distributions()}}))'
        for index, python in enumerate(sorted(pythons)):
            commands.append(('packages-' + str(index), [plain(python), '-B', '-c', code]))
        if installed and (page := venv_python(root / 'envs' / 'page')).is_file():
            # The page service runs in an environment of its own: what is in it, and whether the service loads there. It is the
            # installation's: the packaged launcher that writes this report has no source files beside it.
            served = machine.get('source')
            if not isinstance(served, str) or not io_path(Path(served) / 'freevideo_engine' / 'page_service.py').is_file():
                served = source
            commands += [('page-packages', [plain(page), '-B', '-c', code]),
                         ('page-service', [plain(page), '-B', '-c', PAGE_SERVICE_LOADS, plain(served)])]
        for name, command in commands:
            try:
                result = execution_paths.run(command, capture_output=True, text=True, timeout=15, encoding='utf-8', errors='replace',
                                             **({'env': own_folder} if name.startswith('git-') else {}))
                if name == 'nvidia-smi' and not installed:
                    # machine.json's gpu_uuid hides the graphics card's identifier everywhere in a report; without an
                    # installation, the identifiers nvidia-smi names are hidden the same way, here and in the logs after it.
                    for card in GPU_UUID.findall(result.stdout or ''):
                        redactor.structured({'gpu_uuid': card})
                value = {'returncode': result.returncode,
                         'stdout': result.stdout if complete else log_tail.tail(result.stdout, FILE_LIMIT),
                         'stderr': result.stderr if complete else log_tail.tail(result.stderr, FILE_LIMIT)}
                if result.returncode:
                    manifest['errors'].append({'command': name, 'returncode': result.returncode})
            except (OSError, subprocess.TimeoutExpired) as error:
                value = {'error': str(error)}
                manifest['errors'].append({'command': name, 'error': redactor.text(str(error))})
            add('current/' + name + '.json', json.dumps(value).encode())
        bootstrap = io_path(bootstrap_root(root)) if installed else None
        if installed and not is_link(bootstrap) and (bootstrap / 'bootstrap.log').is_file():
            add_path('bootstrap/bootstrap.log', bootstrap / 'bootstrap.log')
        if windows():
            if installed:
                from .curl_windows import inspect as inspect_curl
                add_path('bootstrap/curl-diagnostic.json', bootstrap / 'curl-diagnostic.json')
                try:
                    curl_state = inspect_curl(dict(os.environ, FREEVIDEO_HOME=plain(root)))
                except (OSError, ValueError, RuntimeError) as error:
                    curl_state = dict(status='CURL_DIAGNOSTIC_FAILED', exception=type(error).__name__)
                add('current/curl.json', json.dumps(curl_state).encode())
            from .desktop_runtime import launcher_root
            gui_runs = io_path(launcher_root()) / 'runs'
            if gui_runs.is_dir() and not is_link(gui_runs):
                recent = sorted((p for p in gui_runs.iterdir() if p.is_dir() and not is_link(p)), key=lambda p: p.name)[-3:]
                for gui_run in recent:
                    for path in report_files(gui_run):
                        add_path('launcher/' + gui_run.name + '/' + path.relative_to(gui_run).as_posix(), path)
            try:
                add('current/windows.json', json.dumps(windows_state(bootstrap)).encode())
            except OSError as error:
                manifest['errors'].append({'command': 'windows-memory', 'error': redactor.text(str(error))})
        else:
            for name, path in [('meminfo.txt', '/proc/meminfo'), ('vmstat.txt', '/proc/vmstat'),
                               ('os-release.txt', '/etc/os-release')]:
                add_path('current/' + name, Path(path).resolve())
        # ComfyUI host setup has its own retained run directory.  It is not
        # part of ``setup-runs`` and used to be omitted entirely, leaving only
        # the generic "all package sources failed" line in a support report.
        # Include the most recent bounded runs on every platform; package
        # manager output is already redacted and capped by ``report_files``.
        host_runs = root / 'launcher' / 'host-runs' if installed else None
        if installed and host_runs.is_dir() and not is_link(host_runs):
            recent = sorted((p for p in host_runs.iterdir() if p.is_dir() and not is_link(p)),
                            key=lambda p: p.name)[-3:]
            for host_run in recent:
                for path in report_files(host_run):
                    add_path('launcher/host-runs/' + host_run.name + '/' +
                             path.relative_to(host_run).as_posix(), path)
        # One line per update source that failed (launcher_update.SOURCE_LOG):
        # the interface only says the download server could not be reached.
        # The name is spelled out so a failed import still yields a report.
        sources_name = 'launcher/update-sources.log'
        try:
            from .desktop_runtime import launcher_root
            from .launcher_update import SOURCE_LOG
            sources_log = io_path(launcher_root()) / 'updates' / SOURCE_LOG
            if sources_log.is_file() and not is_link(sources_log):
                add_path(sources_name, sources_log)
        except (ImportError, OSError, ValueError, RuntimeError) as error:
            manifest['errors'].append({'file': sources_name, 'error': type(error).__name__})
        # How the last openings of the launcher went, one that showed no window included (launcher_opens).
        try:
            from .desktop_runtime import launcher_root
            from .launcher_opens import last
            opened = last(launcher_root())
            if opened:
                add('launcher/opens.json', json.dumps(opened, indent=2).encode('utf-8'))
        except (ImportError, OSError, ValueError, RuntimeError) as error:
            manifest['errors'].append({'file': 'launcher/opens.json', 'error': type(error).__name__})
        # What the browser page found (web/health.js), and the page files of the
        # source ComfyUI served: a missing or changed file explains a page
        # without FreeVideo's styles or workspace.
        # The last PyTorch installs (torch_download.RECEIPT): whether a repair or rebuild downloaded the GPU wheels,
        # from which source and how long that took, or installed them from the local cache.
        for name in ('page-check.json', 'page-checks.jsonl', 'workflow-repairs.jsonl', 'torch-install.json'):
            if installed and (root / 'logs' / name).is_file():
                add_path('logs/' + name, root / 'logs' / name)
        # What replacing the pinned packages of an existing installation said (package_updates.LOG).
        if installed and (root / 'launcher' / 'package-update.log').is_file():
            add_path('launcher/package-update.log', root / 'launcher' / 'package-update.log')
        if installed:
            starts = last_starts(root / 'launcher' / 'comfy-runs')
            if starts:
                add('launcher/starts.json', json.dumps(starts, indent=2).encode('utf-8'))
        # What trying again for the SageAttention that setup left out came to (sage_repair).
        for name in ('launcher/sage-repair.json', 'launcher/sage-repair.log'):
            if installed and (root / name).is_file():
                add_path(name, root / name)
        if installed:
            add('source/web-files.json', json.dumps(web_files(root, machine)).encode())
        add_path('source/dependencies.json', io_path(__file__).with_name('dependencies.json'))
        source = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(io_path(__file__).parent.glob('*.py'))}
        add('source/hashes.json', json.dumps(source).encode())
        # Read structured reports first so their secrets are also redacted
        # when they occur in a launcher's plain-text error or log.
        if notes:
            add('launcher/error.txt', str(notes).encode('utf-8'))
        # These are retained log paths selected by the local launcher, never
        # archive names or directories supplied by a web request.
        for index, path in enumerate(extra_files):
            add_path('launcher/selected-%d.log' % index, Path(path))
        # The installation's disk is the one that matters; the report itself may be packed elsewhere.
        disk = shutil.disk_usage(root if installed and root.is_dir() else output.parent)
        add('current/collector.json', json.dumps({'python': sys.version, 'disk_free_bytes': disk.free,
                                                'selected_run': plain(selected) if selected else None}).encode())
        archive.writestr('manifest.json', json.dumps(manifest, indent=2))
    return manifest


def interactive():
    """Whether a question can be put to someone and answered."""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def _english(text, _, values=None):
    for name, value in (values or {}).items():
        text = text.replace('{%s}' % name, str(value))
    return text


@contextmanager
def _ended_cleanly():
    """A closed terminal or a request to stop leaves through the cleanup instead of ending the process at once."""
    def stop(number, frame):
        raise SystemExit(128 + number)
    previous = {}
    for name in ('SIGHUP', 'SIGTERM'):
        number = getattr(signal, name, None)
        # One that is ignored (nohup) stays ignored.
        if number is not None and signal.getsignal(number) != signal.SIG_IGN:
            try:
                previous[number] = signal.signal(number, stop)
            except ValueError:
                break  # not the main thread
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


def _confirmed_report(args, config, record):
    """Pack to a private temporary file, show what the records hold, and save that file only on a yes.
    None when the answer is anything else; the temporary files are removed either way."""
    from .report_draft import ReportDraft, summary
    if io_path(args.out).exists():
        raise FileExistsError(str(args.out))
    root = args.root.expanduser()
    draft = ReportDraft(root / '.freevideo' / 'diagnostics' if root.is_dir() else None)
    try:
        def pack():
            return collect(args.root, config, args.run, draft.path, complete=args.full, generations=record)
        try:
            result = pack()
        except OSError:
            if not draft.relocate():
                raise
            result = pack()
        copy = draft.folder / 'recent.json'
        copy.write_bytes(record)
        print('Generation records (summary):')
        for block in summary(record.decode('utf-8'), _english):
            print('\n'.join('  ' + line for line in block) + '\n')
        print('Files in the report:')
        for name, size in draft.entries():
            print('  %s (%d bytes)' % (name, size))
        print('\nThe full records can be read at: %s' % copy, flush=True)
        try:
            answer = input('Save report with these records? [y/N] ')
        except (EOFError, KeyboardInterrupt):
            print()
            answer = ''
        if answer.strip().lower() not in ('y', 'yes'):
            return None
        draft.save(args.out)
        return result
    finally:
        draft.discard()


def main(argv=None):
    parser = argparse.ArgumentParser(prog='./freevideo diagnose', description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(os.environ.get('FREEVIDEO_HOME', DEFAULT_ROOT)))
    parser.add_argument('--config', type=Path)
    parser.add_argument('--run', type=Path, help='Test/benchmark/generation report directory; default latest test run')
    parser.add_argument('--out', type=Path, help='New ZIP; default <installation>/.freevideo/diagnostics/')
    parser.add_argument('--full', action='store_true',
                        help='Include every eligible report/log sidecar in full; media, tensors, weights, prompts and credentials remain excluded')
    parser.add_argument('--generations', action='store_true',
                        help='Add a technical record of recent generations; it is shown first and the report is saved only after you confirm')
    args = parser.parse_args(argv)
    if args.out is None:
        args.out = args.root / '.freevideo' / 'diagnostics' / ('freevideo-diagnostics-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '.zip')
    config = args.config or args.root / 'machine.json'
    try:
        # Generation records go in only where they can be shown before the file is saved.
        record = b''
        if args.generations:
            if not interactive():
                print('Generation records left out: there is no terminal to show them and ask before saving.')
            else:
                record = generations_record(resolved(args.root.expanduser()))
                if not record:
                    print('There are no generation records to add.')
        if record:
            with _ended_cleanly():
                result = _confirmed_report(args, config, record)
            if result is None:
                print('Not saved.')
                return 0
        else:
            result = collect(args.root, config, args.run, args.out, complete=args.full, generations=b'')
    except (OSError, ValueError) as error:
        print('Diagnostics could not be written: ' + str(error), file=sys.stderr)
        return 1
    print('Diagnostics: %s\nFiles: %d · payload %.2f MiB · collection errors: %d\nLocal only; review before sharing. Original artifacts retained.' %
          (args.out.resolve(), len(result['files']), result['payload_bytes'] / 2**20, len(result['errors'])))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
