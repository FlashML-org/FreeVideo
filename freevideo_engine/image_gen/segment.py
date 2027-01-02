"""CPU SAM 2.1 Hiera small; one pixel-hashed image encoding per worker."""
import hashlib
import math
from .. import picture_size
from ..picture_open import open_picture


# The most pixels looked at at once: three candidate masks of the picture's own size are held in memory. A larger picture (a
# phone's photo, an enlarged one) is looked at smaller, and its mask is brought back to its size.
MAX_PIXELS = 4096 * 4096
MAX_POINTS = 16


def validate_points(points, size=None, box=False):
    """`box`: the first two may be the corners of one, labelled 2 and 3."""
    if not isinstance(points, list) or not 1 <= len(points) <= MAX_POINTS:
        raise ValueError('invalid_points')
    corners = box and len(points) > 1 and all(isinstance(point, (list, tuple)) and len(point) == 3 for point in points[:2]) and [points[0][2], points[1][2]] == [2, 3]
    for number, point in enumerate(points):
        if (not isinstance(point, (list, tuple)) or len(point) != 3
                or any(type(v) not in (int, float) or type(v) is float and not math.isfinite(v)
                       for v in point[:2])
                or type(point[2]) is not int or not (point[2] in (0, 1) or corners and number < 2)
                or any(not 0 <= v < 2**31 for v in point[:2])
                or size is not None and (point[0] >= size[0] or point[1] >= size[1])):
            raise ValueError('invalid_points')
    if not any(p[2] for p in points):
        raise ValueError('invalid_points')


def load_image(path):
    from PIL import Image
    try:
        with open_picture(path) as image:
            # Match region_edit: coordinates and output dimensions are stored pixels.
            return image.convert('RGB')
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise ValueError('invalid_media') from error


def within(image, points, most=None):
    """The picture in at most `most` pixels (MAX_PIXELS) and the points on it; both unchanged where it is not larger."""
    most = MAX_PIXELS if most is None else most
    width, height = image.size
    if width * height <= most:
        return image, points
    scale = math.sqrt(most / (width * height))
    size = max(1, int(width * scale)), max(1, int(height * scale))
    across, down = size[0] / width, size[1] / height
    return picture_size.resize(image, size), [[p[0] * across, p[1] * down, p[2]] for p in points]


def build_model(checkpoint):
    """Literal upstream sam2.1_hiera_s config, without Hydra or iopath."""
    import torch
    from ..sam2.modeling.backbones.hieradet import Hiera
    from ..sam2.modeling.backbones.image_encoder import ImageEncoder, FpnNeck
    from ..sam2.modeling.position_encoding import PositionEmbeddingSine
    from ..sam2.modeling.memory_attention import MemoryAttention, MemoryAttentionLayer
    from ..sam2.modeling.memory_encoder import MemoryEncoder, MaskDownSampler, Fuser, CXBlock
    from ..sam2.modeling.sam.transformer import RoPEAttention
    from ..sam2.modeling.sam2_base import SAM2Base

    model = SAM2Base(
        image_encoder=ImageEncoder(scalp=1,
            trunk=Hiera(embed_dim=96, num_heads=1, stages=[1, 2, 11, 2],
                        global_att_blocks=[7, 10, 13], window_pos_embed_bkg_spatial_size=[7, 7]),
            neck=FpnNeck(position_encoding=PositionEmbeddingSine(256, normalize=True, temperature=10000, warmup_cache=False),
                         d_model=256, backbone_channel_list=[768, 384, 192, 96],
                         fpn_top_down_levels=[2, 3], fpn_interp_model='nearest')),
        memory_attention=MemoryAttention(d_model=256, pos_enc_at_input=True, num_layers=4,
            layer=MemoryAttentionLayer(activation='relu', dim_feedforward=2048, dropout=.1,
                pos_enc_at_attn=False, d_model=256, pos_enc_at_cross_attn_keys=True,
                pos_enc_at_cross_attn_queries=False,
                self_attention=RoPEAttention(rope_theta=10000., feat_sizes=[64, 64],
                    embedding_dim=256, num_heads=1, downsample_rate=1, dropout=.1),
                cross_attention=RoPEAttention(rope_theta=10000., feat_sizes=[64, 64], rope_k_repeat=True,
                    embedding_dim=256, num_heads=1, downsample_rate=1, dropout=.1, kv_in_dim=64))),
        memory_encoder=MemoryEncoder(out_dim=64,
            position_encoding=PositionEmbeddingSine(64, normalize=True, temperature=10000, warmup_cache=False),
            mask_downsampler=MaskDownSampler(kernel_size=3, stride=2, padding=1),
            fuser=Fuser(layer=CXBlock(dim=256, kernel_size=7, padding=3,
                        layer_scale_init_value=1e-6, use_dwconv=True), num_layers=2)),
        num_maskmem=7, image_size=1024, sigmoid_scale_for_mem_enc=20., sigmoid_bias_for_mem_enc=-10.,
        use_mask_input_as_output_without_sam=True, directly_add_no_mem_embed=True,
        no_obj_embed_spatial=True, use_high_res_features_in_sam=True, multimask_output_in_sam=True,
        iou_prediction_use_sigmoid=True, use_obj_ptrs_in_encoder=True, add_tpos_enc_to_obj_ptrs=True,
        proj_tpos_enc_in_obj_ptrs=True, use_signed_tpos_enc_to_obj_ptrs=True,
        only_obj_ptrs_in_the_past_for_eval=True, pred_obj_scores=True, pred_obj_scores_mlp=True,
        fixed_no_obj_ptr=True, multimask_output_for_tracking=True, use_multimask_token_for_obj_ptr=True,
        multimask_min_pt_num=0, multimask_max_pt_num=1, use_mlp_for_obj_ptr_proj=True,
        compile_image_encoder=False)
    state = torch.load(checkpoint, map_location='cpu', weights_only=True)
    model.load_state_dict(state['model'], strict=True)
    return model.cpu().eval()


class Segmenter:
    def __init__(self, checkpoint):
        import torch
        from ..sam2.sam2_image_predictor import SAM2ImagePredictor
        torch.set_num_threads(4)
        torch.set_num_interop_threads(1)
        self.predictor = SAM2ImagePredictor(build_model(checkpoint), max_hole_area=0, max_sprinkle_area=0)
        self.key = None
        self.encode_count = 0

    def segment(self, image, points):
        import numpy as np
        import torch
        from PIL import Image
        validate_points(points, image.size)
        asked = image.size
        image, points = within(image.convert('RGB'), points)
        key = image.size, hashlib.sha256(image.tobytes()).digest()
        # The reference adapter groups positive points before negative points.
        ordered = [p for p in points if p[2]] + [p for p in points if not p[2]]
        with torch.inference_mode():
            if key != self.key:
                self.clear_image()
                self.predictor.set_image(np.asarray(image))
                self.key = key
                self.encode_count += 1
            masks, scores, _ = self.predictor.predict(
                point_coords=np.asarray([p[:2] for p in ordered], dtype=np.float32),
                point_labels=np.asarray([p[2] for p in ordered], dtype=np.int32),
                multimask_output=True)
            mask = Image.fromarray(masks[int(np.argmax(scores))].astype(bool).astype(np.uint8) * 255)
        return mask if mask.size == asked else picture_size.resize(mask, asked, Image.Resampling.NEAREST)

    def clear_image(self):
        self.key = None
        self.predictor.reset_predictor()


def validate_prompts(prompts, num_frames, size):
    """Return {frame: [(x, y, label), ...]}; size is (W, H). Raises ValueError."""
    if not isinstance(prompts, (list, tuple)) or not prompts:
        raise ValueError('invalid_prompts')
    merged = {}
    for prompt in prompts:
        try:
            frame, points, labels = prompt['frame'], list(prompt['points']), list(prompt['labels'])
        except (TypeError, KeyError) as error:
            raise ValueError('invalid_prompts') from error
        if type(frame) is not int or not 0 <= frame < num_frames or len(points) != len(labels):
            raise ValueError('invalid_prompts')
        if any(not isinstance(p, (list, tuple)) or len(p) != 2 for p in points):
            raise ValueError('invalid_prompts')
        merged.setdefault(frame, []).extend((*p, l) for p, l in zip(points, labels))
    for points in merged.values():
        validate_points(points, size, box=True)
    return merged


class VideoTracker:
    """Single-object SAM 2.1 video predictor (port of upstream sam2_video_predictor)."""
    MEAN = (0.485, 0.456, 0.406)
    STD = (0.229, 0.224, 0.225)

    def __init__(self, checkpoint, device='cpu'):
        self.device = device
        self.model = build_model(checkpoint).to(device)
        self.size = self.model.image_size

    def _image(self, frame):
        """Resize one RGB frame to the model size and normalise it (on the fly, CPU -> device)."""
        import numpy as np
        import torch
        from PIL import Image
        img = picture_size.resize(Image.fromarray(frame), (self.size, self.size))
        x = torch.from_numpy(np.asarray(img, dtype=np.float32) / 255).permute(2, 0, 1)
        mean = torch.tensor(self.MEAN).view(3, 1, 1)
        std = torch.tensor(self.STD).view(3, 1, 1)
        return ((x - mean) / std)[None].to(self.device)

    def _run_frame(self, frames, idx, out_dict, points=None, reverse=False):
        """One track_step; returns the output with tensors offloaded to CPU, and the mask logits."""
        from .. import room     # not above: the page process reads this module, without PyTorch
        m = self.model
        room.beat('track', idx, 'frame')
        backbone = m.forward_image(self._image(frames[idx]))
        _, feats, pos, sizes = m._prepare_backbone_features(backbone)
        out = m.track_step(
            frame_idx=idx, is_init_cond_frame=points is not None, current_vision_feats=feats,
            current_vision_pos_embeds=pos, feat_sizes=sizes, point_inputs=points, mask_inputs=None,
            output_dict=out_dict, num_frames=len(frames), track_in_reverse=reverse)
        logits = out.pop('pred_masks_high_res')
        for key in ('pred_masks', 'object_score_logits'):
            out.pop(key, None)
        out['maskmem_features'] = out['maskmem_features'].cpu()
        out['maskmem_pos_enc'] = [p.cpu() for p in out['maskmem_pos_enc']]
        return out, logits

    def _mask(self, logits, hw):
        import torch
        up = torch.nn.functional.interpolate(logits.float(), size=hw, mode='bilinear', align_corners=False)
        return (up[0, 0] > 0).cpu().numpy()

    def track(self, frames, prompts, keep=None):
        """[T, H, W] bool; with `keep`, `keep(frame, mask)` is called for each frame instead, in the order they are followed,
        and nothing is gathered: a long video's masks need not all be in memory."""
        import numpy as np
        import torch
        frames = [np.ascontiguousarray(f) for f in frames]
        if not frames or any(f.dtype != np.uint8 or f.shape != frames[0].shape or f.ndim != 3
                             or f.shape[2] != 3 for f in frames):
            raise ValueError('invalid_media')
        T, (H, W) = len(frames), frames[0].shape[:2]
        merged = validate_prompts(prompts, T, (W, H))
        result = np.zeros((T, H, W), bool) if keep is None else None
        keep = keep or result.__setitem__
        cond = {}
        with torch.inference_mode():
            # add_new_points_or_box for every prompt frame
            for idx, pts in sorted(merged.items()):
                coords = torch.tensor([[p[0] * self.size / W, p[1] * self.size / H] for p in pts],
                                      dtype=torch.float32, device=self.device)[None]
                labels = torch.tensor([[p[2] for p in pts]], dtype=torch.int32, device=self.device)
                out, logits = self._run_frame(frames, idx, {'cond_frame_outputs': cond,
                                                            'non_cond_frame_outputs': {}},
                                              {'point_coords': coords, 'point_labels': labels})
                cond[idx] = out
                keep(idx, self._mask(logits, (H, W)))
            # propagate_in_video: forward, then backward, from the first prompt frame
            start = min(cond)
            for reverse, order in ((False, range(start + 1, T)), (True, range(start - 1, -1, -1))):
                non_cond = {}
                out_dict = {'cond_frame_outputs': cond, 'non_cond_frame_outputs': non_cond}
                for idx in order:
                    if idx in cond:
                        continue
                    non_cond[idx], logits = self._run_frame(frames, idx, out_dict, reverse=reverse)
                    keep(idx, self._mask(logits, (H, W)))
                    # only num_maskmem recent frames keep their memory features
                    old = non_cond.get(idx + self.model.num_maskmem if reverse else idx - self.model.num_maskmem)
                    if old is not None:
                        old['maskmem_features'] = old['maskmem_pos_enc'] = None
        return result


def point_tracker(model_root=None, device=None):
    """`tracker(pictures, prompts)` for region_video.frame_masks: follows the selected point(s) through a part.

    The weights are the installed `segment` pack file. The model runs on the GPU when there is one (or on `device`) and is
    released (with its cached memory) as soon as the part is followed, so the sampler finds the card free. It takes no
    more of the card than there is for it (room); where that is too little, the processor does the part.
    """
    def track(pictures, prompts, keep=None):
        import gc
        import torch
        from . import image_pack
        from .. import room
        from ..paths import installed_model_root
        row = image_pack.rows(group='segment')[0]
        checkpoint = image_pack.target(row, model_root or installed_model_root())

        def on(where):
            tracker = VideoTracker(checkpoint, where)
            try:
                return tracker.track(pictures, prompts, keep)
            finally:
                del tracker
                gc.collect()
                if where == 'cuda':
                    torch.cuda.empty_cache()
        if device != 'cpu' and torch.cuda.is_available():
            try:
                with room.limited(keep=2**28), room.pace.guard():
                    return on('cuda')
            except Exception as error:
                if not (room.card_full(error) or isinstance(error, room.pace.Stopped)):
                    raise
            # Out of the handler: until it ends, the error holds the model on the card.
            gc.collect()
            torch.cuda.empty_cache()
        return on('cpu')
    return track
