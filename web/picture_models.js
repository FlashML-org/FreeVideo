// The picture models as the page shows them, in its order. Written by scripts/page_models.py from
// freevideo_engine/model_sheets: change a model's sheet and run that. Sizes are pixels (width times height); a 0 or null says
// there is no such limit, name or line.
export const PICTURE_MODELS = [
    {
        id: "minimax-h3-image",
        name: "MiniMax H3 Image",
        short: "H3 Image",
        use: {"en": "Large, detailed images, up to 16 references", "zh": "大尺寸、细节多，最多 16 张参考图"},
        no_card: null,
        shares: true,
        first_for: ["many", "sketch"],
        words: "h3",
        ways: [],
        takes: 16,
        size: {"usual": 4194304, "least": 4194304, "most": 23789568, "most_from_pictures": 0, "tiers": {"standard": 4194304, "high": 16777216}, "over": null, "side": 65472},
    },
    {
        id: "qwen-image-2.1-turbo",
        name: "Qwen-Image 2.1",
        short: "Qwen-Image 2.1",
        use: {"en": "Fast images, up to 5 references", "zh": "出图快，最多 5 张参考图"},
        no_card: null,
        shares: true,
        first_for: ["any", "pose"],
        words: "qwen",
        ways: ["mask", "cast_view", "loras"],
        takes: 5,
        size: {"usual": 1048576, "least": 0, "most": 16777216, "most_from_pictures": 4300800, "tiers": null, "over": {"area": 4300800, "width": 4704, "height": 4096}, "side": 65472},
    },
    {
        id: "moss-image-sft",
        name: "MOSS-Image",
        short: "MOSS-Image",
        use: {"en": "From a text prompt only; no reference images", "zh": "只用文字，不带参考图"},
        no_card: {"en": "MOSS-Image needs an NVIDIA graphics card, which this computer does not have. Choose another model", "zh": "MOSS-Image 需要 NVIDIA 显卡，这台电脑没有。请选别的模型"},
        shares: false,
        first_for: [],
        words: "qwen",
        ways: ["loras", "layout"],
        takes: 0,
        size: {"usual": 1048576, "least": 0, "most": 5947392, "most_from_pictures": 0, "tiers": {"standard": 1048576, "high": 4194304}, "over": null, "side": 65472},
    },
];
