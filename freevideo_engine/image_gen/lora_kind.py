"""Which picture model a LoRA file was made for, told from its header alone: the names and sizes of the layers it changes."""


def inspect_file(path):
    """``dict(ok, reason, model)``: ``model`` is an id of ``image_model.MODELS`` when the file can be used. The reason of a
    refusal is 'other-model', 'shape' (a picture model's layers at other sizes), 'empty' or 'unreadable'."""
    from . import image_model, moss_lora, qwen_lora
    refused = None
    for model, kind in ((image_model.QWEN, qwen_lora), (image_model.MOSS, moss_lora)):
        found = kind.inspect_file(path)
        if found['ok']:
            return dict(ok=True, reason=None, model=model)
        if refused is None or found['reason'] == 'shape':
            refused = found['reason']
    return dict(ok=False, reason=refused, model=None)
