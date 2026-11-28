#!/usr/bin/env python3
"""cu-face-lock.py — AmazingDraw 分镜人脸一致性后处理工具（InsightFace + GFPGAN ONNX）

独立于 ComfyUI 生图工作流运行，不占用 ComfyUI 队列与显存，支持三种调用方式：
1. 交付钩子模式（cu-deliver.sh 第 4 步自动调用）：
   python3 cu-face-lock.py --card <card_id> --image <png_path>
2. 历史分镜一键补锁脸：
   python3 cu-face-lock.py --storyboard <sb_id> [--ref <ref.png>] [--restore-weight 0.55]
3. 单图直测：
   python3 cu-face-lock.py --ref <ref.png> --target <target.png> --output <out.png>
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent.parent
SCRIPTS_DIR = SCRIPT_DIR.parent
ENGINE_DIR = SCRIPTS_DIR / "card-engine"
for _p in (str(SCRIPTS_DIR), str(ENGINE_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from amazingdraw_paths import get_paths as _get_ad_paths
except Exception:
    _get_ad_paths = None

# Standard 5-point FFHQ 512x512 alignment template (scaled from ArcFace 112x112)
_FFHQ_512_KPS = (
    (192.98138, 239.94708),
    (318.90277, 240.1936),
    (256.63416, 314.01935),
    (201.26117, 371.41043),
    (313.08905, 371.15118),
)


def _state_dir() -> Path:
    if _get_ad_paths is not None:
        try:
            return Path(_get_ad_paths().state_dir)
        except Exception:
            pass
    return Path.home() / ".amazingdraw"


def _load_config() -> Dict[str, Any]:
    cfg_path = _state_dir() / "config.json"
    if cfg_path.is_file():
        try:
            return json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _comfy_models_dir() -> Path:
    cfg = _load_config()
    comfy_dir = Path(os.path.expanduser(str(cfg.get("comfyui_dir") or "~/ComfyUI")))
    return comfy_dir / "models" / "insightface"


def _resolve_buffalo_root() -> Path:
    base = _comfy_models_dir()
    # insightface FaceAnalysis(name="buffalo_l", root=R) expects R/models/buffalo_l/*.onnx
    for cand in (base, base / "models"):
        if (cand / "models" / "buffalo_l" / "det_10g.onnx").is_file():
            return cand
    return base


def _resolve_inswapper_path() -> Optional[Path]:
    base = _comfy_models_dir()
    for cand in (
        base / "inswapper_128.onnx",
        base / "inswapper_128_fp16.onnx",
        base / "models" / "inswapper_128.onnx",
    ):
        if cand.is_file():
            return cand
    return None


def _resolve_gfpgan_path() -> Optional[Path]:
    base = _comfy_models_dir()
    for cand in (
        base / "GFPGANv1.4.onnx",
        base / "gfpgan_1.4.onnx",
        base.parent / "facerestore_models" / "GFPGANv1.4.onnx",
    ):
        if cand.is_file():
            return cand
    return None


def _onnx_providers() -> List[str]:
    try:
        import onnxruntime as ort
        avail = ort.get_available_providers()
        # CPUExecutionProvider is rock-solid on Apple Silicon for 128x128 & 512x512 ONNX
        # and avoids CoreML occasional shape/pad mismatches on inswapper/GFPGAN.
        if "CPUExecutionProvider" in avail:
            return ["CPUExecutionProvider"]
        return avail
    except Exception:
        return ["CPUExecutionProvider"]


def resolve_adaptive_restore_weight(face: Any, explicit_weight: Optional[float] = None) -> float:
    """按目标人脸尺寸自适应选择 GFPGAN 融合权重；若显式传入权重则原样使用。"""
    if explicit_weight is not None:
        return max(0.0, min(1.0, float(explicit_weight)))
    bbox = getattr(face, "bbox", None)
    if bbox is None or len(bbox) < 4:
        return 0.55
    face_min = min(float(bbox[2] - bbox[0]), float(bbox[3] - bbox[1]))
    if face_min >= 300.0:
        return 0.75
    if face_min >= 200.0:
        return 0.65
    return 0.55


class FaceLocker:
    def __init__(self, restore_weight: Optional[float] = None, min_det_score: float = 0.45, min_face_px: int = 36):
        self.restore_weight = (
            max(0.0, min(1.0, float(restore_weight))) if restore_weight is not None else None
        )
        self.min_det_score = float(min_det_score)
        self.min_face_px = int(min_face_px)
        self._app = None
        self._swapper = None
        self._gfpgan = None

    def _ensure_loaded(self) -> None:
        import contextlib

        with contextlib.redirect_stdout(sys.stderr):
            if self._app is None:
                import insightface
                from insightface.app import FaceAnalysis

                root = _resolve_buffalo_root()
                providers = _onnx_providers()
                app = FaceAnalysis(name="buffalo_l", root=str(root), providers=providers)
                app.prepare(ctx_id=0, det_size=(640, 640))
                self._app = app

            if self._swapper is None:
                import insightface

                swapper_path = _resolve_inswapper_path()
                if swapper_path is None:
                    raise FileNotFoundError(
                        f"inswapper_128.onnx 未找到，请放到 {_comfy_models_dir() / 'inswapper_128.onnx'}"
                    )
                self._swapper = insightface.model_zoo.get_model(
                    str(swapper_path),
                    providers=_onnx_providers(),
                )

            if self._gfpgan is None and (self.restore_weight is None or self.restore_weight > 0.0):
                gfpgan_path = _resolve_gfpgan_path()
                if gfpgan_path is not None:
                    import onnxruntime as ort

                    self._gfpgan = ort.InferenceSession(
                        str(gfpgan_path),
                        providers=_onnx_providers(),
                    )

    def detect_primary_face(self, img_bgr) -> Optional[Any]:
        self._ensure_loaded()
        faces = self._app.get(img_bgr)
        valid = []
        for f in faces:
            score = float(getattr(f, "det_score", 0.0) or 0.0)
            if score < self.min_det_score:
                continue
            x1, y1, x2, y2 = [float(v) for v in f.bbox]
            w, h = max(0.0, x2 - x1), max(0.0, y2 - y1)
            if min(w, h) < self.min_face_px:
                continue
            valid.append((w * h, f))
        if not valid:
            return None
        valid.sort(key=lambda item: item[0], reverse=True)
        return valid[0][1]

    def _restore_face_region(self, img_bgr, face, weight: float) -> Any:
        if self._gfpgan is None or weight <= 0.0:
            return img_bgr
        import cv2
        import numpy as np

        kps = getattr(face, "kps", None)
        if kps is None or len(kps) != 5:
            return img_bgr

        src_pts = np.asarray(kps, dtype=np.float32)
        dst_pts = np.asarray(_FFHQ_512_KPS, dtype=np.float32)
        M, _ = cv2.estimateAffinePartial2D(src_pts, dst_pts, method=cv2.LMEDS)
        if M is None:
            return img_bgr

        crop_bgr = cv2.warpAffine(
            img_bgr, M, (512, 512), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101
        )
        # GFPGANv1.4.onnx expects RGB normalized to [-1, 1], NCHW float32
        crop_rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        inp = (crop_rgb - 0.5) / 0.5
        inp = np.transpose(inp, (2, 0, 1))[None, ...]

        input_name = self._gfpgan.get_inputs()[0].name
        out = self._gfpgan.run(None, {input_name: inp})[0][0]
        out = np.clip((out * 0.5 + 0.5), 0.0, 1.0)
        out_rgb = (np.transpose(out, (1, 2, 0)) * 255.0).round().astype(np.uint8)
        out_bgr = cv2.cvtColor(out_rgb, cv2.COLOR_RGB2BGR)

        # Soft feathered elliptical mask to keep edges seamless and avoid square border artifacts
        mask = np.zeros((512, 512), dtype=np.float32)
        cv2.ellipse(mask, (256, 256), (205, 225), 0, 0, 360, 1.0, -1)
        mask = cv2.GaussianBlur(mask, (51, 51), 0)

        h, w = img_bgr.shape[:2]
        inv_M = cv2.invertAffineTransform(M)
        warped_face = cv2.warpAffine(out_bgr, inv_M, (w, h), flags=cv2.INTER_LINEAR)
        warped_mask = cv2.warpAffine(mask, inv_M, (w, h), flags=cv2.INTER_LINEAR)
        alpha = (warped_mask * weight)[..., None]

        blended = (
            warped_face.astype(np.float32) * alpha
            + img_bgr.astype(np.float32) * (1.0 - alpha)
        )
        return np.clip(blended, 0, 255).astype(np.uint8)

    def swap_file(self, ref_path: Path, target_path: Path, output_path: Path) -> Dict[str, Any]:
        import cv2
        import numpy as np
        from PIL import Image
        from PIL.PngImagePlugin import PngInfo

        t0 = time.time()
        ref_pil = Image.open(ref_path)
        tgt_pil = Image.open(target_path)
        # Preserve original ComfyUI PNG metadata (prompt / workflow / etc.)
        png_info = PngInfo()
        for k, v in (tgt_pil.info or {}).items():
            if isinstance(k, str) and isinstance(v, str):
                png_info.add_text(k, v)

        ref_bgr = cv2.cvtColor(np.array(ref_pil.convert("RGB")), cv2.COLOR_RGB2BGR)
        tgt_bgr = cv2.cvtColor(np.array(tgt_pil.convert("RGB")), cv2.COLOR_RGB2BGR)

        ref_face = self.detect_primary_face(ref_bgr)
        if ref_face is None:
            return {"ok": False, "status": "skip_no_ref_face", "reason": f"参考图未检测到清晰人脸: {ref_path.name}"}

        tgt_face = self.detect_primary_face(tgt_bgr)
        if tgt_face is None:
            return {"ok": True, "status": "skip_no_target_face", "reason": f"目标图未检测到清晰人脸（如背影/大遮挡），保留原图: {target_path.name}"}

        swapped_bgr = self._swapper.get(tgt_bgr, tgt_face, ref_face, paste_back=True)
        restored_used = False
        effective_weight = resolve_adaptive_restore_weight(tgt_face, self.restore_weight)
        if self._gfpgan is not None and effective_weight > 0.0:
            swapped_bgr = self._restore_face_region(swapped_bgr, tgt_face, effective_weight)
            restored_used = True

        out_rgb = cv2.cvtColor(swapped_bgr, cv2.COLOR_BGR2RGB)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = output_path.with_suffix(".facelock.tmp.png")
        Image.fromarray(out_rgb).save(tmp_out, format="PNG", pnginfo=png_info)
        os.replace(tmp_out, output_path)

        return {
            "ok": True,
            "status": "swapped",
            "elapsed_sec": round(time.time() - t0, 2),
            "restored": restored_used,
            "restore_weight": effective_weight if restored_used else 0.0,
            "output": str(output_path),
        }


def _find_rendered_image_path(image_name: str) -> Optional[Path]:
    name = str(image_name or "").strip()
    if not name:
        return None
    p = Path(os.path.expanduser(name))
    if p.is_file():
        return p
    cfg = _load_config()
    for key in ("output_dir_archive", "output_dir"):
        d = str(cfg.get(key) or "").strip()
        if not d:
            continue
        cand = Path(os.path.expanduser(d)) / name
        if cand.is_file():
            return cand
    return None


def _face_refs_dir() -> Path:
    d = _state_dir() / "storyboards" / "face_refs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_card(card_id: str) -> Optional[Dict[str, Any]]:
    p = _state_dir() / "cards" / f"{card_id}.json"
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _load_sb(sb_id: str) -> Tuple[Optional[Dict[str, Any]], Path]:
    p = _state_dir() / "storyboards" / f"{sb_id}.json"
    if not p.is_file():
        return None, p
    try:
        return json.loads(p.read_text(encoding="utf-8")), p
    except Exception:
        return None, p


def _save_sb(sb: Dict[str, Any], path: Path) -> None:
    tmp = path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(sb, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _should_skip_card(card: Dict[str, Any], sb: Dict[str, Any]) -> Optional[str]:
    subj = card.get("subject") or {}
    if subj.get("lora"):
        return "celebrity_lora_already_locked"
    if str(subj.get("mode") or card.get("mode") or "").lower() == "celebrity":
        return "celebrity_mode"
    if (card.get("multi_audit") or {}).get("is_multi"):
        return "multi_person_card"
    lock_params = (sb.get("identity_lock") or {}).get("params") or {}
    if lock_params.get("face_lock") is False:
        return "face_lock_disabled"
    return None


def _resolve_sb_ref_image(sb: Dict[str, Any]) -> Optional[Path]:
    lock_params = (sb.get("identity_lock") or {}).get("params") or {}
    ref_str = str(lock_params.get("face_ref_image") or "").strip()
    if ref_str:
        p = Path(os.path.expanduser(ref_str))
        if p.is_file():
            return p
    # If from_card storyboard, try resolving source_card's render_image
    src_cid = str(sb.get("source_card_id") or "").strip()
    if src_cid:
        src_card = _load_card(src_cid)
        if src_card:
            found = _find_rendered_image_path(str(src_card.get("render_image") or ""))
            if found:
                return found
    return None


def _register_sb_ref_image(sb: Dict[str, Any], sb_path: Path, src_img: Path) -> Path:
    ref_dst = _face_refs_dir() / f"{sb['storyboard_id']}.png"
    shutil.copy2(src_img, ref_dst)
    sb.setdefault("identity_lock", {}).setdefault("params", {})["face_ref_image"] = str(ref_dst)
    sb["identity_lock"]["params"].setdefault("face_lock", True)
    _save_sb(sb, sb_path)
    return ref_dst


def run_card_hook(card_id: str, image_path: Path, restore_weight: Optional[float] = None) -> Dict[str, Any]:
    if not image_path.is_file():
        return {"ok": False, "status": "missing_image", "reason": str(image_path)}
    card = _load_card(card_id)
    if not card:
        return {"ok": True, "status": "skip_no_card"}
    sb_meta = card.get("storyboard") or {}
    sb_id = str(sb_meta.get("id") or "").strip()
    if not sb_id:
        return {"ok": True, "status": "skip_not_storyboard"}

    sb, sb_path = _load_sb(sb_id)
    if not sb:
        return {"ok": True, "status": "skip_no_storyboard"}

    skip_reason = _should_skip_card(card, sb)
    if skip_reason:
        return {"ok": True, "status": f"skip_{skip_reason}"}

    locker = FaceLocker(restore_weight=restore_weight)
    ref_path = _resolve_sb_ref_image(sb)
    if ref_path is None:
        # First rendered frame of a fresh storyboard: verify face and register as reference
        import cv2
        import numpy as np
        from PIL import Image

        img_bgr = cv2.cvtColor(np.array(Image.open(image_path).convert("RGB")), cv2.COLOR_RGB2BGR)
        face = locker.detect_primary_face(img_bgr)
        if face is None:
            return {"ok": True, "status": "skip_first_frame_no_face", "reason": "首格未检测到清晰人脸，暂不登记基准脸"}
        saved_ref = _register_sb_ref_image(sb, sb_path, image_path)
        return {"ok": True, "status": "registered_ref", "ref": str(saved_ref)}

    orig_dir = image_path.parent / ".face_lock_orig"
    orig_dir.mkdir(parents=True, exist_ok=True)
    orig_bak = orig_dir / image_path.name
    if not orig_bak.exists():
        shutil.copy2(image_path, orig_bak)
    return locker.swap_file(ref_path, orig_bak, image_path)


def run_storyboard_batch(
    sb_id: str,
    *,
    ref_override: Optional[Path] = None,
    restore_weight: Optional[float] = None,
    backup_orig: bool = True,
    dry_run: bool = False,
) -> Dict[str, Any]:
    sb, sb_path = _load_sb(sb_id)
    if not sb:
        return {"ok": False, "status": "storyboard_not_found", "storyboard_id": sb_id}

    frames = sorted(sb.get("frames") or [], key=lambda x: int(x.get("frame_index") or 0))
    resolved_frames: List[Tuple[int, str, Path]] = []
    for fr in frames:
        idx = int(fr.get("frame_index") or 0)
        cid = str(fr.get("card_id") or "").strip()
        if not cid:
            continue
        card = _load_card(cid)
        if not card:
            continue
        img_p = _find_rendered_image_path(str(card.get("render_image") or ""))
        if img_p:
            resolved_frames.append((idx, cid, img_p))

    if not resolved_frames:
        return {"ok": False, "status": "no_rendered_frames", "storyboard_id": sb_id}

    ref_path = ref_override or _resolve_sb_ref_image(sb)
    ref_is_frame1 = False
    if ref_path is None:
        ref_path = resolved_frames[0][2]
        ref_is_frame1 = True

    locker = FaceLocker(restore_weight=restore_weight)
    results = []
    for idx, cid, img_p in resolved_frames:
        if ref_is_frame1 and idx == resolved_frames[0][0]:
            if not dry_run:
                _register_sb_ref_image(sb, sb_path, img_p)
            results.append({"frame": idx, "card_id": cid, "status": "ref_frame", "file": str(img_p)})
            continue

        if dry_run:
            results.append({"frame": idx, "card_id": cid, "status": "would_swap", "file": str(img_p)})
            continue

        if backup_orig:
            orig_dir = img_p.parent / ".face_lock_orig"
            orig_dir.mkdir(parents=True, exist_ok=True)
            orig_bak = orig_dir / img_p.name
            if not orig_bak.exists():
                shutil.copy2(img_p, orig_bak)
            src_for_swap = orig_bak if orig_bak.is_file() else img_p
        else:
            src_for_swap = img_p

        res = locker.swap_file(ref_path, src_for_swap, img_p)
        res.update({"frame": idx, "card_id": cid})
        results.append(res)

    return {"ok": True, "storyboard_id": sb_id, "ref": str(ref_path), "results": results}


def main() -> int:
    parser = argparse.ArgumentParser(description="AmazingDraw 分镜锁脸后处理 (InsightFace + GFPGAN ONNX)")
    parser.add_argument("--card", default="", help="卡片 ID（交付钩子模式）")
    parser.add_argument("--image", default="", help="目标 PNG 路径（配合 --card）")
    parser.add_argument("--storyboard", default="", help="分镜 ID（整组补锁脸模式）")
    parser.add_argument("--ref", default="", help="参考人脸图片路径")
    parser.add_argument("--target", default="", help="目标图片路径（单图直测模式）")
    parser.add_argument("--output", default="", help="输出图片路径（单图直测模式）")
    parser.add_argument("--restore-weight", type=float, default=None, help="GFPGAN 人脸修复融合权重 (0.0~1.0；省略时按人脸像素大小自适应 0.55/0.65/0.75)")
    parser.add_argument("--no-backup", action="store_true", help="整组补锁脸时不备份原图到 .face_lock_orig/")
    parser.add_argument("--dry-run", action="store_true", help="仅预览计划，不修改图片")
    args = parser.parse_args()

    try:
        if args.card and args.image:
            res = run_card_hook(args.card.strip(), Path(os.path.expanduser(args.image)), restore_weight=args.restore_weight)
        elif args.storyboard:
            ref_p = Path(os.path.expanduser(args.ref)) if args.ref else None
            res = run_storyboard_batch(
                args.storyboard.strip(),
                ref_override=ref_p,
                restore_weight=args.restore_weight,
                backup_orig=not args.no_backup,
                dry_run=args.dry_run,
            )
        elif args.ref and args.target:
            out_p = Path(os.path.expanduser(args.output or args.target))
            locker = FaceLocker(restore_weight=args.restore_weight)
            res = locker.swap_file(Path(os.path.expanduser(args.ref)), Path(os.path.expanduser(args.target)), out_p)
        else:
            parser.print_help()
            return 2
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok", False) else 1
    except Exception as exc:
        print(json.dumps({"ok": False, "status": "error", "reason": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
