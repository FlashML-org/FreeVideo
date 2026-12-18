# SPDX-License-Identifier: Apache-2.0
"""Shape constants of the video model's text encoder.

Source: the configuration classes of Hugging Face transformers 5.15.0,
``transformers/models/qwen3_vl/configuration_qwen3_vl.py`` (Apache-2.0,
Copyright 2025 The Qwen Team and The HuggingFace Inc. team), with the values of
the 32B Qwen3-VL language model that MiniMax H3 conditions on, cut to the first
50 decoder layers (the H3 pipeline reads ``hidden_states[50]``; see diffusers
``modular_pipelines/minimax_h3/encoders.py``, Apache-2.0, MiniMax and
HuggingFace teams). The numbers were checked against the tensor shapes of the
shipped safetensors file, which is the ground truth for this encoder.
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class TextConfig:
    vocab_size: int = 151936
    hidden_size: int = 5120
    intermediate_size: int = 25600
    num_layers: int = 50              # cut from the 64 layers of the full model
    num_heads: int = 64
    num_kv_heads: int = 8
    head_dim: int = 128
    rms_norm_eps: float = 1e-6
    rope_theta: float = 5_000_000.0
    mrope_section: tuple = (24, 20, 20)   # interleaved over (time, height, width)


@dataclass(frozen=True)
class VisionConfig:
    depth: int = 27
    hidden_size: int = 1152
    intermediate_size: int = 4304
    num_heads: int = 16
    in_channels: int = 3
    patch_size: int = 16
    temporal_patch_size: int = 2
    spatial_merge_size: int = 2
    num_position_embeddings: int = 2304
    out_hidden_size: int = 5120
    deepstack_visual_indexes: tuple = (8, 16, 24)
    layer_norm_eps: float = 1e-6


@dataclass(frozen=True)
class EncoderConfig:
    text: TextConfig = field(default_factory=TextConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)
    # Token ids of the vision placeholder run in a prompt (Qwen3-VL's vocabulary).
    image_token_id: int = 151655
    video_token_id: int = 151656
    vision_start_token_id: int = 151652
    vision_end_token_id: int = 151653


H3_CONFIG = EncoderConfig()


def tiny_config(layers=3, hidden=64, vocab=151936):
    """A small configuration with the same structure, for tests."""
    return EncoderConfig(
        text=TextConfig(vocab_size=vocab, hidden_size=hidden, intermediate_size=hidden * 2, num_layers=layers,
                        num_heads=4, num_kv_heads=2, head_dim=16, mrope_section=(3, 3, 2)),
        vision=VisionConfig(depth=4, hidden_size=32, intermediate_size=48, num_heads=2, num_position_embeddings=16,
                            out_hidden_size=hidden, deepstack_visual_indexes=(0, 1, 2)))
