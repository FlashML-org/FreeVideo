"""Copy the bundled FreeVideo skill folder where Agents that support SKILL.md look for it."""
from pathlib import Path
import shutil
import tempfile

SOURCE = Path(__file__).resolve().parent / 'skill' / 'freevideo'
# Codex, Gemini CLI and Cursor read ~/.agents/skills; Claude Code reads ~/.claude/skills.
TARGETS = {'agents': ('.agents', 'skills'), 'claude': ('.claude', 'skills')}


def target_dir(target, home=None):
    return Path(home or Path.home()).joinpath(*TARGETS[target]) / 'freevideo'


def _shown(source):
    """A file of the skill as it is copied, or None: what it says of plugins is left out while they are closed."""
    from ..plugin_routes import enabled
    text = source.read_text(encoding='utf-8')
    if enabled():
        return text
    if source.stem.startswith('plugin-'):
        return None
    kept, inside = [], False
    for line in text.splitlines(keepends=True):
        if line.startswith('## '):
            inside = line.startswith('## Making a plugin')
        if not inside and not line.startswith('- Making or changing a plugin:'):
            kept.append(line)
    return ''.join(kept)


def install(targets=('agents', 'claude'), home=None):
    """Replace the installed copy (only our own freevideo folder) and return the paths written."""
    written = []
    for target in targets:
        destination = target_dir(target, home)
        destination.parent.mkdir(parents=True, exist_ok=True)
        # A fresh folder made exclusively beside the destination: a leftover or a link with a fixed name is never written through.
        staging = Path(tempfile.mkdtemp(prefix='.freevideo-installing-', dir=destination.parent))
        try:
            for source in SOURCE.rglob('*.txt'):
                # Stored as .txt so the update payload only carries file types every launcher accepts; agents read .md.
                text = _shown(source)
                if text is None:
                    continue
                copy = staging / source.relative_to(SOURCE).with_suffix('.md')
                copy.parent.mkdir(parents=True, exist_ok=True)
                copy.write_bytes(text.encode('utf-8'))
            if destination.is_symlink():
                destination.unlink()
            elif destination.exists():
                shutil.rmtree(destination)
            staging.chmod(0o755)  # mkdtemp creates 0700; the installed folder keeps the usual readable mode
            staging.rename(destination)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        written.append(str(destination))
    return written
