"""The launcher's window as it is written: Main.qml, with each part that is a file of its own where it stands."""
from pathlib import Path
import re

FOLDER = Path(__file__).resolve().parents[1] / 'freevideo_engine/launcher'
PARTS = ('FailureCard', 'LauncherPage', 'ModelDialog', 'ModelsPane', 'ReportPreview', 'SettingsPage', 'SetupModels', 'UpdateDialog')


def window_text():
    text = (FOLDER / 'Main.qml').read_text(encoding='utf-8')
    for name in PARTS:
        text, times = re.subn(r'\b' + name + r' \{ id: \w+ \}', lambda _: (FOLDER / (name + '.qml')).read_text(encoding='utf-8'), text)
        assert times == 1, name
    return text
