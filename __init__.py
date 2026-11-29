"""Optional ComfyUI custom-node entry point; the engine also runs standalone."""
from .freevideo_engine.system import comfy_node_process
from .freevideo_engine.comfy_logging import configure_managed_logging
from .freevideo_engine.comfy_privacy import configure_managed_privacy

comfy_node_process()  # before anything reads the installation folder
configure_managed_logging()
configure_managed_privacy()

WEB_DIRECTORY = './web'


async def comfy_entrypoint():
    from .freevideo_engine.comfy_environment import control_process
    # The launcher made this the control process; register_pool reads the cards (again if it must) and either starts
    # the multi-GPU queue or turns this back into a single-card process.
    if control_process():
        from server import PromptServer
        from .freevideo_engine import comfy_bridge
        from .freevideo_engine.comfy_pool import register_pool
        await register_pool(PromptServer.instance, root=comfy_bridge.installation_root(),
                            source=comfy_bridge.source_root())
    from .freevideo_engine.comfy_progress import register as progress_routes
    progress_routes()
    try:
        from .freevideo_engine.comfy_chain import register as chain_routes
        chain_routes()
    except Exception as error:
        import logging
        logging.warning('[FreeVideo] Chain routes not registered: %s', error)
    from .freevideo_engine.comfy_upload import register
    register()
    # A work read back as a generate request (read only; the page does not ask for it yet).
    from .freevideo_engine.restore import register as restore_routes
    restore_routes()
    from .freevideo_engine.comfy_setup import register as setup_routes
    setup_routes()
    from .freevideo_engine.prompt_vlm.service import register as prompt_routes
    prompt_routes()
    try:
        from .freevideo_engine.image_gen.service import register as image_routes
        image_routes()
    except Exception as error:
        import logging
        logging.warning('[FreeVideo] Image generation routes not registered: %s', error)
    try:
        from .freevideo_engine.dubbing.service import register as dubbing_routes
        dubbing_routes()
    except Exception as error:
        import logging
        logging.warning('[FreeVideo] Dubbing routes not registered: %s', error)
    try:
        # FreeVideo's opening screen from the page's first frame (no ComfyUI loading screen first).
        from .freevideo_engine.comfy_boot import register as boot_screen
        boot_screen()
    except Exception as error:
        import logging
        logging.warning('[FreeVideo] Opening screen not registered: %s', error)
    try:
        # The page's files once, compressed, then checked again instead of downloaded again on every visit.
        from .freevideo_engine.web_cache import register as page_cache
        page_cache()
    except Exception as error:
        import logging
        logging.warning('[FreeVideo] Page file caching not registered: %s', error)
    from .freevideo_engine.comfy_launcher_api import register as launcher_routes
    launcher_routes()
    from .freevideo_engine.comfy_updates import register as update_routes
    update_routes()
    from .freevideo_engine.reload_keep import register as reload_keep_routes
    reload_keep_routes()
    from .freevideo_engine.user_store import register as user_store_routes
    user_store_routes()
    from .freevideo_engine.comfy_library import register as library_routes
    library_routes()
    from .freevideo_engine.comfy_editor import register as editor_routes
    editor_routes()
    from .freevideo_engine.editor_export import register as editor_export_routes
    editor_export_routes()
    from .freevideo_engine.comfy_capabilities import register as capabilities_routes
    capabilities_routes()
    from .freevideo_engine.comfy_monitor import register as monitor_routes
    monitor_routes()
    from .freevideo_engine.subtitle_ears import register as subtitle_ears_routes
    subtitle_ears_routes()
    from .freevideo_engine.editor_music import register as editor_music_routes
    editor_music_routes()
    from .freevideo_engine.subtitle_files import register as subtitle_file_routes
    subtitle_file_routes()
    from .freevideo_engine.comfy_share import register as share_routes
    share_routes()
    from .freevideo_engine.swap_lora import register as swap_lora_routes
    swap_lora_routes()
    from .freevideo_engine.fast_pack import register as fast_pack_routes
    fast_pack_routes()
    from .freevideo_engine.comfy_metadata import register as workflow_backfill
    workflow_backfill()
    try:
        from .freevideo_engine.agent.routes import register as agent_routes
        agent_routes()
    except Exception as error:
        import logging
        logging.warning('[FreeVideo] Agent routes not registered: %s', error)
    from .freevideo_engine.comfy_nodes import FreeVideoExtension, register_prompt_cleanup
    register_prompt_cleanup()
    from .freevideo_engine.comfy_nodes import schedule_startup_prefetch
    schedule_startup_prefetch()
    return FreeVideoExtension()
