"""Card memory calls the engine still makes outside the encoder's own placement (text_encoder.Encoder.place / trim).

The encoder's limit is no longer a global here: whoever runs an encode passes ``room_cap_bytes`` to
``encoder_session.encode_with_recovery`` (what the resident models leave), and the retry's extra room is
``reserve_bytes``. What remains is the cache release.
"""
import sys


def empty_cache():
    if 'torch' in sys.modules and sys.modules['torch'].cuda.is_available():
        sys.modules['torch'].cuda.empty_cache()

