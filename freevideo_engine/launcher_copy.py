"""Translate launcher presentation without changing worker events or logs."""
import re

from .terminal_ui import clean
from .model_repair import PROGRESS as MODEL_REPAIR_PROGRESS
from .model_status import NAMES
from .i18n import KEY_SEPARATOR, catalog, code_language, from_simplified, lookup


ACTION_COPY = {
    'first_use_log': ('FreeVideo is being installed. Terminal output will appear here when installation is complete.',
                      '正在安装 FreeVideo，安装完成后这里会显示终端输出。'),
    'first_use': ('FreeVideo is being installed. This can be changed after installation is complete. Progress is shown on the Installation page.',
                  '正在安装 FreeVideo，安装完成后可以更改。进度可在“安装”页查看。'),
    'download_missing': ('The download folder no longer exists. Export the list again.',
                         '下载目录已不存在，请重新导出清单'),
    'folder_open_failed': ('The folder could not be opened automatically. Open it in a file manager.',
                           '无法自动打开该文件夹，请在文件管理器中手动打开'),
    'installation_missing': ('There is no installation information yet. Complete installation first.',
                             '尚无安装信息，请先完成安装'),
    'not_checked': ('This computer could not be checked. Try again.', '未能检查这台电脑，请重试。'),
    'start_stopped': ('Startup canceled.', '已取消启动。'),
    'install_stopped': ('Installation stopped', '安装已停止'),
    'install_goes_on': ('Setup could not be stopped and is still running.', '未能停止安装，安装会继续。'),
    # An engine update the user clicked found the engine already up to date: said, not silent.
    'engine_current': ('The engine is already up to date', '引擎已是最新版本'),
    'installation_unavailable': ('FreeVideo’s folder could not be opened. It may have been moved or renamed, or its drive may be disconnected. Connect the drive, or choose the folder’s current location below.',
                                 '无法打开 FreeVideo 的文件夹。它可能已被移动或改名，或所在磁盘没有连接。请连接磁盘，或在下方选择文件夹现在的位置。'),
    'checking_update': ('Checking for updates. Please wait.', '正在检查更新，请稍候'),
    'update_install_failed': ('The update could not be installed. You can keep using the current version.',
                              '无法安装更新。当前版本可以照常使用。'),
    'drop_local_zip': ('Only ZIP files saved on this computer can be imported. Download the package first, then drag it here.',
                       '只能导入已保存到本机的 ZIP 文件。请先下载离线包，再把它拖到这里。'),
    'update_page_failed': ('The browser did not open. Copy the release page address below and open it in your browser.',
                           '浏览器未能打开。请复制下面的发布页地址，在浏览器里打开。'),
    'busy': ('A background task is running. You can do this when it finishes.',
             '后台正在忙，完成后可以操作'),
    # The same sentence, saying which running operation holds this one back.
    'busy_switch': ('The video model is being switched. You can do this when it finishes.', '正在更换视频模型，完成后再操作。'),
    'busy_download': ('A model is downloading. You can do this when it finishes.', '正在下载模型，完成后再操作。'),
    'busy_install': ('Setup is running. You can do this when it finishes.', '正在安装，完成后再操作。'),
    'busy_import': ('Offline packages are being imported. You can do this when it finishes.', '正在导入离线包，完成后再操作。'),
    'busy_cleanup': ('A cleanup is running. You can do this when it finishes.', '正在清理，完成后再操作。'),
    'busy_update': ('An update is in progress. You can do this when it finishes.', '正在更新，完成后再操作。'),
    # An older version was opened by hand and chosen while a video is being made: where to do it afterwards.
    'back_waits': ('Generating now, so nothing was changed. When it is done, choose {old} in Settings › Version & updates › Other versions.',
                   '正在生成，暂时没有退回。完成后，可在 设置 › 版本与更新 › 其他版本 中选择 {old}。'),
    'back_waits_reopen': ('Generating now, so nothing was changed. When it is done, open {old} again.',
                          '正在生成，暂时没有退回。完成后请再打开一次 {old}。'),
    'import_queued': ('Saved. Importing will start when the current task finishes.',
                      '已记下，处理完当前任务后自动导入'),
    'setup_queued': ('Models are being prepared in the background. Setup will continue when they are ready.',
                     '后台正在准备模型，好了会接着继续'),
    'setup_job': ('A video is still generating. Setup will continue when it has finished.',
                  '还有视频正在生成，完成后将自动继续'),
    'update_queued': ('The update will start after the current task finishes.',
                      '当前任务完成后会自动更新'),
}


SOURCES = {
    'auto': ('Automatic', '自动选择'), 'official': ('Hugging Face', 'Hugging Face'),
    'hf-mirror': ('HF Mirror', 'HF 镜像'), 'modelscope': ('ModelScope', '魔搭'),
    'user': ('Custom source', '自定义源'), 'mirror': ('Custom source', '自定义源'),
}

ZH = dict([
    ('The network is slow. Downloading again; this may take a while.', '网络较慢，正在重试'),
    ('Waiting for free memory', '正在等待可用内存'),
    ('Prepare Python', '准备运行环境'), ('Install Python', '安装运行环境'),
    ('Prepare download tools', '准备下载工具'), ('Tsinghua mirror', '清华镜像'),
    ('Preparing installation', '准备安装'), ('Checking the environment', '正在检查运行环境'),
    ('Testing download sources', '正在测试下载源'), ('Preparing download tools', '正在准备下载工具'),
    ('FreeVideo is installing, updating or cleaning up; continues after it', 'FreeVideo 正在安装、更新或清理，结束后自动继续'),
    ('GitHub mirror', 'GitHub 镜像'), ('attempt', '正在连接'),
    ('fallback', '正在切换下载源'), ('switching', '正在切换下载源'), ('route-retry', '正在切换连接'),
    ('verifying', '正在检查'), ('no-progress', '下载无进展'),
    ('slow-transfer', '持续低速'), ('resume-refused', '当前下载源不支持续传'),
    ('Download PyTorch + CUDA', '下载运行组件'),
    ('Use existing Python', '使用已有环境'), ('Create Python environment', '创建运行环境'),
    ('Install PyTorch + CUDA', '安装运行组件'),
    ('Install engine dependencies', '安装生成组件'), ('Install encoder support', '安装编码组件'),
    ('Install model support', '安装模型组件'), ('Download model code', '下载模型组件'),
    ('Check text encoder', '检查提示词模型'), ('Download model weights', '下载所需模型'),
    ('Reuse models / download missing files', '复用模型并补齐文件'),
    ('Verify / reuse local models', '检查并复用已有模型'),
    ('Verify existing models', '校验已有模型'), ('Check existing model folders', '查找已有模型'),
    ('Find existing models', '查找已有模型'), ('Verify local model', '校验已有模型'),
    ('Copy local model', '复制模型'), ('Reuse local model', '复用模型'),
    ('Existing models checked', '已有模型检查完成'), ('Check local models', '检查已有模型'),
    ('Local models verified', '已有模型校验完成'),
    ('Optimize model storage', '准备模型'), ('Finish model storage', '完成模型准备'),
    ('Test GPU acceleration', '检查 GPU 加速'), ('Check GPU runtime', '检查 GPU 运行环境'),
    ('Check installed packages', '检查运行环境'), ('Save installed versions', '保存安装信息'),
    ('Check build tools', '检查安装工具'), ('Build SageAttention 2', '准备显卡加速'),
    ('Install SageAttention 2', '安装显卡加速组件'), ('Prepare dependencies', '准备运行组件'),
    # The parallel phase also downloads the models (internal names stay as they are).
    ('Install components in parallel', '安装组件和模型'),
    ('Install with space saver', '安装组件和模型（极限省空间）'),
    ('Download the new model', '下载新模型'), ('Model downloaded', '模型已下载'),
    ('Model download incomplete', '模型下载未完成'),
    ('Release installation cache', '释放安装缓存'),
    ('Install acceleration and download models', '安装加速组件和下载模型'),
    ('Verify installation on your GPU', '检查 GPU 加速'), ('Finish setup', '完成安装'),
    ('Setup complete', '安装完成'), ('Setup interrupted', '安装已暂停'), ('Setup failed', '安装未完成'),
    # The steps below prepare FreeVideo's own runtime environment, so they say so; only the one that
    # downloads the ComfyUI software itself keeps its name.
    ('Download ComfyUI', '下载 ComfyUI'), ('Create ComfyUI Python environment', '创建运行环境'),
    ('Prepare ComfyUI GPU packages', '准备加速组件'),
    ('Install ComfyUI packages', '安装运行组件'), ('Check ComfyUI dependencies', '检查运行环境'),
    ('Finish ComfyUI setup', '完成运行环境安装'), ('ComfyUI ready', '运行环境已就绪'),
    ('Prepare ComfyUI', '准备运行环境'), ('Update packages', '更新运行组件'),
    ('Prepare ComfyUI environment', '准备运行环境'),
    ('Open FreeVideo', '打开 FreeVideo'), ('Starting FreeVideo', '正在启动 FreeVideo'),
    ("Preparing FreeVideo's files", '正在准备 FreeVideo 所需的文件'),
    ('A plugin changed parts FreeVideo needs to run. Repairing them…', '有个插件改动了 FreeVideo 运行所需的组件，正在修复…'),
    ('FreeVideo needs an internet connection once to finish preparing. It continues by itself when the connection is back.',
     'FreeVideo 需要联网完成一次准备。网络恢复后会自动继续。'),
    ('Loading nodes and the web interface', '正在加载界面'),
    ('Still loading. This may take a few more minutes.', '仍在加载，可能还需要几分钟'),
    ('Checking configuration', '检查配置'), ('Check installation', '检查安装'),
    ('Verify bundled files', '校验离线包'), ('Check local files', '检查本地文件'),
    ('All bundled files verified', '离线包校验完成'),
    ('Detecting the GPU', '正在检测显卡'), ('Testing acceleration', '正在测试加速组件'),
    ('Start FreeVideo', '启动 FreeVideo'),
    ('Ready', '已就绪'), ('Verified and ready', '已就绪'),
    ('Stopped; files retained', '已暂停，下载进度已保留'),
    ('Local verification stopped; files retained', '校验已暂停，文件已保留'),
    ('Download and prepare the private Python runtime', '准备运行环境'),
    ('Check the Python already prepared by the launcher', '检查已有环境'),
    ('Prepare an isolated environment for FreeVideo', '创建 FreeVideo 运行环境'),
    ('Download and install the GPU runtime packages', '下载并安装 GPU 运行组件'),
    ('Download and install video and text encoding libraries', '下载并安装生成组件'),
    ('Connect the encoder to FreeVideo', '准备提示词模型'), ('Install the verified model code', '安装模型组件'),
    ('Prepare model source files while runtime packages download', '下载模型组件'),
    ('Verify that the text encoding library loads', '检查提示词模型'),
    ('Download and verify the video model and text encoder', '下载并校验模型'),
    ('Prepare compact FP8 weights for your GPU', '准备适配显卡的模型'),
    ('Prepare the model weights for your GPU', '准备适配显卡的模型'),
    ('Run small checks on your GPU', '检查 GPU 加速是否可用'),
    ('Verify prepared weights and apply your storage choice', '检查模型文件'),
    ('Verify dependency compatibility', '检查运行组件'),
    ('Record versions for future diagnostics', '保存安装信息'),
    ('Verify the compiler before building GPU acceleration', '检查编译工具'),
    ('Compile acceleration for your GPU', '准备显卡加速'),
    ('the first build takes longer', '首次准备需要一些时间'),
    ('Install the prepared GPU acceleration package', '安装显卡加速组件'),
    ('Install the verified Windows acceleration package', '安装显卡加速组件'),
    ('Verify CUDA and the Windows runtime libraries', '检查运行组件'),
    ('Prepare verified source files', '准备组件文件'), ('Download verified source code', '下载组件文件'),
    ('Prepare source files for installation', '准备安装文件'),
    ('Download and verify required files', '下载并校验所需文件'),
    ('Dependencies resolved', '组件检查完成'), ('preparing downloads', '准备下载'),
    ('Downloads ready', '下载完成'), ('Downloading packages', '下载组件'), ('installing packages', '安装组件'),
    ('Packages installed', '组件已安装'), ('finishing checks', '完成检查'),
    ('Installing packages', '安装组件'), ('Compiling CUDA kernels', '准备显卡加速'),
    ('Load cached blocks and upload resident weights', '加载模型'), ('Finish model placement', '完成模型加载'),
    ('Verify cached weights', '校验模型缓存'), ('Read and convert source weights', '正在准备模型'),
    ('Storage ready', '模型文件已就绪'), ('Download', '下载'), ('Model', '模型'),
    ('Video model', '视频模型'), ('Video decoder', '视频解码组件'), ('text encoder', '提示词模型'),
    ('Text encoder', '提示词模型'),
    ('ModelScope', '魔搭'), ('ModelScope parallel', '魔搭'), ('HF Mirror', 'HF 镜像'),
    ('HF Xet', 'Hugging Face'), ('HF HTTP', 'Hugging Face'), ('Parallel HTTP', '并行下载'),
    ('Custom source', '自定义源'), ('Model source', '模型下载源'),
    ('official source', '官方源'), ('Nanjing University mirror', '南京大学镜像'),
    ('SJTU mirror', '上海交通大学镜像'), ('Aliyun mirror', '阿里云镜像'),
    ('Tsinghua mirror', '清华镜像'), ('GitHub mirror', 'GitHub 镜像'), ('npm mirror', 'npm 镜像'),
    ('your Python mirror', '自定义 Python 镜像'), ('your configured source', '自定义源'),
    ('Retrying same source', '正在重试'),
    ('Retrying same source with direct connection', '通过直连重试'),
    ('Retrying same source with configured proxy', '通过代理重试'),
    ('Resume unavailable; checking another source', '正在尝试其他下载源'),
    ('Paused; existing data kept', '已暂停，下载进度已保留'),
    ('Restart explicitly allowed', '重新下载此文件'),
    ('Restarting this file; incompatible fragments retained on disk', '正在重新下载文件'),
    ('Cannot resume this format; enable restart in Setup', '此文件无法续传'),
    ('Download response too large', '下载数据异常'), ('switching source', '正在切换下载源'),
    ('Download memory budget reached', '正在调整下载方式'), ('switching to streaming', '继续下载'),
    ('Download source failed', '下载源暂不可用'), ('trying another source', '正在尝试其他下载源'),
    ('Download counter mismatch', '下载数据异常'),
    ('setup', '安装'), ('initialize', '初始化'), ('launch', '启动'),
    ('Hugging Face · Video', 'Hugging Face · 视频'), ('Hugging Face · Audio', 'Hugging Face · 音频'),
])
ZH.update(NAMES.values())
ZH.update([
    ('Completed ', '已完成 '), ('Verifying ', '正在校验'), ('Assembling ', '正在合并'),
    ('Copying ', '正在复制'), ('Model files', '模型文件'),
    ('Packages resolving', '正在检查组件'), ('Packages installing', '正在安装组件'), ('Packages ready', '组件已就绪'),
    ('Environment creating', '正在创建运行环境'), ('Base packages installing', '正在安装基础组件'),
    ('Python ready', '运行环境已就绪'), ('Python downloading', '正在下载运行环境'),
    ('GPU acceleration building', '正在准备显卡加速'),
    ('Runtime libraries verifying', '正在校验运行组件'), ('Runtime libraries importing', '正在加载运行组件'),
    ('Encoder configuring', '正在准备提示词模型'), ('Encoder importing', '正在加载提示词模型'),
    ('Encoder ready', '提示词模型已就绪'),
    ('GPU information reading', '正在读取显卡信息'), ('GPU tests running', '正在检查显卡'),
    ('GPU tests finished', '显卡检查已完成'),
    ('Packages preparing', '正在准备组件'), ('Packages removing', '正在移除旧组件'),
    ('Model files verifying', '正在校验模型文件'), ('Model files preparing', '正在准备模型文件'),
    ('Waiting for the video to finish', '等待视频生成完成'),
    ('Model files assembling', '正在合并模型文件'),
    ('Package files', '离线包文件'), ('Connecting to download server', '正在连接下载服务器'),
    ('Runtime components', '运行组件'), ('video model', '视频模型'), ('video decoder', '视频解码组件'),
    ('model files', '模型文件'), ('runtime components', '运行组件'),
    ('Uses models already on this computer; original files stay in place', '使用电脑上已有的模型，不移动原文件'),
])
# Card lines for steps that only report counts (the terminal keeps the counts).
ZH.update([('Downloading components', '正在下载组件'), ('Preparing components', '正在准备组件'),
           ('Downloading runtime packages', '正在下载运行组件'), ('Finding existing models', '正在查找已有模型')])


def size_text(value, decimal_sizes=False):
    if decimal_sizes:
        for unit, scale, digits in (('TB', 1e12, 2), ('GB', 1e9, 2), ('MB', 1e6, 1)):
            if value >= scale:
                return ('%.*f' % (digits, value / scale)).rstrip('0').rstrip('.') + ' ' + unit
        return '%d KB' % round(value / 1e3)
    return '%.1f GiB' % (value / 2**30) if value >= 2**30 else '%d MiB' % (value // 2**20)


class Phrase(str):
    """Text shown in one interface language that keeps the others, so a message already on screen can follow a language
    switch. Equal to, and used as, the shown text. language is a tag ('en', 'zh-Hans', a language file's) or, as before,
    True for Simplified Chinese and False for English. Another language is built from make with the file's entries."""

    def __new__(cls, en, zh, language, make=None):
        from .i18n import code_language, tr
        tag = 'zh-Hans' if language is True else 'en' if language in (False, None) else code_language(language)
        shown = zh if tag == 'zh-Hans' else en if tag == 'en' or make is None else \
            make(lambda e, z, values=None: tr(e, z, tag, values))
        text = super().__new__(cls, shown)
        text.en, text.zh, text.make = en, zh, make
        return text

    @classmethod
    def build(cls, make, language):
        """make(t) builds the text with t(en, zh) or t(en, zh, values); it is built once per language."""
        from .i18n import fill
        return cls(make(lambda en, zh, values=None: fill(en, values) if values else en),
                   make(lambda en, zh, values=None: fill(zh, values) if values else zh), language, make)

    def follow(self, language):
        return Phrase(self.en, self.zh, language, self.make)


def follow_language(value, language):
    """The value in the interface language now chosen; text that kept no other language is unchanged."""
    return value.follow(language) if isinstance(value, Phrase) else value


def source_name(value, zh=False):
    return SOURCES.get(value, (value, value))[bool(zh)]


# Pairs, not a dict of them: scripts/i18n_extract.py reads a text beside its Chinese, so the other languages get these too.
LAN_ERRORS = dict((
    ('Enter localhost or an IP address of this computer, for example http://127.0.0.1:8188.', '请输入 localhost 或本机的 IP 地址，例如 http://127.0.0.1:8188。'),
    ('This address does not belong to this computer. Enter one of its IP addresses or 0.0.0.0.', '这个地址不属于本机。请填写本机的 IP 地址或 0.0.0.0。'),
    ('This port and the next ones are in use or reserved by the system. Set a different local server address.', '这个端口和后面的端口都已被占用或被系统保留，请换一个本机服务地址。'),
    ('The ports for LAN access and the ports after them are in use or reserved by the system. Close the programs using these ports, then turn it on again.', '局域网访问要用的端口和后面的端口都已被占用或被系统保留，请关闭占用这些端口的程序后再开启。'),
    ('This port is in use by another application. Set a different local server address.', '这个端口已被其他程序占用，请换一个本机服务地址。'),
    # What older versions raised; a message kept from one of them is still shown in Chinese.
    ('This port and the next ones are in use or reserved by the system. Set a different local address.', '这个端口和后面的端口都已被占用或被系统保留，请换一个本机服务地址。'),
    ('The ports for LAN access are in use or reserved by the system. Choose another port.', '局域网访问要用的端口和后面的端口都已被占用或被系统保留，请关闭占用这些端口的程序后再开启。'),
    ('This port is in use by another application. Set a different local address.', '这个端口已被其他程序占用，请换一个本机服务地址。'),
    ('A generation is running. Change the address after it finishes.', '正在生成，完成后可修改地址。'),
    ('The FreeVideo already running does not use this address. After its jobs finish, close it and connect again.', '已在运行的 FreeVideo 没有使用这个地址。请在任务完成后将它关闭，再重新连接。'),
    ('The FreeVideo already running is open to the network directly. After its jobs finish, restart it on 127.0.0.1, then turn on LAN access.', '已在运行的 FreeVideo 正在直接对局域网开放。请在任务完成后改用 127.0.0.1 重新启动它，再开启局域网访问。'),
    ('LAN access startup canceled', '已取消开启局域网访问。'),
    # As the launcher shows it in English (lan_error).
    ('Generation is running; the address can be changed when it finishes.', '正在生成，完成后可修改地址。'),
))


def lan_error(value, zh=False):
    value = str(value)
    translations = LAN_ERRORS if zh else {
        'A generation is running. Change the address after it finishes.': 'Generation is running; the address can be changed when it finishes.',
    }
    for english, chinese in translations.items():
        value = value.replace(english, chinese)
    return value


MODEL_FILE = re.compile(r'[\w.+-]+\.(?:safetensors|gguf|bin|pth?|ckpt|onnx|json|txt|model)', re.I)
# A whole path to a model file, with a folder the user chose and any characters in its names.
MODEL_PATH = re.compile(r'(?:[A-Za-z]:)?[\\/][^·]*[\\/][^\\/·]+\.(?:safetensors|gguf|bin|pth?|ckpt|onnx)', re.I)
# One downloaded package or archive: MinGit-2.55.0.5.zip, a wheel with a local version, uv.zip.
PACKAGE_FILE = re.compile(r'[\w.+-]+\.(?:zip|whl|tar\.gz|tgz|tar\.xz|7z|exe|msi)', re.I)
SHARD_FILE = re.compile(r'diffusion_pytorch_model-\d+-of-(\d+)\.safetensors')
# Components are named, never their file or package names.
FILE_GROUPS = {14: 'video model', 3: 'video decoder'}


def file_group(name):
    """The group a model file belongs to, in lower case for use inside a sentence."""
    name = re.sub(r' · shard \d+ / \d+$', '', name)
    name = name.replace('\\', '/').rsplit('/', 1)[-1]
    shard = SHARD_FILE.fullmatch(name)
    if shard:
        return FILE_GROUPS.get(int(shard[1]), 'model files')
    if MODEL_FILE.fullmatch(name):
        return 'model files'
    if PACKAGE_FILE.fullmatch(name):
        return 'runtime components'
    return re.sub(r' · shard \d+ / \d+$', '', name)


def names_a_file(rest):
    """Whether what follows a verb is one file or group name; a sentence or a count such as "3 / 2" is not."""
    rest = re.sub(r' · shard \d+ / \d+$', '', rest)
    return bool(rest) and ' · ' not in rest and ' / ' not in rest and not rest.startswith('/')


def without_names(value):
    """Lines the launcher shows, without file or package names; known sentences and states stay as they are."""
    if value in ZH or value in SOURCES:
        return value
    match = re.fullmatch(r'Connecting to [^·]+(?: · .*)?', value)
    if match:
        return 'Connecting to download server'
    for prefix in ('Verified ', 'Verify ', 'Download ', 'Assemble downloaded parts · '):
        if value.startswith(prefix) and names_a_file(value[len(prefix):]):
            group = file_group(value[len(prefix):])
            if group[:1].isupper() and group.split(' ')[0].lower() in ('video', 'audio', 'text', 'model'):
                group = group[:1].lower() + group[1:]
            return prefix.split(' · ')[0].rstrip() + ('' if prefix.startswith('Assemble') else ' ' + group)
    if ' · ' in value:
        return ' · '.join('Model files' if MODEL_FILE.fullmatch(part) else
                          'Runtime components' if PACKAGE_FILE.fullmatch(part) else part for part in value.split(' · '))
    if MODEL_FILE.fullmatch(value) or MODEL_PATH.fullmatch(value):
        return 'Model files'
    if PACKAGE_FILE.fullmatch(value):
        return 'Runtime components'
    if re.fullmatch(r'[a-z0-9][a-z0-9_.]*[-_.][a-z0-9_.-]*', value) and re.search(r'[a-z]', value):
        return 'Runtime components'
    return value


# Counters in these English progress parts are dropped; the line says what is happening.
EN_PLAIN = {r'\d+ files / folders scanned': 'Finding files', r'shard \d+ / \d+': 'Downloading',
            r'retry \d+ in \d+s': 'Retrying download'}


# Progress text the engine sends in English: a beginning followed by more text, and whole lines with values. The Chinese is
# the code's own; another language's file holds the same English (the pattern itself for a line with values, its
# replacement written with \\1, \\2) and its own text.
# Stage names the engine reports in Chinese, with their English: written (English, Chinese) so the language files collect
# them like every other pair.
CHINESE_STAGES = (('Checking offline packages', '检查离线包'), ('Checking packages', '检查配套包'), ('Downloading models', '下载模型'),
                  # What an offline package holds, while it is imported (offline_packages.import_title).
                  ('Importing the video model', '正在导入视频模型'), ('Importing the prompt model', '正在导入提示词模型'),
                  ('Importing the video & audio decoder', '正在导入视频与音频解码器'), ('Importing sampling caches', '正在导入采样缓存'),
                  ('Importing image generation models', '正在导入图像生成模型'), ('Importing runtime components', '正在导入运行组件'),
                  ('Importing the offline package', '正在导入离线包'))
ZH_PREFIXES = (
    MODEL_REPAIR_PROGRESS,
        ('Switched current download to ', '已切换至 '), ('Connecting to ', '正在连接'),
        ('Assemble downloaded parts', '合并已下载文件'), ('Reuse verified FP8 ', '使用已有模型文件 '),
        ('Prepare FP8 ', '准备模型文件 '), ('Verified ', '已校验'), ('Verify ', '正在校验'),
        ('Download ', '正在下载'), ('Prepare ', '准备 '), ('Source: ', '下载源：'), ('Log: ', '日志：'),
)
ZH_PATTERNS = (
        (r'Downloading packages · about (.+) across (\d+) files', r'下载组件 · 约 \1，共 \2 个文件'),
        (r'about (.+) across (\d+) files', r'约 \1，共 \2 个文件'),
        (r'This is the first installation of the native runtime for this computer, so the runtime components are downloaded '
         r'again \(about (.+)\)\.', r'首次安装适用于这台电脑的原生运行环境，需要重新下载运行组件（约 \1）。'),
        (r'This is the first installation of the native runtime for this computer, so the runtime components are downloaded '
         r'again\.', '首次安装适用于这台电脑的原生运行环境，需要重新下载运行组件。'),
        (r'(\d+) files / folders scanned', '正在查找文件'),
        (r'Testing download sources (\d+ / \d+)', r'正在测试下载源 \1'),
        (r'(\d+ / \d+) files', r'\1 个文件'), (r'shard (\d+ / \d+)', '正在下载'),
        (r'([\d.]+ MiB) retained', r'已保留 \1'), (r'([\d.]+ GiB) released', r'已释放 \1'),
        (r'([\d.]+ MiB) downloaded', r'已下载 \1'),
        (r'Resuming ([\d.]+ MiB) retained', r'继续下载，已保留 \1'),
        (r'retry (\d+) in (\d+)s', '正在重试下载'),
        (r'Receiving objects:.*', '正在下载组件'), (r'Resolving deltas:.*', '正在整理组件'),
        (r'Updating files:.*', '正在准备文件'),
)


def log_name(name, zh=False):
    """The name of a log in the terminal's list: the running FreeVideo's own is kept as 'comfy' (its file and folder were
    named so when it ran inside ComfyUI), the others are named as their stage."""
    return 'FreeVideo' if name == 'comfy' else display(name, zh)


def display(value, zh=False):
    """Engine progress text as the interface shows it. `zh` is True or False (Simplified Chinese or English) or an interface
    language tag; a language with a file takes its entries, and plain English where the file has none."""
    language = 'zh-Hans' if zh is True else 'en' if not zh else code_language(zh)
    if language not in ('en', 'zh-Hans'):
        return display_from(without_names(clean(value)), catalog(language))
    zh = language == 'zh-Hans'
    value = without_names(clean(value))
    if not zh:
        if ' · ' in value:
            return ' · '.join(display(part) for part in value.split(' · '))
        for prefix, translated in (
            ('Reuse verified FP8 ', 'Use existing model files '),
            ('Prepare FP8 ', 'Prepare model files '),
        ):
            if value.startswith(prefix):
                return translated + display(value[len(prefix):])
        # English names for stages whose internal names describe how they run, not what they do.
        value = {**{zh: en for en, zh in CHINESE_STAGES},
                'Prepare Python': 'Prepare environment',
                'Install Python': 'Install environment',
                'Download PyTorch + CUDA': 'Download runtime components',
                'Use existing Python': 'Use existing environment',
                'Install PyTorch + CUDA': 'Install runtime components',
                'Check text encoder': 'Check prompt model',
                'Check build tools': 'Check installation tools',
                'Build SageAttention 2': 'Prepare GPU acceleration',
                'Install SageAttention 2': 'Install GPU acceleration',
                'Loading nodes and the web interface': 'Loading the interface',
                'Download and prepare the private Python runtime': 'Prepare environment',
                'Check the Python already prepared by the launcher': 'Check existing environment',
                'Connect the encoder to FreeVideo': 'Prepare the prompt model',
                'Verify that the text encoding library loads': 'Check prompt model',
                'Download and verify the video model and text encoder': 'Download and check models',
                'Verify prepared weights and apply your storage choice': 'Check model files',
                'Compile acceleration for your GPU': 'Prepare GPU acceleration',
                'the first build takes longer': 'the first setup takes longer',
                'Verify CUDA and the Windows runtime libraries': 'Check runtime components',
                'Dependencies resolved': 'Component checks complete',
                'Read and convert source weights': 'Preparing the model',
                'text encoder': 'prompt model',
                'Text encoder': 'Prompt model',
                'Restarting this file; incompatible fragments retained on disk': 'Downloading the file again',
                'Restart explicitly allowed': 'Downloading this file again',
                'Cannot resume this format; enable restart in Setup': 'This file cannot be resumed',
                'Python ready': 'Environment ready',
                'setup': 'Installation',
                'Python downloading': 'Downloading the environment',
                'Encoder configuring': 'Preparing the prompt model',
                'Encoder importing': 'Loading the prompt model',
                'Encoder ready': 'Prompt model ready',
                'Install components in parallel': 'Install components and models',
                'Install with space saver': 'Install components and models (space saver)',
                'Optimize model storage': 'Prepare models',
                # The internal step names keep ComfyUI; what the user reads says what the step does, short enough for a
                # 400-pixel window on Windows, where the longer names did not fit.
                'Prepare ComfyUI': 'Prepare runtime',
                'Prepare ComfyUI environment': 'Prepare runtime',
                'Create ComfyUI Python environment': 'Create runtime',
                'Prepare ComfyUI GPU packages': 'Prepare GPU packages',
                'Install ComfyUI packages': 'Install packages',
                'Check ComfyUI dependencies': 'Check runtime',
                'Finish ComfyUI setup': 'Finish runtime setup',
                'ComfyUI ready': 'Runtime ready'}.get(value, value)
        for prefix in ('Download ', 'Prepare '):
            if value.startswith(prefix):
                return prefix + display(value[len(prefix):])
        return ' · '.join(EN_PLAIN.get(next((p for p in EN_PLAIN if re.fullmatch(p, part)), None), part)
                          for part in value.split(' · '))
    if value in ZH:
        return ZH[value]
    if value in SOURCES:
        return source_name(value, True)
    if ' · ' in value:
        return ' · '.join(display(part, True) for part in value.split(' · '))
    for prefix, translated in ZH_PREFIXES:
        if value.startswith(prefix):
            return translated + display(value[len(prefix):], True)
    for pattern, translated in ZH_PATTERNS:
        if re.fullmatch(pattern, value):
            return re.sub(pattern, translated, value)
    return value


def display_from(value, entries):
    """display() for a language with a file: the same steps as the Chinese, each looked up in the file's entries (the
    English with its Chinese first, for an English with more than one meaning, then the English alone)."""
    def own(en, zh):
        for key in (en + KEY_SEPARATOR + zh, en):
            if isinstance(entries.get(key), str):
                return entries[key]
        return None

    text = own(value, ZH[value]) if value in ZH else entries.get(value)
    if text is not None:
        return text
    if value in SOURCES:
        return lookup(entries, *SOURCES[value])
    if ' · ' in value:
        return ' · '.join(display_from(part, entries) for part in value.split(' · '))
    for prefix, zh in ZH_PREFIXES:
        if value.startswith(prefix) and own(prefix, zh) is not None:
            return own(prefix, zh) + display_from(value[len(prefix):], entries)
    for pattern, zh in ZH_PATTERNS:
        sentence = own(pattern, zh)
        match = re.fullmatch(pattern, value) if sentence is not None else None
        if match:
            # \1, \2 in the file's sentence take the values; any other backslash is text, never an error.
            return re.sub(r'\\([1-9])', lambda ref: match.group(int(ref.group(1))) or '', sentence)
    plain = display(value)
    if isinstance(entries.get(plain), str):
        return entries[plain]
    # A file whose fallback is zh-Hans (Traditional Chinese) shows what it does not hold as the code's Simplified Chinese in
    # its own characters, as i18n.lookup does; any other file shows the plain English.
    meta = entries.get('_meta') if isinstance(entries, dict) else None
    if isinstance(meta, dict) and meta.get('fallback') == 'zh-Hans':
        return from_simplified(entries, display(value, True))
    return plain


def progress_view(event, zh=False):
    return {key: display(value, zh) if key in ('label', 'detail', 'name') else value
            for key, value in event.items()}
