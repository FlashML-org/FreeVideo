"""Qt Quick entry point. Importing this module does not import Qt or Torch."""
import json
import os
from pathlib import Path
import sys
import threading
import time
import traceback

from .long_paths import io_path, plain


# Font order by interface language: Latin first, then the system's Chinese, Japanese and Korean fonts. Traditional Chinese takes
# its own fonts (Traditional glyph forms), the same order as the web page; every other language keeps the Simplified ones.
FONT_FAMILIES = {
    '': ('FreeVideo UI', ('Segoe UI', 'Microsoft YaHei UI', 'Noto Sans', 'Noto Sans CJK SC')),
    'zh-Hant': ('FreeVideo UI Hant', ('Segoe UI', 'PingFang TC', 'Microsoft JhengHei UI', 'Noto Sans', 'Noto Sans CJK TC')),
}


def ask_older_version(old, new):
    """What to do when an older version is opened while a newer one is ready: (answer, remember), where the answer is 'new',
    'old' (go back to it), 'cancel' (open nothing) or None: the window could not be shown."""
    models, short = _models_there(old)
    return _ask_version(old, new, lambda say: dict(
        title=say('FreeVideo has been updated to {new}', 'FreeVideo 已更新到 {new}'),
        text='\n'.join(filter(None, (
            say('You opened the older version {old}.\nGoing back keeps creations, models and settings.',
                '当前打开的是旧版本 {old}。\n退回后，作品、模型和设置都会保留。'),
            models and say('To make videos, this version needs another download of about {size}.',
                           '这个版本要另外下载约 {size}，才能生成视频。', size=models),
            short and say('{short} more disk space is needed.', '磁盘还差 {short}。', short=short)))),
        check=say("Don't ask again", '不再提示'),
        accept=say('Continue with {new}', '继续使用 {new}'),
        reject=say('Go back to {old}', '退回到 {old}')))


def _models_there(version):
    """(size, what the disk lacks for it), in words or '', of the video model that this older version downloads before it can make
    videos here. This program may be that older version: which models there are is read from the code the installation uses."""
    try:
        from . import installed_files, prepared_model
        from .desktop_runtime import launcher_root
        from .disk_space import size_text
        from .launcher_settings import Store
        chosen = Store(launcher_root()).read()['installation']
        source = (installed_files.recorded(chosen['engine'], chosen['root']) or chosen)['source']
        spec = json.loads(io_path(Path(source) / 'freevideo_engine/beside_models.json').read_text(encoding='utf-8'))
        models = prepared_model.fetched_by(chosen['engine'], version, spec=spec)
        short = prepared_model.short_of(chosen['engine'], models) if models else 0
        return tuple(size_text(size).replace(' ', '\u00a0') if size else '' for size in (models, short))     # a number and its unit on one line
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return '', ''       # not known: asked as ever


def ask_newer_version(old, new):
    """After going back to `old` the newer version's own file was opened by hand: 'new' switches to it, 'old' keeps the one
    in use. Not asked while a launcher is open (None): that window comes to the front, as for any other start."""
    if launcher_open(instance_name()):
        return None, False
    return _ask_version(old, new, lambda say: dict(
        title=say('Switch to FreeVideo {new}?', '切换到 FreeVideo {new}？'),
        text=say('FreeVideo {old} is in use. The package you opened is {new}.', '当前使用的是 {old}，打开的安装包是 {new}。'),
        check=say("Don't ask again", '不再提示'),
        accept=say('Switch to {new}', '切换到 {new}'),
        reject=say('Keep using {old}', '继续使用 {old}')))


def launcher_open(name):
    try:
        from PySide6.QtNetwork import QLocalSocket
    except ImportError:
        return False
    socket = QLocalSocket()
    socket.connectToServer(name)
    found = socket.waitForConnected(500)
    socket.abort()
    return found


def _take_down(*things):
    """Each of them is gone on return, in this order. After exec() has ended, processEvents() leaves what deleteLater()
    marked: it would stay until Python ends, which takes things down in no order of ours."""
    from PySide6.QtCore import QCoreApplication, QEvent
    for thing in things:
        thing.deleteLater()
        QCoreApplication.sendPostedEvents(thing, QEvent.Type.DeferredDelete.value)


def _ask_version(old, new, write):
    try:
        from PySide6.QtCore import QObject, Slot
        from PySide6.QtGui import QFont
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtWidgets import QApplication
        from .desktop_runtime import launcher_root
        from .i18n import interface_language, tr
        from .launcher_settings import Store, default_language
        language = interface_language(Store(launcher_root()).read().get('language'), default_language)
        words = write(lambda en, cn, **sizes: tr(en, cn, language, dict(sizes, old=old, new=new)))

        from . import start_window
        start_window.opened()       # the question comes instead of the small window of this start

        class Older(QObject):
            result = None

            @Slot(str, bool)
            def answer(self, choice, remember):
                # The first answer counts: the dialog and the window say "cancel" as they close after a key was pressed.
                Older.result = Older.result or (choice, bool(remember))
                QApplication.instance().quit()
        app = QApplication.instance() or QApplication([sys.argv[0]])
        older = Older()
        engine = QQmlApplicationEngine()
        context = engine.rootContext()
        context.setContextProperty('theme', theme())
        context.setContextProperty('older', older)
        context.setContextProperty('olderWords', words)
        context.setContextProperty('backend', dict(fontFamily=QFont().family()))      # FText reads the font from it
        engine.load(file_url(Path(__file__).parent / 'launcher/OlderVersion.qml'))
        if not engine.rootObjects():
            return None, False
        app.exec()
        _take_down(engine)
        return Older.result or ('cancel', False)
    except Exception:  # noqa: BLE001 - the question never keeps the app from starting
        return None, False


# The launcher's colours on a light system (r13 B light), every page's.
LITE_LOOK = dict(
    lite=True, bg='#ffffff', canvas='#f2f2f1', side='#fbfbfa', surface='#fdfdfc', raised='#ecebe8', hover='#e6e5e1',
    border='#dddcd7', sheen='#cfcec8', text='#1d1d1f', muted='#6e6e73', disabled='#a3a3a8',
    accent='#1767dc', accentHover='#2a78ea', accentDim='#8fb3ec', accentSubtle='#e7effb',
    glass='#fdfdfc', glassEdge='#dddcd7', accentGlass='#e3edfa', shadow='#ff2a3550', scrim='#ccffffff',
    success='#1f8a64', successSubtle='#1a1f8a64', warning='#a86d12',
    danger='#c43a4a', dangerSubtle='#12c43a4a', dangerLine='#59c43a4a')


def theme(lite=False):
    """branding.py's palette for QML, so the launcher and ComfyUI views match.

    QML reads '#AARRGGBB'; translucent values are derived from the table
    rather than added as new shades. Pixel sizes are Qt Quick's own scale.
    """
    from . import branding as b
    return dict(
        bg=b.BACKGROUND, canvas=b.CANVAS, surface=b.SURFACE, raised=b.RAISED, hover=b.HOVER,
        border=b.BORDER, sheen=b.SHEEN, text=b.TEXT, muted=b.MUTED, disabled=b.DISABLED,
        accent=b.ACCENT, accentHover=b.ACCENT_HOVER, accentRamp=b.ACCENT_RAMP,
        accentDim=b.ACCENT_DIM, accentSubtle=b.ACCENT_SUBTLE,
        success=b.SUCCESS, successSubtle=b.SUCCESS_SUBTLE, warning=b.WARNING,
        danger=b.DANGER, dangerSubtle=b.DANGER_SUBTLE, dangerLine='#66' + b.DANGER[1:],
        scrim='#cc' + b.BACKGROUND[1:], shadow='#66000000',
        # The first-install window's 0.7 look: sidebar tone, card fills, glass edge.
        side=b.BACKGROUND, glass=b.SURFACE, glassEdge='#1fffffff', accentGlass='#192738',
        micro=12, body=14, strong=16, section=20, hero=30,
        # Radius grows with the object: glyph, control, card, sheet; heights
        # are compact, standard and the one main action, as in theme.css.
        radiusXs=3, radiusSm=b.RADIUS_SM, radiusMd=b.RADIUS_MD, radiusLg=b.RADIUS_LG,
        heightSm=32, height=36, heightLg=44, mono=b.MONO, lite=False) | (LITE_LOOK if lite else {})


def multimedia_available():
    """Whether a release video can play in the notes; otherwise they show its cover (a GIF or WebP still moves).

    Qt Multimedia must be present, and the window drawn by a graphics API: VideoOutput draws nothing in the
    software renderer, which the launcher uses to keep the GPU free, so there the cover is shown instead of a
    still picture with a speaker."""
    try:
        from PySide6.QtQuick import QQuickWindow
        if QQuickWindow.sceneGraphBackend() == 'software':
            return False
        import PySide6.QtMultimedia  # noqa: F401  (also loads its system libraries)
        from PySide6.QtCore import QLibraryInfo
        return (Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.QmlImportsPath)) / 'QtMultimedia').is_dir()
    except Exception:  # Missing module or library: the cover stays.
        return False


def file_url(path):
    """A file or folder of this computer as an address for Qt.

    After a small update the launcher's code is read from a folder spelled with Windows' \\\\?\\ in front. A page opened
    by such an address opens, but what it names relative to itself (another page, a picture) is then looked for in a place
    that does not exist. Qt finds a long path by its ordinary name too."""
    from PySide6.QtCore import QUrl
    return QUrl.fromLocalFile(plain(path))


def launcher_icon():
    from PySide6.QtGui import QIcon
    if sys.platform == 'darwin' and getattr(sys, 'frozen', False):
        # Keep the padded native icon after Qt takes ownership of the Dock icon.
        icon = QIcon(str(Path(sys.executable).parent.parent / 'Resources/FreeVideo.icns'))
        if not icon.isNull():
            return icon
    icon = QIcon(plain(Path(__file__).parent / 'assets/icon.ico'))
    if icon.isNull():
        icon = QIcon(plain(Path(__file__).parent / 'assets/icon.png'))
    return icon


def tray_available():
    from PySide6.QtWidgets import QSystemTrayIcon
    return QSystemTrayIcon.isSystemTrayAvailable()


def instance_name():
    import hashlib
    from .desktop_runtime import launcher_root
    return 'FreeVideo-launcher-' + hashlib.sha1(plain(launcher_root()).encode('utf-8')).hexdigest()[:16]


WAIT_FOR_REPLACED_LAUNCHER = 90


def wait_until_gone(name, seconds=WAIT_FOR_REPLACED_LAUNCHER):
    """Wait for the launcher answering on this name to end; False once nothing accepts a connection any more."""
    try:
        from PySide6.QtNetwork import QLocalSocket
    except ImportError:
        return False
    deadline = time.monotonic() + seconds
    while True:
        socket = QLocalSocket()
        socket.connectToServer(name)
        if not socket.waitForConnected(500):
            return False
        socket.abort()
        if time.monotonic() >= deadline:
            return True
        time.sleep(0.5)


SILENT_LAUNCHER = 15
BUSY = 'busy'           # truthy, as a window that is there
BESIDE = '-beside'      # what a launcher adds to its name when the one that has the name never answers
BESIDE_OPENS = 60       # seconds the launcher that opens beside it may take to its window, before another start goes ahead
_beside_place = []      # the lock of the launcher that opened beside, held as long as it runs
_opening_place = []     # the lock of the start that opens, from finding no launcher until it answers later starts


def _give_foreground():
    """This start holds the foreground right from the click; hand it over, so the window shown comes to the front instead of
    only flashing on the taskbar."""
    if sys.platform == 'win32':
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
        except (AttributeError, OSError):
            pass


def _message(link=None):
    return b'open ' + link.encode('ascii', 'replace') + b'\n' if link else b'show'


def _ask_to_show(name, link=None):
    """What the launcher on this name says to being asked to show its window (and to open the link this start was given): b'busy'
    for no answer, None when none is there."""
    try:
        from PySide6.QtNetwork import QLocalSocket
    except ImportError:
        return None
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(500):
        # Windows keeps a few connections ready; those a stuck launcher never takes back run out, and it is still there.
        # Elsewhere a refusal is the file of one that was killed: nobody listens on it any more, and this start replaces it.
        kinds = QLocalSocket.LocalSocketError
        gone = (kinds.ServerNotFoundError,) if sys.platform == 'win32' else (kinds.ServerNotFoundError, kinds.ConnectionRefusedError)
        return None if socket.error() in gone else b'busy'
    _give_foreground()
    socket.write(_message(link))
    socket.waitForBytesWritten(500)
    reply = bytes(socket.readAll()) if socket.waitForReadyRead(2000) else b'busy'
    socket.abort()
    return _ask_to_show(name) if link and reply == b'no' else reply  # one from before links were known


def _take_beside(keep):
    """Whether no other start has the place beside the stuck launcher; with `keep` it is this one's from now on. It is taken
    before the window is made, which takes seconds, so of two starts that waited only one opens."""
    return _take_place('beside.lock', _beside_place, keep)


def _take_place(file, held, keep=True):
    """The system gives the place back when the program that has it ends, however it ends."""
    from .desktop_runtime import launcher_root
    from .locking import runtime_lock
    path = io_path(launcher_root()) / file
    if not keep and not path.is_file():
        return True
    lock = runtime_lock(path, inherit=False)
    try:
        lock.__enter__()
    except BlockingIOError:
        return False
    except OSError as error:
        from .launcher_session import log_error
        log_error('The launcher folder takes no lock (%s); opening without one.' % error)
        return True
    if keep:
        held.append(lock)
    else:
        lock.__exit__(None, None, None)
    return True


def _opened():
    """Later starts find this launcher by its name from now on, or another one has the window: the next may open again."""
    while _opening_place:
        _opening_place.pop().__exit__(None, None, None)


def own_name(name, replacing=False, link=None):
    """The name this start answers later ones on, or None when a window that is already open was shown instead.

    One that is only busy answers within moments. One whose window is stuck never does, and would keep every other start
    from opening, that of the version which repairs it included: this start opens beside it, under a name of its own that
    later starts ask as well. No program is ended, a video may be made in it; what both could write has a lock.

    link: a freevideo:// link this start was given; the window shown opens it."""
    # The launcher an update replaces may be the one beside; then the stuck one is not waited for (it does not end).
    shown = hand_to_running_instance(name, replacing=replacing and _take_beside(keep=False), **(dict(link=link) if link else {}))
    given = (link,) if link else ()
    if shown is True:
        return None
    stuck, started = bool(shown), time.monotonic()
    if not stuck:       # none is there, or a stuck one on Windows that takes no further connection: only this tells them apart
        reply = _ask_to_show(name, *given)
        if reply == b'ok':
            return None
        stuck = reply == b'busy'
    while True:
        waited = time.monotonic() - started
        late = waited >= SILENT_LAUNCHER + BESIDE_OPENS
        # The place first, then the question: one that had it and answers has its window; one that has it and does not
        # answer yet is making it.
        free = (not stuck or waited >= SILENT_LAUNCHER) and (_take_beside(keep=stuck) or late)
        if _ask_to_show(name + BESIDE, *given) == b'ok':
            return None
        if free and not stuck:
            # Two quick clicks both find no launcher, and it takes seconds until one answers. The place first here too, then
            # the question: one that had it has its window by now, or is gone; the start that has it is alone with the name.
            free = _take_place('opening.lock', _opening_place) or late
            reply = _ask_to_show(name)
            if reply in (b'ok', b'busy'):
                _opened()
                if reply == b'ok':
                    return None
                stuck, started, free = True, time.monotonic(), False    # it has only just opened and answers in a moment
        if free:
            break
        time.sleep(.5)
        if stuck:
            reply = _ask_to_show(name, *given)
            if reply == b'ok':
                return None
            stuck = reply == b'busy'
    if not stuck:
        return name
    from . import engine_binding
    from .launcher_session import log_error
    engine_binding.beside_another = True
    log_error('The launcher that is open did not answer for %d seconds; starting beside it.' % waited)
    return name + BESIDE


def hand_to_running_instance(name, replacing=False, link=None):
    """Ask a launcher already running for this installation to show its window; True once it is there, BUSY when one is
    there and does not answer.

    A launcher that is closing says so, so a start during an update hand-over still opens its window.
    One that accepts the connection but is too busy to answer is still running (own_name asks it again for a while).
    The exception is the start an update hands over to (replacing): the launcher it replaces stops its engine
    while it closes, which can take longer than the answer is waited for, so this start waits for it to end, and
    goes ahead when it has not ended after a minute and a half.
    link: a freevideo:// link this start was given; the running launcher opens it. One from before links were known
    answers b'no' to it, so this start then only asks it to show its window, as before."""
    try:
        from PySide6.QtNetwork import QLocalSocket
    except ImportError:
        return False
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(500):
        return False
    _give_foreground()
    socket.write(_message(link))
    socket.waitForBytesWritten(500)
    reply = bytes(socket.readAll()) if socket.waitForReadyRead(5000) else b'busy'
    socket.disconnectFromServer()
    if link and reply == b'no':
        return hand_to_running_instance(name, replacing=replacing)
    if replacing and reply == b'busy':
        if wait_until_gone(name):
            # Still answering the connection after the wait: the launcher it replaces is stuck. This start goes ahead
            # rather than leave the person with no window, and says why.
            from .launcher_session import log_error
            log_error('The launcher this update replaces still accepted connections after %d seconds without answering; '
                      'starting anyway.' % WAIT_FOR_REPLACED_LAUNCHER)
        return False
    return BUSY if reply == b'busy' else reply == b'ok'


def _opened_link(message):
    """The link of an b'open <link>\\n' message, when it is a FreeVideo link; else None."""
    from .link_scheme import parse
    if not (message.startswith(b'open ') and message.endswith(b'\n')):
        return None
    try:
        link = message[5:-1].decode('ascii')
    except UnicodeDecodeError:
        return None
    return link if parse(link) else None


def watch_opened_links(app, session):
    """macOS sends a clicked freevideo:// link to the app as an open-URL event (Qt: QFileOpenEvent), whether it was
    running or is started for it. Kept on app, so it lives as long as the application."""
    try:
        from PySide6.QtCore import QEvent, QObject
    except ImportError:
        return None
    from .link_scheme import parse

    class Opened(QObject):
        def eventFilter(self, watched, event):
            if event.type() == QEvent.Type.FileOpen:
                link = event.url().toString() if event.url().isValid() else ''
                if parse(link):
                    session.open_link(link)
                    return True
            return False
    app._freevideo_links = Opened(app)
    app.installEventFilter(app._freevideo_links)
    return app._freevideo_links


def after_first_picture(window, do):
    """Once, as soon as the window has been drawn; after three seconds at the latest (one that is not in sight is never drawn)."""
    from PySide6.QtCore import QObject, QTimer, Qt
    left = [do]

    def now():
        if left:
            QObject.disconnect(drawn)
            left.pop()()
    drawn = window.frameSwapped.connect(now, Qt.ConnectionType.QueuedConnection)
    QTimer.singleShot(3000, window, now)


LOOK_AGAIN_SECONDS = 20        # after the first picture: FreeVideo may be starting then, and reads from the same disk


def look_at_source(app, session):
    """The source whose looks were enough for the window is read byte by byte beside it (desktop_runtime.look_again)."""
    from PySide6.QtCore import QTimer
    from .desktop_runtime import look_again
    QTimer.singleShot(LOOK_AGAIN_SECONDS * 1000, app, lambda: threading.Thread(
        target=look_again, args=(session.source,), name='freevideo-source', daemon=True).start())


def beside(app, ask, then):
    """Runs `ask` on a thread of its own and, when it says so, `then` on the window's: what loads a dozen modules or reads files the first
    time would hold the window that has just come up."""
    from PySide6.QtCore import QObject, Qt, Signal

    class Said(QObject):
        yes = Signal()
    said = Said(app)
    said.yes.connect(then, Qt.ConnectionType.QueuedConnection)

    def run():
        try:
            if ask():
                said.yes.emit()
        except Exception:       # noqa: BLE001 - nothing to open then; the window goes on
            from .launcher_session import log_error
            log_error(traceback.format_exc())
    threading.Thread(target=run, name='freevideo-beside', daemon=True).start()


def brings_plugin(session):
    from . import link_scheme
    return link_scheme.enabled() and session.first_start()


def open_brought_plugin(app, session):
    """A new installation's first start opens the plugin the person downloaded FreeVideo for (link_scheme)."""
    from . import link_scheme
    if not link_scheme.enabled():
        return None
    try:
        if not session.first_start():
            return None
    except Exception:
        return None
    import platform
    from .desktop_runtime import launcher_root

    def clipboard():
        return app.clipboard().text()
    code = link_scheme.first_start_code(launcher_root(), platform=sys.platform, executable=sys.executable,
                                        read_clipboard=clipboard, mac_version=platform.mac_ver()[0])
    if code:
        session.open_link(link_scheme.link('code', code))
    return code


def serve_instance(app, session, bridge, name):
    """Answer later starts of the launcher by showing this window instead of starting a second one."""
    try:
        from PySide6.QtNetwork import QLocalServer
    except ImportError:
        return None
    server = QLocalServer(app)
    if not server.listen(name):
        # A leftover socket file from a launcher that died is stale; one that still accepts connections is not.
        if hand_to_running_instance(name):
            return None
        QLocalServer.removeServer(name)
        if not server.listen(name):
            return None
    def accept():
        while server.hasPendingConnections():
            socket = server.nextPendingConnection()
            pending = bytearray()
            def ready(socket=socket, pending=pending):
                pending.extend(bytes(socket.readAll()))
                if len(pending) < 4:
                    return
                answer(socket, pending)
            def answer(socket, pending):
                if not pending:
                    return          # answered, or it did not wait
                if getattr(session, 'update_launch', None):
                    # A newer version is being started: whether this window closes for it is known in a moment. "ok" now would leave no window at all.
                    from PySide6.QtCore import QTimer
                    QTimer.singleShot(100, lambda: answer(socket, pending))
                    return
                if pending.startswith(b'open') and not pending.endswith(b'\n') and len(pending) <= 300:
                    return  # the rest of the link is on its way
                link = _opened_link(bytes(pending))
                if (bytes(pending) == b'show' or link) and not session.closing:
                    bridge.show_window()
                    if link:
                        session.open_link(link)
                    socket.write(b'ok')
                else:
                    socket.write(b'closing' if session.closing else b'no')
                pending.clear()
                socket.flush()
                socket.disconnectFromServer()
            socket.readyRead.connect(ready)
            socket.disconnected.connect(pending.clear)
            socket.disconnected.connect(socket.deleteLater)
    server.newConnection.connect(accept)
    return server


def window_ahead():
    """Have Qt compile the window's files from now on, on a thread of its own, while Python still loads what the window shows.
    Windows keeps nothing of it from one start to the next. Returns what create_ui goes on with."""
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
    from PySide6.QtWidgets import QApplication
    from .windows_ux import taskbar_identity
    taskbar_identity()
    _named(QApplication.instance() or QApplication([sys.argv[0]]))
    _window_style()
    engine = QQmlApplicationEngine()
    # The modules themselves are loaded on this thread, and Qt's own would wait for it at each of them.
    modules = QQmlComponent(engine)
    modules.setData(MODULES, QUrl())
    return [engine, modules, QQmlComponent(engine, file_url(Path(__file__).parent / 'launcher/Main.qml'), QQmlComponent.CompilationMode.Asynchronous)]


MODULES = b'import QtQuick\nimport QtQuick.Controls\nimport QtQuick.Controls.Basic\nimport QtQuick.Layouts\nimport QtQuick.Shapes\nItem {}'


def _named(app):
    """Before the first file of the window is loaded: Qt keeps what it compiled in a folder of this name, and looks for it there."""
    app.setApplicationName('FreeVideo')
    app.setOrganizationName('FreeVideo')


def _window_style():
    """What has to be settled before the first of Qt's own controls is loaded."""
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
    from PySide6.QtQuickControls2 import QQuickStyle
    # The launcher must not consume the GPU used for video generation.
    if QQuickWindow.sceneGraphBackend() != 'software':
        QQuickWindow.setGraphicsApi(QSGRendererInterface.Software)
    if QQuickStyle.name() != 'Basic':
        QQuickStyle.setStyle('Basic')


def create_ui(session, *, show=True, instance=None, forward=True, ahead=None):
    from .launcher_session import log_error
    from .windows_ux import taskbar_identity
    taskbar_identity()
    from PySide6.QtCore import QEvent, QObject, Property, QTimer, QUrl, Signal, Slot, Qt
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication, QFileDialog
    from PySide6.QtQml import QQmlApplicationEngine
    if ahead is None:
        _window_style()
    app = QApplication.instance() or QApplication([sys.argv[0]])
    _named(app)
    system_light = app.styleHints().colorScheme() == Qt.ColorScheme.Light
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    font = QFont()
    # The Linux AppImage carries the launcher's Chinese characters for desktops
    # without a Chinese font; a complete system font still comes first.
    from PySide6.QtGui import QFontDatabase
    carried = []
    for path in sorted((io_path(Path(__file__).parent) / 'assets/fonts').glob('*.otf')):
        carried += QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(plain(path)))

    # QML text takes one family name, so each font order is registered under a name of its own (its substitutes are tried
    # in order, glyph by glyph) and the window and text items bind that name; switching it lays the text out again.
    for language, (name, families) in FONT_FAMILIES.items():
        QFont.removeSubstitutions(name)
        QFont.insertSubstitutions(name, list(families) + [family for family in carried if family not in families] + ['sans-serif'])

    def fonts_for(language):
        return FONT_FAMILIES.get(language, FONT_FAMILIES[''])[0]

    font.setFamily(fonts_for(session.ui_language()))
    font.setPointSize(10)
    app.setFont(font)
    icon = launcher_icon()
    app.setWindowIcon(icon)

    def remember_language():
        from . import start_window
        from .desktop_runtime import launcher_root
        if sys.platform == 'win32' and show:
            start_window.remember(io_path(launcher_root()), session.ui_language())

    class Bridge(QObject):
        changed = Signal()
        downloadsChanged = Signal()
        catalogChanged = Signal()
        fontsChanged = Signal()
        folderRepaired = Signal(str)
        folderFixChanged = Signal()
        placeSaid = Signal(int, 'QVariantMap')
        def __init__(self):
            super().__init__(engine)
            self.folder_fix = ''
            self.folderRepaired.connect(self.repaired)                     # said by a thread: run on the window's own
            self.fix_timer = QTimer(self)
            self.fix_timer.timeout.connect(self.watch_fix)
            self.alerted = None
            self.attended = session.attention
            self.tray = None
            self.menu = None
            self.acceleration = self.shelf = None
            self.value = session.snapshot()
            self.lite = bool(system_light)
            self.download_value = session.downloads_view()
            self.catalog_language, self.catalog_value = None, {}
            self.read_catalog(self.value)
            self.font_value = fonts_for(self.value.get('ui_language'))
            self.timer = QTimer(self)
            self.timer.setInterval(250)
            self.timer.timeout.connect(self.draw)
            self.timer.start()

        @Property('QVariantMap', notify=changed)
        def state(self):
            return self.value

        @Property('QVariantMap', notify=downloadsChanged)
        def downloadList(self):
            return self.download_value

        # The acceleration page. The same switch says whether a set chosen there is followed at all.
        @Property(bool, constant=True)
        def accelShown(self):
            from .accel_use import shown
            return shown()

        @Property(str, notify=fontsChanged)
        def fontFamily(self):
            """The font name for the interface language (its order is in FONT_FAMILIES); the window and text items use it."""
            return self.font_value

        @Property('QVariantMap', notify=catalogChanged)
        def catalog(self):
            """The interface language's file entries ({} for English and Simplified Chinese, whose text is in Main.qml)."""
            return self.catalog_value

        def read_catalog(self, value):
            """Read the language file when the interface language changed; True when it did."""
            from .i18n import catalog, code_language
            language = code_language(value.get('ui_language') or ('zh-Hans' if value.get('zh') else 'en'))
            if language == self.catalog_language:
                return False
            self.catalog_language, self.catalog_value = language, catalog(language)
            return True

        def invoke(self, function, *args, **kwargs):
            session.acted()
            try:
                function(*args, **kwargs)
            except Exception:
                session.error = traceback.format_exc()
                log_error(session.error)
            self.refresh()

        @Slot()
        def refresh(self):
            """After something was done: with what the disk says now. The timer's own turns (draw) show what it said last."""
            session.acted()
            self.draw()

        def draw(self):
            try:
                session.tick()
                value = session.snapshot()
                if self.read_catalog(value):
                    self.catalogChanged.emit()   # before the state: a new language never shows with the old file
                    remember_language()
                fonts = fonts_for(value.get('ui_language'))
                if fonts != self.font_value:
                    self.font_value = fonts
                    self.fontsChanged.emit()
                # Every page follows the system's light or dark look.
                lite = bool(system_light)
                if lite != self.lite:
                    self.lite = lite
                    engine.rootContext().setContextProperty('theme', theme(lite))
                if value != self.value:
                    self.value = value
                    self.changed.emit()
                downloads = session.downloads_view()
                if downloads is not self.download_value:
                    self.download_value = downloads
                    self.downloadsChanged.emit()
                update = value.get('update') or {}
                if update.get('remind') and update.get('key') != self.alerted and engine.rootObjects():
                    # Flash the taskbar button once per new reminder when the
                    # launcher sits behind the browser.
                    self.alerted = update['key']
                    window = engine.rootObjects()[0]
                    if not window.isActive():
                        window.alert(0)
                if session.attention != self.attended and engine.rootObjects():
                    # The app asked for the launcher (adding the video model): bring it in front of the browser.
                    self.attended = session.attention
                    window = engine.rootObjects()[0]
                    window.showNormal(); window.raise_(); window.requestActivate()
                if session.closing:
                    self.timer.stop()
                    app.quit()
            except Exception:
                # A failed status read must remain copyable and not kill the UI.
                session.error = traceback.format_exc()
                log_error(session.error)
                from .offline_errors import alias_failure
                if alias_failure(session.error):
                    # The card says what to do; the details keep the cause.
                    from .failure_details import launcher_failure
                    zh = session.chinese()
                    value = dict(self.value, error=session.error, failure=launcher_failure(session.error, zh=zh))
                else:
                    value = dict(self.value, error=session.error)
                if value != self.value:
                    self.value = value
                    self.changed.emit()

        @Slot(str, 'QVariant')
        def edit(self, key, value):
            def edit_field():
                try:
                    session.edit(key, value)
                except ValueError as exc:
                    if key not in ('token', 'url', 'destination', 'engine', 'proxy_address', 'mirror_address', 'speed_limit', 'connections'):
                        raise
                    session.field_error = dict(key=key, message=str(exc))
            self.invoke(edit_field)

        @Slot()
        def recheckDriver(self):
            # The window came to the front on the old-driver card: the driver may have been installed meanwhile.
            self.invoke(session.recheck_driver)

        @Slot()
        def followSavedLanguage(self):
            # The window came to the front: the language may have been changed on the web page meanwhile.
            self.invoke(session.follow_saved_language)

        @Slot(str, bool)
        def action(self, name, accepted=False):
            failure = self.value.get('failure') or {}
            if name == 'retry' and failure.get('fix'):
                self.fix_folder(failure['path'], accepted)
                return
            self.invoke(session.action, name, accepted)

        @Property(str, notify=folderFixChanged)
        def folderFix(self):
            """'' | 'asking' (Windows waits for the person) | 'restoring'."""
            return self.folder_fix

        def say_fix(self, stage):
            if stage != self.folder_fix:
                self.folder_fix = stage
                self.folderFixChanged.emit()

        def watch_fix(self):
            from . import install_permissions
            if self.folder_fix and install_permissions.progress() == 'resetting':
                self.say_fix('restoring')

        def fix_folder(self, path, accepted):
            """The folder the installer could not move gets the installation's permissions back (Windows asks first), and the
            installation is tried again. One prompt at a time."""
            if self.folder_fix:
                return
            import logging
            import threading
            from shiboken6 import isValid
            self.fix_accepted = accepted
            self.say_fix('asking')
            self.fix_timer.start(200)

            def run():
                from . import install_permissions
                try:
                    outcome = install_permissions.repair(Path(path), session.engine_root())
                except Exception:       # noqa: BLE001 - the retry says what is still wrong
                    logging.getLogger(__name__).warning('The folder could not be repaired', exc_info=True)
                    outcome = 'failed'
                # The window may have been closed while Windows was asking.
                if not session.closing and isValid(self):
                    self.folderRepaired.emit(outcome)
            threading.Thread(target=run, daemon=True).start()

        def repaired(self, outcome):
            self.fix_timer.stop()
            self.say_fix('')
            if outcome != 'declined' and not session.closing:       # "No" in Windows changes nothing and is no error
                self.invoke(session.action, 'retry', self.fix_accepted)

        @Slot(str)
        def useDisk(self, folder):
            self.invoke(session.use_disk, folder)

        @Slot(str)
        def skipModelFolder(self, folder):
            self.invoke(session.skip_model_folder, folder)

        @Slot(str)
        def manageModelFolder(self, folder):
            self.invoke(session.manage_model_folder, folder)

        @Slot(bool)
        def cleanupDownloads(self, remove=False):
            self.invoke(session.cleanup_downloads, remove)

        @Slot(bool)
        def pickOffline(self, picked):
            self.invoke(session.pick_offline, picked)

        @Slot()
        def upgradeModel(self):
            self.invoke(session.upgrade_model)

        @Slot(str)
        def imagePackAction(self, action):
            self.invoke(session.image_pack_action, action)

        @Slot(str, str)
        def modelAction(self, key, action):
            from . import launcher_models
            self.invoke(launcher_models.model_action, session, key, action)

        @Slot(int, str, 'QVariant')
        def askPlace(self, asked, key, path):
            """Answered by placeSaid: a disk that is slow or away never holds up the window."""
            from . import launcher_models

            def look():
                try:
                    said = launcher_models.place(session, key, path)
                except Exception as error:      # noqa: BLE001
                    log_error('The folder of a model was not looked at: %s' % type(error).__name__)
                    said = None
                try:
                    self.placeSaid.emit(asked, said or {})
                except RuntimeError:
                    pass                        # the window was closed meanwhile
            threading.Thread(target=look, name='freevideo-model-place', daemon=True).start()

        @Slot(str, result=str)
        def chooseFolder(self, start):
            return QFileDialog.getExistingDirectory(None, session.t('Choose folder', '选择文件夹'), start, QFileDialog.ShowDirsOnly)

        @Slot(str, str)
        def installModelAt(self, key, path):
            from . import launcher_models
            self.invoke(launcher_models.install_at, session, key, path)

        @Slot(str, result='QVariant')
        def modelRemovePreview(self, key):
            from . import launcher_models
            return launcher_models.remove_preview(session, key)

        @Slot(str, result='QVariant')
        def modelLicences(self, key):
            from . import launcher_models
            return launcher_models.licences(session, key)

        @Slot(str)
        def promptModelAction(self, action):
            self.invoke(session.prompt_model_action, action)

        @Slot()
        def dismissPromptHint(self):
            self.invoke(session.dismiss_prompt_hint)

        @Slot()
        def cancelModelUpgrade(self):
            self.invoke(session.cancel_model_upgrade)

        @Slot()
        def dismissModelUpgrade(self):
            self.invoke(session.dismiss_model_upgrade)

        @Slot(str)
        def browse(self, key):
            if not session.can_manage():
                self.invoke(session.explain_busy)
                return
            path = QFileDialog.getExistingDirectory(None, session.t('Choose folder', '选择文件夹'),
                str(session.form.get(key) or ''), QFileDialog.ShowDirsOnly)
            if path:
                self.invoke(*dict(model_dirs=(session.add_folder, path), disk=(session.use_disk, path)).get(key, (session.edit, key, path)))

        @Slot(str)
        def setDownloadScope(self, scope):
            self.invoke(session.set_download_scope, scope)

        @Slot()
        def prepareDownloadList(self):
            self.invoke(session.prepare_download_list)

        @Slot()
        def exportDownloadList(self):
            if session.controller.busy and session.download_scope != 'image':
                return
            path = QFileDialog.getExistingDirectory(None, session.downloads_view()['copy']['export'], '', QFileDialog.ShowDirsOnly)
            if path:
                self.invoke(session.export_downloads, path)

        @Slot()
        def useDownloadedFolder(self):
            if not session.can_manage():
                self.invoke(session.explain_busy)
                return
            path = QFileDialog.getExistingDirectory(None, session.downloads_view()['copy']['use_folder'], '', QFileDialog.ShowDirsOnly)
            if path:
                self.invoke(session.use_downloaded_folder, path)

        @Slot()
        def browsePackages(self):
            if session.controller.busy or session.importer.busy:
                return
            paths, _ = QFileDialog.getOpenFileNames(None, session.t('Import offline packages', '导入离线包'),
                                                    '', 'FreeVideo (*.zip)')
            if paths:
                self.invoke(session.import_packages, paths)

        @Slot()
        def clearRuntime(self):
            self.invoke(session.clear_runtime)

        @Slot()
        def browseRuntimePackage(self):
            self._browse_runtime(session.import_packages)

        @Slot()
        def browseRestorePackage(self):
            self._browse_runtime(session.restore_offline)

        def _browse_runtime(self, then):
            if session.controller.busy or session.importer.busy:
                return
            paths, _ = QFileDialog.getOpenFileNames(None, session.t('Choose environment ZIP', '选择运行环境包'),
                                                    '', 'FreeVideo (*.zip)')
            if paths:
                self.invoke(then, paths)

        @Slot('QVariantList')
        def importPackages(self, urls):
            paths = []
            for value in urls:
                url = value if isinstance(value, QUrl) else QUrl(str(value))
                if not url.isLocalFile():
                    # A hint, not a failure: the card stays as it was.
                    session.action_notice = 'drop_local_zip'
                    self.refresh()
                    return
                paths.append(url.toLocalFile())
            if paths:
                self.invoke(session.import_packages, paths)

        @Slot(int)
        def removeFolder(self, index):
            self.invoke(session.remove_folder, index)

        @Slot(str)
        def setLanPassword(self, value):
            self.invoke(session.change_lan_password, value)

        @Slot()
        def removeLanPassword(self):
            self.invoke(session.change_lan_password, None)

        @Slot(str)
        def lanPrograms(self, action):
            self.invoke(session.change_lan_programs, action)

        @Slot(result=bool)
        def copyLanPrograms(self):
            """Address, key and an example; the page never holds the key itself."""
            text = session.lan_programs_text()
            if text:
                app.clipboard().setText(text)
            return bool(text)

        @Slot(str)
        def copy(self, value):
            app.clipboard().setText(value)

        @Slot()
        def copyLog(self):
            self.invoke(lambda: app.clipboard().setText(session.full_log()))

        @Slot()
        def draftReport(self):
            self.invoke(session.draft_report)

        @Slot()
        def discardReport(self):
            self.invoke(session.discard_report)

        @Slot(result='QVariantList')
        def reportFiles(self):
            """Every file of the packed report, the generation records first."""
            from .diagnostics import GENERATIONS_ENTRY
            draft = session.report_draft
            if draft is None or session.report['status'] == 'running' or not draft.path.is_file():
                return []
            rows = [dict(name=name, folder=name.rpartition('/')[0], label=name.rpartition('/')[2], size=size,
                         record=name == GENERATIONS_ENTRY) for name, size in draft.entries()]
            # The files at the top level, then folder by folder, so each folder heading appears once.
            return sorted(rows, key=lambda row: (not row['record'], bool(row['folder']), row['folder']))

        @Slot(str, result='QVariantMap')
        def reportFile(self, name):
            from .diagnostics import GENERATIONS_ENTRY
            from .report_draft import lines, summary
            draft = session.report_draft
            if draft is None:
                return dict(text=False, lines=[], summary=[])
            text = draft.text(name)
            if text is None:
                return dict(text=False, lines=[], summary=[])
            return dict(text=True, lines=lines(text),
                        summary=['\n'.join(block) for block in summary(text, session.t)] if name == GENERATIONS_ENTRY else [])

        @Slot()
        def saveReport(self):
            if session.report['status'] == 'running' or session.report_draft is None:
                return
            path, _ = QFileDialog.getSaveFileName(None, session.t('Export report', '导出报告'),
                'freevideo-diagnostics-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '.zip',
                'ZIP (*.zip)')
            if path:
                # The dialog asked before replacing the name it returned; a name we extend was never asked about.
                from .launcher_session import report_target
                path, confirmed = report_target(path)
                self.invoke(session.save_report, path, confirmed)

        @Slot(str)
        def link(self, value):
            # A licence may be a text file on this computer rather than a web page.
            from .component_licenses import is_file
            from .windows_ux import open_browser, open_text
            if is_file(value):
                # A text inside the installation in use is opened through that installation's folder.
                engine = session.installation_engine()
                self.invoke(open_text, value, **(dict(engine=engine) if engine else {}))
            else:
                self.invoke(open_browser, value)

        @Slot()
        def wantReleaseMedia(self):
            # The notes window opened: the current version's picture or video may come now. The window calls this while
            # it is being shown, so the new state follows on the next turn rather than inside that change.
            if session.release_media_wanted:
                return
            session.release_media_wanted = True
            QTimer.singleShot(0, self.refresh)

        @Slot(str, str)
        def reportProblem(self, error, title):
            # The button shows "opened" at once and the form follows on the next turn, so a slow browser is not met with a second click.
            if not session.start_report(error, title):
                return
            self.refresh()
            QTimer.singleShot(0, lambda: self.openReport(error, title))

        def openReport(self, error, title):
            from . import __version__
            from .launcher_issue import acceleration_line, adapter_line, cuda_lines, environment_line, issue_url, machine_hardware, product_version, update_report_lines
            from .windows_ux import open_browser
            # The release (0.4.x) is named, not the build number; only fields that carry no path or user name travel.
            version = session.installed_product_version() or product_version(__version__)
            engine = session.installation_engine()
            url = issue_url(error, version, title, zh=session.chinese(),
                            environment=environment_line(version, machine_hardware(engine) if engine else {}),
                            diagnostics=[adapter_line(), *cuda_lines(error), acceleration_line(engine)] + update_report_lines(title))
            self.invoke(open_browser, url)

        @Slot()
        def openInstallFolder(self):
            from PySide6.QtGui import QDesktopServices
            # The package the launcher verifies is the folder it runs from; the installation's engine folder is the fallback.
            folder = Path(session.source)
            if not folder.is_dir():
                engine = session.installation_engine()
                folder = Path(engine).parent if engine else folder
            if sys.platform.startswith('linux'):
                from .windows_ux import open_folder
                if not open_folder(folder.resolve()):
                    session.action_notice = 'folder_open_failed'
                    self.refresh()
                return
            self.invoke(QDesktopServices.openUrl, file_url(folder.resolve()))

        @Slot(str)
        def openModelFolder(self, place=''):
            from PySide6.QtGui import QDesktopServices
            root = session._image_location()[0]
            folder = root
            try:
                # The model's own folder, only when it lies under the model directory and exists.
                wanted = Path(place).resolve() if place else None
                # One that lies elsewhere is opened where its row says so.
                said = {row.get('place') for name in ('rows', 'others') for row in self.shelf.value.get(name) or ()} if self.shelf else set()
                if getattr(session, 'other_videos', None):
                    said |= {row['folder'] for row in session.other_videos.rows(session.installation_engine())}
                if wanted and wanted.is_file():             # one file: the folder it is in
                    wanted = wanted.parent
                if wanted and wanted.is_dir() and (place in said or wanted == root.resolve() or root.resolve() in wanted.parents):
                    folder = wanted
            except (OSError, ValueError):
                pass
            if not folder.is_dir():
                return
            if sys.platform.startswith('linux'):
                from .windows_ux import open_folder
                if not open_folder(folder.resolve()):
                    session.action_notice = 'folder_open_failed'
                    self.refresh()
                return
            self.invoke(QDesktopServices.openUrl, file_url(folder.resolve()))

        @Slot()
        def openShortcutTarget(self):
            """FreeVideo's program, selected in its folder: the desktop and the Start menu have no entry for it."""
            from .windows_ux import reveal_file
            target = (session.controller.state.get('shortcut') or {}).get('target')
            if not target or not Path(target).is_file() or not reveal_file(target):
                session.action_notice = 'folder_open_failed'
            self.refresh()

        @Slot()
        def openWindowsSecurity(self):
            """Controlled folder access in Windows Security, else its first page; where neither opens, the key goes."""
            from .windows_ux import open_security
            if not open_security():
                session.controller.state = dict(session.controller.state, shortcut=dict(session.controller.state.get('shortcut') or {}, no_security=True))
            self.refresh()

        @Slot()
        def openUpdateFolder(self):
            """The folder of a downloaded launcher Windows did not let start, so the user can start it there."""
            from PySide6.QtGui import QDesktopServices
            folder = Path(session.update_blocked_path).parent if session.update_blocked_path else None
            if folder is None or not folder.is_dir():
                session.action_notice = 'folder_open_failed'
                self.refresh()
                return
            self.invoke(QDesktopServices.openUrl, file_url(folder.resolve()))

        @Slot()
        def openDeniedFolder(self):
            """Where the folder that could not be moved is, for a person who wants to look."""
            from PySide6.QtGui import QDesktopServices
            path = (self.value.get('failure') or {}).get('path')
            folder = Path(path).parent if path else None
            if folder is None or not folder.is_dir():
                session.action_notice = 'folder_open_failed'
                self.refresh()
                return
            self.invoke(QDesktopServices.openUrl, file_url(folder.resolve()))

        @Slot()
        def openDownloadFolder(self):
            from PySide6.QtGui import QDesktopServices
            folder = session.download_export
            if folder and Path(folder).is_dir():
                if session.action_notice == 'download_missing':
                    session.action_notice = ''
                if sys.platform.startswith('linux'):
                    from .windows_ux import open_folder
                    if not open_folder(Path(folder).resolve()):
                        session.action_notice = 'folder_open_failed'
                        self.refresh()
                    return
                self.invoke(QDesktopServices.openUrl, file_url(Path(folder).resolve()))
            else:
                session.action_notice = 'download_missing'
                self.refresh()

        @Slot(str)
        def selectSource(self, value):
            self.invoke(session.select_source, value)

        @Slot(str)
        def selectProxyMode(self, value):
            self.invoke(session.select_proxy_mode, value)

        @Slot()
        def speedTest(self):
            self.invoke(session.speed_test)

        @Slot(int, bool)
        def compatibility(self, level, automatic):
            self.invoke(session.set_compatibility, level, automatic)

        @Slot(int)
        def compatibilityLevel(self, level):
            self.invoke(session.set_compatibility_level, level)

        @Slot(str)
        def update(self, token):
            self.invoke(session.update, token)

        @Slot()
        def dismissUpdate(self):
            self.invoke(session.dismiss_update)

        @Slot(str)
        def checkUpdates(self, token):
            self.invoke(session.check_update, token)

        @Slot(str)
        def terminal(self, path):
            session.log_source = path
            self.refresh()

        @Slot()
        def clearTerminal(self):
            session.tail.clear()
            self.refresh()

        @Slot()
        def dismissNotice(self):
            self.invoke(session.dismiss_notice)

        @Slot(result=str)
        def closeChoice(self):
            # Closing already decided (an update hand-over, or Exit chosen): nothing more to ask.
            if session.closing or session.update_launch:
                return ''
            try:
                return session.close_choice()
            except Exception:
                return ''

        @Slot(result=int)
        def closeWaiting(self):
            return session.close_waiting

        @Slot(result=bool)
        def closeDownloading(self):
            try:
                return session.models_downloading()
            except Exception:
                return False

        @Slot(result='QVariant')
        def stopChoice(self):
            try:
                return session.stop_choice()
            except Exception:
                return dict(kind='unknown', count=0)

        @Slot(result=str)
        def returnPlace(self):
            """Where the window can be reopened from while it is in the background."""
            if not tray_available():
                return 'taskbar'
            return 'menubar' if sys.platform == 'darwin' else 'tray'

        @Slot()
        def runInBackground(self):
            """Hide the window and leave the launcher, with the ComfyUI it started, running."""
            self.hide_to_background()

        @Slot()
        def close(self):
            self.invoke(session.close)

        @Slot()
        def shutdown(self):
            self.timer.stop()
            if self.tray is not None:
                self.tray.hide()
            for page in (self.acceleration, self.shelf):
                if page is not None:
                    page.end()
            session.close()

        def take_down(self):
            """The last thing before main() returns; no event is handled after it. The QML tree goes before what it reads
            here (this object, the theme), the icon beside the clock before its menu. The application stays: PySide ends
            it itself, once the threads that Python waits for have ended; they may still tell this object something."""
            self.setParent(None)        # the engine would take it, and the icon, along
            _take_down(engine, *filter(None, (self.tray, self.menu)))
            self.tray = self.menu = None

        def show_window(self):
            """Bring the window back from the background (tray, Dock, or a second start of the launcher)."""
            if self.tray is not None:
                self.tray.hide()
            window = engine.rootObjects()[0]
            window.showNormal()
            window.raise_()
            window.requestActivate()

        def hide_to_background(self):
            window = engine.rootObjects()[0]
            if not tray_available():
                # No tray to return from: minimise, so the window stays reachable on the taskbar.
                window.showMinimized()
                return
            if self.tray is None:
                self.tray = self.make_tray()
            app.setQuitOnLastWindowClosed(False)
            self.tray.show()
            window.hide()

        def make_tray(self):
            from PySide6.QtGui import QAction
            from PySide6.QtWidgets import QMenu, QSystemTrayIcon
            tray = QSystemTrayIcon(icon, self)
            tray.setToolTip('FreeVideo')
            menu = QMenu()
            open_action = QAction(session.t('Open FreeVideo', '打开 FreeVideo'), menu)
            exit_action = QAction(session.t('Exit', '退出'), menu)
            open_action.triggered.connect(self.show_window)
            exit_action.triggered.connect(self.exit_from_tray)
            menu.addAction(open_action)
            menu.addAction(exit_action)
            tray.setContextMenu(menu)
            tray.activated.connect(lambda reason: self.show_window() if reason in (
                QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) else None)
            self.menu = menu
            return tray

        def exit_from_tray(self):
            # The same questions as closing the window where work would be lost (a task of the
            # launcher, or a video being generated), asked in the window brought back; otherwise exit.
            from PySide6.QtCore import QMetaObject
            window = engine.rootObjects()[0]
            QMetaObject.invokeMethod(window, 'askExit')
            if window.property('closePending') or window.property('closeChoice'):
                self.show_window()

    class QuitFilter(QObject):
        """Cmd-Q, the Dock's Quit and signing out on a Mac end the program without closing its window, so what closing
        asks is asked here. Refusing the event keeps the program open; a sign-out is then cancelled by the system."""
        def eventFilter(self, watched, event):
            # The launcher's own quit comes this way too: once it is closing (an answer, an update) nothing is asked.
            if event.type() != QEvent.Type.Quit or session.closing or session.update_launch or session.smoke:
                return False
            from PySide6.QtCore import QMetaObject
            window = engine.rootObjects()[0]
            QMetaObject.invokeMethod(window, 'askQuit')
            if not (window.property('closePending') or window.property('closeChoice')):
                return False
            if not window.isVisible() or window.visibility() == window.Visibility.Minimized:
                bridge.show_window()
            else:       # as it is: a full-screen window stays one
                window.raise_()
                window.requestActivate()
            event.ignore()
            return True

    from .model_guidance import cloud_models, runtime_links
    if sys.platform == 'win32':
        # Windows calls a window "not responding" the moment it shows when its thread took no message for five seconds before, as at the first
        # start after an update, which writes the source. None of ours is there yet: this only tells it that we listen.
        from PySide6.QtCore import QEventLoop
        app.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
    engine = ahead.pop(0) if ahead else QQmlApplicationEngine()
    bridge = Bridge()
    engine.rootContext().setContextProperty('backend', bridge)
    engine.rootContext().setContextProperty('initialState', bridge.value)
    engine.rootContext().setContextProperty('cloudLinks', cloud_models())
    engine.rootContext().setContextProperty('runtimeLinks', runtime_links())
    engine.rootContext().setContextProperty('theme', theme(bridge.lite))
    engine.rootContext().setContextProperty('multimedia', multimedia_available())
    from .launcher_accel import create as acceleration
    bridge.acceleration = acceleration(bridge, session.engine_root, making=session.generating, queued=session.videos_wait)       # does nothing until a page opens it
    engine.rootContext().setContextProperty('accel', bridge.acceleration)
    from .launcher_shelf import create as shelf
    bridge.shelf = shelf(bridge, session.engine_root)
    bridge.shelf.gone.connect(lambda row: bridge.invoke(session.upgrade.room_again, session.engine_root()))      # what did not fit may fit now
    engine.rootContext().setContextProperty('shelf', bridge.shelf)
    from . import launcher_opens
    launcher_opens.step('told')
    engine.load(file_url(Path(__file__).parent / 'launcher/Main.qml'))
    launcher_opens.step('laid_out')
    if ahead:
        ahead.clear()       # the engine has them by now, and they go before it does
    if not engine.rootObjects():
        bridge.timer.stop()
        raise RuntimeError('FreeVideo desktop layout could not be loaded')
    window = engine.rootObjects()[0]
    window.setIcon(icon)
    bridge.instance = serve_instance(app, session, bridge, instance) if instance else None
    if bridge.instance is not None:
        from . import start_window
        start_window.answers_on(instance)
    remember_language()
    _opened()
    # Clicking the Dock icon (or any activation) of a launcher running in the background brings the window back.
    if sys.platform == 'darwin':
        app.installEventFilter(QuitFilter(engine))
        app.applicationStateChanged.connect(lambda state: bridge.show_window()
            if state == Qt.ApplicationState.ApplicationActive and not window.isVisible()
            and not (bridge.menu is not None and bridge.menu.isVisible()) else None)
    if sys.platform == 'darwin':
        # Native traffic lights and resizing, with content behind the titlebar.
        # ApplicationWindow keeps controls inside the platform's safe area.
        window.setFlag(Qt.ExpandedClientAreaHint, True)
        window.setFlag(Qt.NoTitleBarBackgroundHint, True)
    available = app.primaryScreen().availableGeometry()
    width = min(1440, int(available.width() * .86))
    height = min(1020, int(available.height() * .88))
    window.setMinimumWidth(min(780, width))
    window.setMinimumHeight(min(540, height))
    window.resize(width, height)
    window.setPosition(available.x()+(available.width()-width)//2, available.y()+(available.height()-height)//2)
    window.setVisible(show)
    if show:
        from . import start_window
        if start_window.take():     # the small window of this start goes when this one is drawn, and not before
            drawn = window.frameSwapped.connect(lambda: (window.frameSwapped.disconnect(drawn), start_window.opened()), Qt.QueuedConnection)
            QTimer.singleShot(3000, start_window.opened)
        if forward:
            # Seconds have passed since the click: a window that only appears can be behind the ones used meanwhile.
            window.raise_()
            window.requestActivate()
        from . import launcher_code, launcher_opens, start_program
        start_program.shown()
        launcher_code.later()
        QTimer.singleShot(0, lambda: launcher_opens.note(result='window'))
        QTimer.singleShot(1500, window, lambda: launcher_opens.note(front=window.isActive()))
        from . import window_cache
        QTimer.singleShot(10000, window, lambda: window_cache.clear_soon(Path(__file__).parent / 'launcher'))
    app.aboutToQuit.connect(lambda: setattr(bridge, 'closing', True))      # nothing is said to a window that is going
    app.aboutToQuit.connect(bridge.shutdown)
    # Keep Python-owned objects alive as long as the QML engine.
    engine.bridge = bridge
    engine.session = session
    return app, engine, window, bridge


def save_screenshot(window, bridge, path):
    if not bridge.value.get('access_links'):
        window.grabWindow().save(str(path))


def smoke_test(app, engine, window, bridge, destination):
    """Exercise the packaged QML, manifests and managed-Python entry point."""
    import queue
    from PySide6.QtCore import QTimer
    from .desktop_runtime import check_launcher_payload, check_launcher_reopen
    from .comfy_setup import SetupRunner
    from .launcher_update import current_build
    from .monitoring import save
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    session = engine.session
    try:
        payload = check_launcher_payload(session.source, destination)
        payload['reopen'] = check_launcher_reopen(destination)
        from .linux_bundle import frozen_linux, child_environment
        if frozen_linux():
            import subprocess
            from .network import curl_command
            command = curl_command(5)
            version = subprocess.run([command[0], '--version'], env=child_environment(),
                                     capture_output=True, text=True, timeout=10, check=True).stdout
            if 'https' not in version:
                raise RuntimeError('Packaged curl lacks HTTPS support')
            payload['curl'] = dict(executable=command[0], version=version.splitlines()[0])
        from PySide6.QtQuick import QQuickItem
        for page in ('comfy', 'models', 'progress', 'launcher'):
            session.page = page
            bridge.refresh()
            app.processEvents()
            primary = window.findChild(QQuickItem, 'primaryButton')
            if primary is None or not primary.isVisible() or primary.width() < 40:
                raise RuntimeError('Packaged launcher action is not visible: ' + page)
            if page == 'progress':
                # The last setup step shows the finished ones with a check mark; keep it for the font check.
                save_screenshot(window, bridge, destination / 'launcher-steps.png')
        window.setProperty('settingsOpen', True)
        app.processEvents()
        window.setProperty('settingsOpen', False)
        # The licence list opens, and an offline runtime's licence texts open from the package itself.
        from PySide6.QtCore import QObject
        from . import component_licenses as licences
        window.setProperty('licensesOpen', True)
        app.processEvents()
        dialog = window.findChild(QObject, 'licensesDialog')
        if dialog is None or not dialog.property('visible'):
            raise RuntimeError('Packaged launcher licence list does not open')
        window.setProperty('licensesOpen', False)
        rows = licences.bundle(destination, dict(files=[dict(path=name) for name in ('cudart64_13.dll', 'cudnn64_9.dll', 'libiomp5md.dll')]))
        texts = {row['key']: row['link'] for row in rows[2:]}
        missing = {key: link for key, link in texts.items() if not licences.is_file(link) or not io_path(link).is_file()}
        if len(texts) != 4 or missing:
            raise RuntimeError('Packaged licence texts are missing: %r' % (missing or texts))
        session.page = 'comfy'
        bridge.refresh()
        payload.update(wizard_pages=3, launcher_page=True, download_controls=True, renderer='Qt Quick/software',
                       licence_texts=texts)
        build = current_build()
        if getattr(sys, 'frozen', False) and build is None:
            raise ValueError('Packaged launcher update identity is missing')
        if getattr(sys, 'frozen', False) and os.name == 'nt':
            from .frozen_checks import self_start
            payload['self_start'] = self_start()
        events = queue.Queue()
        runner = SetupRunner(session.source, events, destination / 'help')
        runner.start('help', destination / 'engine', ['--help'])
    except Exception:
        save(destination / 'smoke.json', dict(success=False, error=traceback.format_exc()))
        app.quit()
        return
    deadline = time.monotonic() + 240
    timer = QTimer(bridge)
    def finish():
        if runner.busy and time.monotonic() < deadline:
            return
        result = None
        while not events.empty():
            kind, value = events.get_nowait()
            if kind == 'done':
                result = value
        imported = [p for p in ('torch', 'triton', 'transformers', 'tkinter') if p in sys.modules]
        save(destination / 'smoke.json', dict(success=bool(result and result['status'] == 'complete' and not imported),
            task=result, interface='Qt Quick launcher', build=build, source=str(session.source),
            payload=payload, model_modules_imported=imported))
        save_screenshot(window, bridge, destination / 'launcher.png')
        if runner.busy:
            runner.cancel()
        timer.stop()
        app.quit()
    timer.timeout.connect(finish)
    timer.start(100)


def smoke_connect(app, engine, window, bridge, destination, values):
    """Connect the packaged launcher to an existing installation, as a person would, and open ComfyUI.

    Exercises what only a packaged launcher does on a real installation: its
    helper processes, the environment of the programs it starts, its source copy.
    """
    from PySide6.QtCore import QTimer
    from .comfy_launcher_runtime import server_info
    from .monitoring import save
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    session = engine.session
    for key, value in values.items():
        session.edit(key, value)
    session.action('primary')
    session.action('primary')
    deadline = time.monotonic() + 900
    timer = QTimer(bridge)
    def step():
        state = session.controller.state
        status = state.get('status')
        if session.controller.busy:
            return
        if status == 'review' and time.monotonic() < deadline:
            session.action('primary', True)
            return
        if status in ('open', 'failed', 'cancelled', 'restart-required') or time.monotonic() > deadline:
            from .app_entry import base_url
            info = server_info(base_url(state['url'])) if status == 'open' else {}
            save(destination / 'connect.json', dict(success=status == 'open' and info.get('status') == 'freevideo',
                                                    status=status, error=state.get('error'), url=state.get('url'), server=info))
            save_screenshot(window, bridge, destination / 'connected.png')
            timer.stop()
            app.quit()
    timer.timeout.connect(step)
    timer.start(250)


def follow(app, run, parent, every=500):
    """Let an unattended installation (unattended.Unattended) take its steps while the window is open, and end the program after
    the last one. Returns the list its code will be in."""
    from PySide6.QtCore import QTimer
    clock, ended = QTimer(parent), []

    def step():
        try:
            code = run.step()
        except Exception:
            code = run.fail(traceback.format_exc())
        if code is not None:
            clock.stop()
            ended.append(code)
            app.exit()                      # quit() closes the window first, which asks what FreeVideo should do
    clock.timeout.connect(step)
    clock.start(every)
    return ended


def main(session=None):
    from . import start_window
    from .link_scheme import only_link_argv
    start_window.take()         # before any other program is started
    sys.argv[:] = only_link_argv(sys.argv)
    from .installed_entry import protect
    # The process hosts below start other programs (ComfyUI, install steps) with the environment the launcher gave them;
    # PYTHONSAFEPATH would stop ComfyUI's main.py from importing from its own folder, so only the launcher itself is protected.
    frozen = getattr(sys, 'frozen', False)
    if not (frozen and (sys.platform == 'darwin' and sys.argv[1:2] == ['--macos-process-host']
                        or sys.platform.startswith('linux') and sys.argv[1:2] == ['--freevideo-module'])):
        protect()
    if frozen and os.name == 'nt':
        from .unpacked_files import keep
        keep()
    if (getattr(sys, 'frozen', False) and sys.platform == 'darwin'
            and sys.argv[1:2] == ['--macos-process-host']):
        from .macos_process_host import main as supervise
        raise SystemExit(supervise(sys.argv[2:]))
    if frozen and sys.platform == 'darwin' and sys.argv[1:2] == ['--check-certificates'] and len(sys.argv) == 3:
        from .mac_certificates import check         # for the check of a finished app (distribution/installation-ci.yml)
        Path(sys.argv[2]).write_text(json.dumps(check()), encoding='utf-8')
        raise SystemExit(0)
    # A Mac app carries its own lightweight interpreter. Dispatch managed
    # children before Qt and run from the durable deployed source, so a fresh
    # Mac does not need a system Python or Homebrew merely to review setup.
    if (getattr(sys, 'frozen', False) and sys.platform == 'darwin'
            and len(sys.argv) >= 3 and sys.argv[1] == '--managed'):
        source = Path(sys.argv[2])
        if not (source / 'freevideo_engine/managed.py').is_file():
            raise ValueError('The managed launcher source is missing')
        sys.path.insert(0, str(source))
        import freevideo_engine
        freevideo_engine.__path__.insert(0, str(source / 'freevideo_engine'))
        from .managed import main as managed
        raise SystemExit(managed(sys.argv[3:]))
    if getattr(sys, 'frozen', False) and sys.platform.startswith('linux'):
        from .linux_bundle import prepare
        prepare()
        # Helpers such as Linux process supervision run this executable again
        # (processes.module_command); dispatch them before any window exists.
        if sys.argv[1:2] == ['--freevideo-module'] and len(sys.argv) >= 3:
            import runpy
            module = sys.argv[2]
            if module not in ('freevideo_engine.linux_process_host',):
                raise SystemExit('Unknown launcher helper: ' + module)
            # A helper has no window: what PyInstaller set for Qt and for its own
            # bootloader must not reach the programs it supervises.
            from .linux_bundle import child_environment
            clean = child_environment()
            os.environ.clear()
            os.environ.update(clean)
            sys.argv = [module, *sys.argv[3:]]
            runpy.run_module(module, run_name='__main__', alter_sys=True)
            raise SystemExit(0)
    smoke = '--smoke-test' in sys.argv
    connect = json.loads(sys.argv[sys.argv.index('--smoke-connect') + 1]) if smoke and '--smoke-connect' in sys.argv else None
    from . import unattended
    wanted = None
    if session is None and not smoke:
        try:
            wanted = unattended.options(sys.argv[1:])
        except ValueError as error:
            from .launcher_session import log_error
            log_error(str(error))
            raise SystemExit(unattended.REFUSED) from None
    silent = bool(wanted and wanted['silent'])
    from .desktop_runtime import launcher_root
    from . import launcher_opens
    portable_root = Path(sys.executable).parent
    whole = session is None and frozen and not smoke and (io_path(portable_root) / 'portable.json').is_file()
    if frozen and not smoke:
        from .launcher_update import current_build
        # An offline package keeps its launcher's files inside itself (portable_session).
        launcher_opens.begin(portable_root / 'engine/launcher' if whole else launcher_root(), (current_build() or {}).get('product_version'))
    if whole:
        from .portable_launcher import portable_session
        session = portable_session(portable_root)
    from .link_scheme import clear_start_link, take_start_link
    link = take_start_link(sys.argv[1:], smoke)  # a freevideo:// link this start was given (Windows, Linux)
    identity = None
    if not smoke and not silent and session is None:
        from .launcher_update import current_build, forward_approved, handed_over, opened_under_update
        identity = current_build()
        _give_foreground()      # the newer version started here opens the window this click asked for
        if identity and (forward_approved(identity, launcher_root(), ask_older_version, ask_newer_version)
                         or opened_under_update(launcher_root(), ask_older_version)):
            launcher_opens.note(result='other_version')
            return
    clear_start_link()
    if os.name == 'nt':
        # Console helpers inherit one hidden console instead of opening CMD windows.
        import ctypes
        lib = ctypes.windll.kernel32
        lib.GetConsoleWindow.restype = ctypes.c_void_p
        if not lib.GetConsoleWindow():
            lib.AllocConsole()
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(lib.GetConsoleWindow()), 0)
    instance, restarted = None, False
    if session is None and not smoke:
        # A launcher already running for this installation, perhaps in the background, shows its window and
        # this start ends here: it must neither build a second session nor start a second ComfyUI.
        from PySide6.QtWidgets import QApplication
        from .windows_ux import taskbar_identity
        taskbar_identity()
        QApplication.instance() or QApplication([sys.argv[0]])
        replacing = bool(identity and handed_over(identity, launcher_root()))
        instance = own_name(instance_name(), replacing=replacing, **(dict(link=link) if link else {}))
        if instance is None:
            launcher_opens.note(result='already_open')
            if silent:
                raise SystemExit(unattended.OPEN)
            return
        # The hand-over counts for minutes; a start this soon after it is the update's own, a later one a person's again.
        restarted = replacing and handed_over(identity, launcher_root(), seconds=60)
        launcher_opens.note(after_update=restarted, beside=instance.endswith(BESIDE))
    launcher_opens.step('alone')
    ahead = None if smoke or silent else window_ahead()
    launcher_opens.step('qt')
    from .launcher_session import Session
    from .launcher_settings import Store
    launcher_opens.step('modules')
    if session is None:
        session = Session(smoke=smoke, unattended=silent, store=Store(launcher_root(),
            documents=launcher_root() / 'smoke-documents' if smoke else None))
    launcher_opens.step('session')
    if wanted and wanted['folder']:
        try:
            unattended.place(session, wanted['folder'])
        except ValueError as error:
            from .launcher_session import log_error
            log_error(str(error))
            if silent:
                session.close()
                raise SystemExit(unattended.REFUSED) from None
            session.error = str(error)
    app, engine, window, bridge = create_ui(session, instance=instance, ahead=ahead, **(dict(forward=False) if restarted or silent else {}))
    if silent:
        run = unattended.Unattended(session)
        ended = follow(app, run, bridge)
    elif not smoke:
        from .launcher_aside import Aside
        after_first_picture(window, lambda: setattr(session, 'aside', Aside()))
        watch_opened_links(app, session)
        if frozen:
            after_first_picture(window, lambda: look_at_source(app, session))
        if link:
            session.open_link(link)
        else:
            # After the first picture: the window does not wait for what it may open.
            after_first_picture(window, lambda: beside(app, lambda: brings_plugin(session), lambda: open_brought_plugin(app, session)))
    if smoke:
        from PySide6.QtCore import QTimer
        destination = sys.argv[sys.argv.index('--smoke-test')+1]
        if connect is not None:
            QTimer.singleShot(0, lambda: smoke_connect(app, engine, window, bridge, destination, connect))
        else:
            QTimer.singleShot(0, lambda: smoke_test(app, engine, window, bridge, destination))
    try:
        app.exec()
    finally:
        bridge.shutdown()
        if bridge.instance is not None:
            # The program may still finish a copy of itself for the desktop icon; a start meanwhile opens at once instead
            # of asking a window that is gone.
            bridge.instance.close()
        app.processEvents()
        bridge.take_down()
    if silent:
        unattended.end(ended[0] if ended else run.fail('the window was closed'))


if __name__ == '__main__':
    main()
