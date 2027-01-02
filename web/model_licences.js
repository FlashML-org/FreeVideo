// What each model is licensed under, and what comes with it, for the page's list of the licenses. Written by scripts/page_models.py
// from freevideo_engine/model_sheets: change a model's sheet and run that. A text is the same in every language, or {en, zh}.
export const MODEL_LICENCES = {
    "h3": [
        {
            of: {"en": "MiniMax H3 model", "zh": "MiniMax H3 模型"},
            name: {"en": "MiniMax H3 Community License Agreement", "zh": "MiniMax H3 社区许可协议"},
            note: {"en": "The MiniMax H3 Community License Agreement grants rights only outside the European Union, the United Kingdom, the Republic of Korea and the United States, and restricts how the model and its outputs may be used (for example, content posted publicly must be disclosed as AI-generated, and outputs may not be used to improve other AI models). See the agreement and its Exhibit A.", "zh": "MiniMax H3 社区许可协议只授权在欧盟、英国、韩国和美国以外的地区使用，并对模型及其生成内容的用途有限制（例如公开发布生成的内容时须标明由 AI 生成，生成的内容不得用于改进其他 AI 模型），详见协议原文及附件 A。"},
            url: "https://huggingface.co/OpenVDN/vdn-minimax-h3-edge/blob/main/LICENSE",
        },
        {
            of: {"en": "H3 text encoder", "zh": "H3 文本编码器"},
            name: {"en": "MiniMax H3 Community License Agreement, with the Qwen3-VL Apache License 2.0 notice", "zh": "MiniMax H3 社区许可协议，附 Qwen3-VL 的 Apache 2.0 声明"},
            note: null,
            url: "https://huggingface.co/t8star/Vdn-Minimax-H3-Comfy/blob/main/LICENSE",
        },
        {
            of: "NVIDIA CUDA",
            name: {"en": "NVIDIA CUDA Toolkit End User License Agreement", "zh": "NVIDIA CUDA 工具包最终用户许可协议"},
            note: null,
            url: "https://docs.nvidia.com/cuda/eula/index.html",
        },
    ],
    "magi-2": [
        {
            of: "MAGI-2",
            name: {"en": "MAGI Model Community License Agreement", "zh": "MAGI 模型社区许可协议"},
            note: null,
            url: "https://github.com/SandAI-org/MAGI-2/blob/bb7cae9e853ea0e598c585470ec6cc4bbeffaffe/LICENSE",
        },
        {
            of: "Qwen3.5 27B",
            name: "Apache 2.0",
            note: null,
            url: "https://www.apache.org/licenses/LICENSE-2.0",
        },
        {
            of: "Wan 2.2 VAE",
            name: "Apache 2.0",
            note: null,
            url: "https://www.apache.org/licenses/LICENSE-2.0",
        },
        {
            of: "EAR-VAE",
            name: "Apache 2.0",
            note: null,
            url: "https://www.apache.org/licenses/LICENSE-2.0",
        },
    ],
    "minimax-h3-image": [
        {
            of: "MiniMax H3 Image",
            name: {"en": "MiniMax-H3-Image Community License Agreement", "zh": "MiniMax-H3-Image 社区许可协议"},
            note: {"en": "The MiniMax-H3-Image Community License Agreement grants rights only outside the European Union, the United Kingdom, the Republic of Korea and the United States, and restricts how the model and its outputs may be used (for example, content posted publicly must be disclosed as AI-generated, and outputs may not be used to improve other AI models). See the agreement and its Exhibit A.", "zh": "MiniMax-H3-Image 社区许可协议只授权在欧盟、英国、韩国和美国以外的地区使用，并对模型及其生成内容的用途有限制（例如公开发布生成的内容时须标明由 AI 生成，生成的内容不得用于改进其他 AI 模型），详见协议原文及附件 A。"},
            url: "https://huggingface.co/MiniMaxAI/MiniMax-H3-Image/blob/main/LICENSE",
        },
    ],
    "moss-image-sft": [
        {
            of: "MOSS-Image",
            name: "Apache 2.0",
            note: null,
            url: "https://huggingface.co/OpenMOSS-Team/MOSS-Image-SFT/blob/main/LICENSE",
        },
    ],
    "qwen-image-2.1-turbo": [
        {
            of: "Qwen-Image 2.1",
            name: {"en": "Qwen Research License Agreement", "zh": "Qwen 研究许可协议"},
            note: {"en": "For research and evaluation only; commercial use needs a separate license", "zh": "仅限研究和评估使用，商用须另行取得许可"},
            url: "https://huggingface.co/Qwen/Qwen-Image-2.1/blob/main/LICENSE",
        },
    ],
};
