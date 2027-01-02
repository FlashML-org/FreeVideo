"""The model that follows a thing clicked in a video (image_gen/segment.point_tracker), for a plugin's node that asks for a place
on it: the same file Redraw area uses, in the same folder. Fetched when a run needs it, so a person who never used Redraw area
clicks a thing in a plugin's edit and it works. The errors are those of a plugin's declared model (plugin_models)."""
import time

from . import paths

GROUP = 'segment'
AGAIN = 1.       # seconds between two looks at whether another download of image models is done


def wanted(ports, values, agent=False):
    """Whether a thing was clicked on a video, or is to be found there by words: a rectangle alone follows nothing."""
    from . import plugin_finds
    from .plugin_edit import painted
    if plugin_finds.ports(dict(inputs=ports), values, agent):
        return True
    chosen = (values.get(port['name']) for port in ports if painted(port))
    return any((shape.get('follow') or shape.get('kind') == 'point') and not shape.get('subtract') for value in chosen if isinstance(value, dict)
               for shape in value.get('shapes') or () if isinstance(shape, dict))


def about():
    """What a run would download (plugin_models.about)."""
    from .image_gen import image_pack
    size = sum(row['bytes'] for row in image_pack.rows(group=GROUP))
    lacking = 0 if image_pack.ready(paths.installed_model_root(), group=GROUP) else size
    return dict(bytes=size, missing_bytes=lacking, at_most=lacking, unreviewed=[], licences=[dict(name='Apache-2.0', restricted=False)])


def ensure(progress, stopped):
    from . import plugin_models as models
    from .image_gen import image_pack
    root, began = paths.installed_model_root(), []

    def check():
        if stopped():
            raise InterruptedError('stopped')

    def said(value):
        if value.get('phase') == 'download':
            now, done = time.monotonic(), value['done']
            began[:] = began or [now, done]
            progress(done, value['total'], (done - began[1]) / (now - began[0]) if now > began[0] else 0)
    while not image_pack.ready(root, group=GROUP):
        try:
            check()
            image_pack.install(root, said, check, engine_root=paths.data_root(), group=GROUP)
            return
        except InterruptedError:
            raise models.Stopped() from None
        except BlockingIOError:      # another download of image models: this one goes after it
            time.sleep(AGAIN)
        except image_pack.PackError as error:
            if error.reason == 'disk_space':
                raise models.NoSpace(error.details['needed_bytes'], error.details['free_bytes']) from error
            raise RuntimeError('the model that follows a thing could not be downloaded') from error
