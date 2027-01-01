"""Licences the user accepts before an installation or an offline first start.

The consent keeps one "View licenses" link; it opens a list of these rows.
A row names the component and its licence in English and Chinese and links
to the licence. A text file on this computer comes first, so the licence
reads without a connection; a web page otherwise.
"""
from pathlib import Path

from .long_paths import io_path, resolved, plain

HERE = Path(plain(resolved(__file__))).parent
# The full texts of what the Windows runtime package carries, shipped with every launcher, so
# a runtime package built before them still opens them without a connection.
TEXTS = HERE / 'licenses/runtime'
NOTICES = 'THIRD_PARTY_NOTICES.txt'
# Where and how a model may be used, below its row in the list the user opens.
MODEL_TERMS = ('The MiniMax H3 Community License Agreement grants rights only outside the European Union, the United Kingdom, '
               'the Republic of Korea and the United States, and restricts how the model and its outputs may be used '
               '(for example, content posted publicly must be disclosed as AI-generated, and outputs may not be used to improve other '
               'AI models). See the agreement and its Exhibit A.',
               'MiniMax H3 社区许可协议只授权在欧盟、英国、韩国和美国以外的地区使用，并对模型及其生成内容的用途有限制'
               '（例如公开发布生成的内容时须标明由 AI 生成，生成的内容不得用于改进其他 AI 模型），详见协议原文及附件 A。')
QWEN_IMAGE_TERMS = ('For research and evaluation only; commercial use needs a separate license', '仅限研究和评估使用，商用须另行取得许可')
H3_IMAGE_TERMS = ('The MiniMax-H3-Image Community License Agreement grants rights only outside the European Union, the United Kingdom, '
                  'the Republic of Korea and the United States, and restricts how the model and its outputs may be used (for example, '
                  'content posted publicly must be disclosed as AI-generated, and outputs may not be used to improve other AI models). '
                  'See the agreement and its Exhibit A.',
                  'MiniMax-H3-Image 社区许可协议只授权在欧盟、英国、韩国和美国以外的地区使用，并对模型及其生成内容的用途有限制'
                  '（例如公开发布生成的内容时须标明由 AI 生成，生成的内容不得用于改进其他 AI 模型），详见协议原文及附件 A。')
MODEL_URL = 'https://huggingface.co/OpenVDN/vdn-minimax-h3-edge/blob/main/LICENSE'
MODEL_TITLE = 'MiniMax H3 COMMUNITY LICENSE AGREEMENT'


def row(key, name, licence, link, text=None, terms=None):
    """One licence: name, licence and terms are (English, Chinese); text names its full text in TEXTS."""
    return dict(key=key, name=name, license=licence, link=str(link), text=text, terms=terms)


MH3 = ('MiniMax H3 Community License Agreement', 'MiniMax H3 社区许可协议')
MODEL = row('model', ('MiniMax H3 model', 'MiniMax H3 模型'), MH3, MODEL_URL, terms=MODEL_TERMS)
ENCODER = row('encoder', ('H3 text encoder', 'H3 文本编码器'),
              ('MiniMax H3 Community License Agreement, with the Qwen3-VL Apache License 2.0 notice',
               'MiniMax H3 社区许可协议，附 Qwen3-VL 的 Apache 2.0 声明'),
              'https://huggingface.co/t8star/Vdn-Minimax-H3-Comfy/blob/main/LICENSE')
QWEN_IMAGE_URL = 'https://huggingface.co/Qwen/Qwen-Image-2.1/blob/main/LICENSE'
QWEN_IMAGE = row('qwen-image', ('Qwen-Image 2.1 models', 'Qwen-Image 2.1 模型'),
                 ('Qwen Research License Agreement', 'Qwen 研究许可协议'), QWEN_IMAGE_URL, terms=QWEN_IMAGE_TERMS)
DEPTH = row('depth-reference', ('Depth Anything V2 Small code and weights', 'Depth Anything V2 Small 代码和权重'),
            ('Apache License 2.0', 'Apache 许可证 2.0'),
            'https://github.com/DepthAnything/Depth-Anything-V2/blob/a561b849ebae10a6f5ef49e26c83cbbcd36c71bf/LICENSE')


UPSCALE = row('frame-upscale', ('Real-ESRGAN realesr-general-x4v3 code and weights', 'Real-ESRGAN realesr-general-x4v3 代码和权重'),
              ('BSD 3-Clause License', 'BSD 三条款许可证'),
              'https://github.com/xinntao/Real-ESRGAN/blob/685d429c81888252bdb10f56c7754baededc3823/LICENSE')
RIFE = row('frame-interpolation', ('RIFE frame interpolation code and weights', 'RIFE 补帧代码和权重'),
           ('MIT License', 'MIT 许可证'),
           'https://github.com/hzwer/Practical-RIFE/blob/bbfd2ea90910789a860ea3e2b32a240cd577b75e/LICENSE')


MAGI = row('magi-2', ('MAGI-2 model and program', 'MAGI-2 模型和程序'),
           ('MAGI Model Community License Agreement', 'MAGI 模型社区许可协议'),
           'https://github.com/SandAI-org/MAGI-2/blob/bb7cae9e853ea0e598c585470ec6cc4bbeffaffe/LICENSE')


H3_IMAGE = row('h3-image', ('MiniMax H3 Image', 'MiniMax H3 Image'),
               ('MiniMax-H3-Image Community License Agreement', 'MiniMax-H3-Image 社区许可协议'),
               'https://huggingface.co/MiniMaxAI/MiniMax-H3-Image/blob/main/LICENSE', terms=H3_IMAGE_TERMS)
APACHE, APACHE_URL = DEPTH['license'], 'https://www.apache.org/licenses/LICENSE-2.0'
PROMPT = row('prompt', ('Prompt enhancer model', '提示词增强模型'), APACHE, APACHE_URL)
# The models of the launcher's Models page, by their keys there: the model's own licence first, then those of what it reads and draws
# with, each with the name of its text in HERE/licenses where FreeVideo ships one.
MODELS = {
    'video': ((MODEL, 'MiniMax-H3-Community-License-Agreement.txt'), (ENCODER, None)),
    'video:magi-2': ((MAGI, 'MAGI-Model-Community-License-Agreement.txt'),
                     *((row('magi-2-%d' % at, (name, name), APACHE, APACHE_URL), None) for at, name in enumerate(('Qwen3.5 27B', 'Wan 2.2 VAE', 'EAR-VAE')))),
    'qwen': ((QWEN_IMAGE, 'Qwen-Research-License.txt'),),
    'h3': ((H3_IMAGE, None),),
    'prompt': ((PROMPT, 'Qwen3-VL-Apache-2.0.txt'),),
}


def of_model(key):
    """The rows of one model of the Models page, each opening its text on this computer where there is one."""
    return [local(value, HERE / 'licenses' / name) if name else value for value, name in MODELS.get(key, ())]


def magi_license():
    return local(MAGI, HERE / 'licenses/MAGI-Model-Community-License-Agreement.txt')


def depth_license():
    return local(DEPTH, HERE / 'licenses/Depth-Anything-V2-Apache-2.0.txt')


def upscale_license():
    return local(UPSCALE, HERE / 'licenses/Real-ESRGAN-BSD-3-Clause.txt')


def rife_license():
    return local(RIFE, HERE / 'licenses/Practical-RIFE-MIT.txt')
# Libraries a runtime may carry, found by file name: versioned Windows names and Linux
# lib*.so.* alike. A CUDA build of Torch counts for CUDA, so a runtime whose CUDA files
# are named otherwise still lists it.
RUNTIME = (
    (row('cuda', ('NVIDIA CUDA', 'NVIDIA CUDA'),
         ('NVIDIA CUDA Toolkit End User License Agreement', 'NVIDIA CUDA 工具包最终用户许可协议'),
         'https://docs.nvidia.com/cuda/eula/index.html', text='NVIDIA-CUDA-EULA.txt'),
     ('cudart', 'cublas', 'cufft', 'curand', 'cusolver', 'cusparse', 'nvrtc', 'nvjitlink', 'cupti', 'nvtoolsext',
      'nvperf', 'ptxas', 'cuda.lib', 'torch_cuda', 'c10_cuda')),
    (row('cudnn', ('NVIDIA cuDNN', 'NVIDIA cuDNN'),
         ('NVIDIA cuDNN Software License Agreement', 'NVIDIA cuDNN 软件许可协议'),
         'https://docs.nvidia.com/deeplearning/cudnn/latest/reference/eula.html', text='NVIDIA-cuDNN-SLA.txt'), ('cudnn',)),
    # Intel's page lists several licences; the row names the one that applies.
    (row('intel', ('Intel OpenMP', 'Intel OpenMP'),
         ('Intel End User License Agreement for Developer Tools', '英特尔开发者工具最终用户许可协议'),
         'https://www.intel.com/content/www/us/en/developer/articles/license/end-user-license-agreement.html',
         text='Intel-EULA-Developer-Tools.txt'), ('libiomp5', 'libiompstubs5')),
    (row('rocm', ('AMD ROCm', 'AMD ROCm'), ('ROCm component licenses', 'ROCm 各组件许可'),
         'https://rocm.docs.amd.com/en/latest/about/license.html'), ('amdhip64', 'rocblas', 'hipblas', 'miopen')),
)


def library_names(paths):
    """Library file names from paths, lower case and without a leading 'lib' (Intel's keep it)."""
    names = set()
    for path in paths:
        name = str(path).replace('\\', '/').rsplit('/', 1)[-1].lower()
        if name.endswith(('.dll', '.exe', '.lib', '.dylib', '.so')) or '.so.' in name or '.' not in name:
            names.add(name[3:] if name.startswith('lib') and not name.startswith('libiomp') else name)
    return names


def file_exists(path):
    """Whether path is a file; False also when it cannot be looked at (a folder the user may not open)."""
    try:
        return io_path(path).is_file()
    except OSError:
        return False


def local(value, *paths, title=None):
    """The row opening the first of these files that exists (and starts with title), or as it was."""
    def fits(path):
        if not file_exists(path):
            return False
        if title is None:
            return True
        try:
            with io_path(path).open('rb') as file:
                return file.read(256).decode('utf-8', 'replace').lstrip('﻿ \r\n').startswith(title)
        except OSError:
            return False
    path = next((Path(p) for p in paths if p and fits(Path(p))), None)
    return dict(value, link=plain(path)) if path else value


def text(value):
    """The row opening its full text on this computer when FreeVideo ships one."""
    return local(value, TEXTS / value['text']) if value['text'] else value


def bundle(root, value):
    """What an offline runtime asks the user to accept: its models, libraries and notices.

    Read from the package's file list, so a runtime without NVIDIA's or Intel's
    libraries does not ask the user to accept their terms.
    """
    root = Path(root)
    names = library_names(entry['path'] for entry in value['files'])
    # A model folder may hold another LICENSE (a LoRA's, say): only the agreement itself opens.
    # The text encoder is under the same agreement, Qwen3-VL's notice at its end.
    model = local(MODEL, root / 'models/edge/LICENSE', root / value.get('model_root', 'models/base') / 'LICENSE', title=MODEL_TITLE)
    rows = [model, dict(ENCODER, link=model['link']) if is_file(model['link']) else ENCODER,
            *(text(licence) for licence, prefixes in RUNTIME if any(name.startswith(prefixes) for name in names))]
    if any(licence['text'] for licence in rows[2:]) and file_exists(TEXTS / NOTICES):
        # The rest of what the Windows runtime carries (Triton's tools, TinyCC) and where its source is.
        rows.append(row('notices', ('Third-party notices', '第三方组件说明'),
                        ('Copyrights and licenses of the other components', '其余组件的版权和许可'), TEXTS / NOTICES))
    if any('depth_anything_v2/' in entry['path'].replace('\\', '/')
           or entry['path'].endswith('depth_anything_v2_vits.pth') for entry in value['files']):
        rows.append(depth_license())
    if any(entry['path'].replace('\\', '/').endswith('freevideo_engine/frame_upscale.py')
           or entry['path'].endswith('realesr-general-x4v3.pth') for entry in value['files']):
        rows.append(upscale_license())
    if any('freevideo_engine/rife/' in entry['path'].replace('\\', '/')
           or entry['path'].endswith('rife_v4.25.safetensors') for entry in value['files']):
        rows.append(rife_license())
    return rows


def named(url):
    """A row for a licence link from an installation plan; one not listed here shows its site."""
    from urllib.parse import urlsplit
    if url.startswith('https://huggingface.co/depth-anything/Depth-Anything-V2-Small/'):
        return depth_license()
    prefixes = ((MODEL, 'https://huggingface.co/OpenVDN/'), (ENCODER, 'https://huggingface.co/t8star/'),
                (QWEN_IMAGE, 'https://huggingface.co/Qwen/Qwen-Image-2.1/'),
                *((value, value['link'].rsplit('/', 1)[0] + '/') for value, _ in RUNTIME))
    known = next((value for value, prefix in prefixes if url.startswith(prefix)), None)
    if known:
        value = dict(known, link=url)
        # The Qwen agreement opens from the copy FreeVideo ships; its publisher's page only when that is gone.
        return local(value, HERE / 'licenses/Qwen-Research-License.txt') if known is QWEN_IMAGE else value
    site = urlsplit(url).hostname or url
    return row('link', (site, site), (url, url), url)


# What the acceleration LoRAs' pages call their licences: its name here and its text, which every launcher has.
KNOWN = {'minimax-h3-community-license-agreement': (MH3, 'MiniMax-H3-Community-License-Agreement.txt'),
         'apache-2.0': (DEPTH['license'], 'Qwen3-VL-Apache-2.0.txt')}


def makers(rows):
    """One paragraph for each maker of the acceleration LoRAs, from rows of schemes/loras.json: {name, ids, origins: [repository
    and version], licenses: [(English, Chinese)], url}. A licence that is not known here keeps the name its page gives it.
    A LoRA made from a model is under the model's licence as well."""
    found = {}
    for value in rows:
        source = value.get('source') or value.get('maker')
        if not source:
            continue
        said = source['license']
        names = [name for name in (said.get('name'), (said.get('base') or {}).get('name')) if name]
        text = HERE / 'licenses' / KNOWN[names[0]][1] if names and names[0] in KNOWN else None
        one = found.setdefault(value['name'], dict(name=value['name'], ids=[], origins=[], licenses=[],
                                                   url=plain(text) if text and file_exists(text) else said['url']))
        one['ids'].append(value['id'])
        for kept, new in ((one['origins'], ['%s · %s' % (source['repo'], source['revision'][:8])]),
                          (one['licenses'], [list(KNOWN[name][0]) if name in KNOWN else [name, name] for name in names])):
            kept.extend(each for each in new if each not in kept)
    return list(found.values())


def is_file(link):
    return not str(link).startswith(('https://', 'http://'))
