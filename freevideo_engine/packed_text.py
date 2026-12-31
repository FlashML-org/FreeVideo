"""Long tables of words kept packed in a .json file: {"zlib": base64 of the text}.

As text they weigh two or three times as much in the source of every update, which may weigh 128 MiB in all; and a launcher
already installed takes no other kind of data file in an update."""
import base64
import json
import zlib


def pack(text):
    return json.dumps({'zlib': base64.b64encode(zlib.compress(text.encode(), 9)).decode()}) + '\n'


def read(path):
    return zlib.decompress(base64.b64decode(json.loads(path.read_text(encoding='utf-8'))['zlib'])).decode()
