"""Where the text encoder's checkpoint may live: the folders FreeVideo's path file names, with no ComfyUI import.

The path file (``encoder-paths.yaml``, JSON text in practice) is ``{section: {base_path, text_encoders: 'a/\\nb/'}}``;
each folder is taken relative to its ``base_path``. ``resolve_encoder`` needs only the three members below.
"""
import json
import os
from pathlib import Path


class EncoderFolders:
    def __init__(self, models_dir=None):
        self.models_dir = str(models_dir) if models_dir else None
        self._folders = {}
        if self.models_dir:
            self._folders['text_encoders'] = [os.path.join(self.models_dir, 'text_encoders')]

    def add_file(self, path):
        text = Path(path).read_text(encoding='utf-8')
        try:
            sections = json.loads(text)
        except ValueError:
            import yaml
            sections = yaml.safe_load(text)
        for section in (sections or {}).values():
            if not isinstance(section, dict):
                continue
            base = section.get('base_path', '')
            for kind, lines in section.items():
                if kind == 'base_path' or not isinstance(lines, str):
                    continue
                for line in lines.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    folder = os.path.normpath(os.path.join(base, line))
                    folders = self._folders.setdefault(kind, [])
                    # Later files are preferred, as the path loader of the old runtime did.
                    if folder not in folders:
                        folders.insert(0, folder)

    def get_folder_paths(self, kind):
        return list(self._folders.get(kind, []))

    def get_full_path_or_raise(self, kind, name):
        for folder in self.get_folder_paths(kind):
            candidate = os.path.join(folder, name)
            if os.path.isfile(candidate):
                return candidate
        raise FileNotFoundError("Model in folder '%s' with filename '%s' not found." % (kind, name))


def folders_for(root=None, model_paths=None):
    folders = EncoderFolders(Path(root) / 'models' if root else None)
    if model_paths:
        folders.add_file(model_paths)
    return folders
