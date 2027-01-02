"""FreeVideo's HTTP route groups, registered on the page service's host (see host.py)."""
import importlib
import logging

from . import start_steps

# (module, required). Each module's register(). A required group that fails stops startup; the others log under their
# name in OPTIONAL and go on.
GROUPS = (
    ('comfy_progress', True),
    ('comfy_chain', False),
    ('comfy_upload', True),
    ('restore', True),  # a work or an upload read back as a generate request (read only), after the uploads
    ('video_concat', False),  # videos joined into one new creation (after the uploads it can take clips from)
    ('comfy_setup', True),
    ('prompt_vlm.service', True),
    ('image_gen.service', False),
    ('dubbing.service', False),
    ('comfy_launcher_api', True),
    ('comfy_updates', True),
    ('reload_keep', True),
    ('user_store', True),
    ('skill_store', False),  # the writing styles the prompt enhancement can be given
    ('comfy_library', True),
    ('comfy_editor', True),
    ('editor_export', True),
    ('comfy_capabilities', True),
    ('comfy_monitor', True),
    ('subtitle_ears', True),
    ('editor_music', True),
    ('subtitle_files', True),
    ('comfy_share', True),
    ('swap_lora', True),
    ('fast_pack', True),
    ('model_routes', False),  # one table, one queue and one set of actions for every model
    ('env_clean', False),  # the health check: what on this computer slows generation now
    ('speed_routes', False),  # the Generation speed page: a run against the earlier ones of its kind
    ('private_routes', False),  # the private folder
    ('keep_awake', False),  # the computer does not sleep by itself while there is work
    ('idle_release', False),  # loaded models go after the idle time the person chose; asks keep_awake what is work
    ('comfy_metadata', True),  # earlier videos given their workflow (the Studio's offer)
    ('agent.routes', False),
    ('program_routes', False),  # programs on other computers, through the sign-in proxy only (after agent.routes)
    ('recipe_routes', False),
    ('plugin_routes', False),  # answers only while plugins are open (plugin_routes.enabled)
    # /prompt, /queue, /history and /interrupt, under the names ComfyUI gave them.
    ('engine_prompt', False),
    ('later', False),  # videos asked for while the model is still coming (after comfy_setup, comfy_chain and engine_prompt)
    # The canvas and what builds on it, in this order: each later group adds to the canvas routes and does nothing
    # without them.
    ('canvas_routes', False),
    ('canvas_proposals_routes', False),
    ('canvas_objects', False),  # object views, plan, run and cancel on the canvas routes
    # A creation found on the canvases, a sequence opened in Edit, the rail's shelves, a production as a canvas.
    ('canvas_bridge', False),
    ('canvas_script_routes', False),  # script cards: breakdown into shots, episodes
    ('speech_queue', False),  # a sound card's text read aloud, waiting its turn
    # After the canvas groups (it does nothing without them; keep it below canvas_routes, canvas_objects and
    # canvas_script_routes when they join this list): old videos dropped on the canvas.
    ('canvas_legacy', False),
    # The page at /app/ (app/API.md).
    ('app_serve', False),
)
OPTIONAL = {'comfy_chain': 'Chain routes', 'image_gen.service': 'Image generation routes', 'dubbing.service': 'Dubbing routes',
            'agent.routes': 'Agent routes',
            'program_routes': 'Routes for programs on other computers', 'recipe_routes': 'Recipe routes', 'plugin_routes': 'Plugin routes', 'engine_prompt': 'Prompt routes', 'later': 'Routes for videos that wait for the model',
            'canvas_routes': 'Canvas routes', 'canvas_proposals_routes': 'Canvas assistant routes', 'canvas_objects': 'Canvas runs',
            'canvas_bridge': 'Canvas bridge routes', 'canvas_script_routes': 'Script routes', 'speech_queue': 'Canvas speech routes', 'canvas_legacy': 'Old-user canvas routes', 'app_serve': 'App page routes', 'model_routes': 'Model table routes',
            'env_clean': 'Health check routes', 'keep_awake': 'Keeping the computer awake', 'idle_release': 'Letting idle models go',
            'speed_routes': 'Generation speed routes', 'skill_store': 'Writing style routes',
            'private_routes': 'Private folder routes'}


def register(package):
    """Register every group on the current host; returns the optional groups that failed."""
    failed = []
    for name, required in GROUPS:
        start_steps.step(start_steps.GROUP + name.replace('.', '_'))     # a start that stands still tells in which
        try:
            importlib.import_module(f'{package}.{name}').register()
        except Exception as error:
            if required:
                raise
            logging.warning('[FreeVideo] ' + OPTIONAL[name] + ' not registered: %s', error)
            failed.append(name)
    return failed
