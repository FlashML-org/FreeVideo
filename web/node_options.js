// Written by tests/test_node_options.py from the node definitions: do not edit.
// The fixed options of FreeVideo's nodes and media rows. They are the program's words, which a failure report keeps
// where they stand in their own field; the same word typed anywhere else is removed like any other.
export const NODE_OPTIONS = {
    "FreeVideoGenerate": {"step_cache": ["none", "easycache-av", "fbcache"], "upscale_factor": ["2", "1.5", "1.2"], "fast_mode": ["none", "fast2"], "upscale_to": ["4k", "fast"]},
    "FreeVideoMedia": {"audio_use": ["reference", "original"]},
    "FreeVideoReference": {"use": ["reference", "original"]},
};
export const MEDIA_ROW_OPTIONS = {"role": ["first", "last", "middle", "reference"], "use": ["reference", "original"], "kind": ["image", "video", "audio"]};
