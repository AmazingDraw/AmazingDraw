#!/usr/bin/env python3
"""
cu-draw-card.py — GPU 渲染执行脚本
============================================
职责：把已生成的最终 prompt 注入 ComfyUI 工作流并提交，轮询等待出图落盘，写出 DONE 标记文件。

定位：
- GPU 管线脚本，不参与 single / chain 的交互决策
- 运行在 `submit` 之后，由 `cu-worker.sh` 调用；交付（Telegram / 归档）由后续的 `cu-deliver.sh` 负责
- 提示词组装、check、review、交互数字位都在 card-engine 层完成；这里不再重复那套逻辑

单次执行流程：
1. 读取 `~/.amazingdraw/config.json`，按 `--mode` 解析工作流配置（别名 → 工作流 ID）
2. ComfyUI 未启动时调用 `comfyui-start.sh start` 自动拉起（最多等待 30s）
3. `inject_and_submit`：读工作流 JSON → UI 格式转 API 格式 → 注入 prompt / LoRA / 负面词 / 种子 / 画幅 → POST `/prompt`
4. `wait_for_result`：轮询 `/history/{pid}`，确认输出目录出现文件后写 DONE 标记（`DONE_FILE` 环境变量）
5. 成功后冷却 30s 再返回（避免连续任务背靠背压满显存/温度）

相关路径：
- 工作流元数据：`~/.amazingdraw/config.json` → `workflows` / `default_workflow` / `workflows_aliases`（唯一真相源），以 `card-engine/config/workflows.json` 为只读基底
- Comfy 图 JSON：`{comfyui_dir}/workflows/...`（由 config 里 `workflow_path` 指向，支持占位符与相对路径）
- 调用链：`card_cli_commands.py (cmd_submit) -> cu-submit.sh -> cu-worker.sh -> cu-draw-card.py -> cu-deliver.sh`
- 运行日志：`/tmp/cu-card/cu-draw-card.log`（按天轮转，保留 30 份）；状态目录 `/tmp/cu-card/`

cu-worker.sh 的实际传参：`--prompt-file`、`--lora`（可选）、`--width/--height`（可选）、`--mode`（可选）、`--seed`（可选），
并通过环境变量 `DONE_FILE` 指定 DONE 标记路径。

退出码：0 成功；1 配置/提交/ComfyUI 执行失败或超时；42 保存输出目录阶段被系统中断且重试耗尽（cu-worker.sh 据此分流）。

常见用法（调试 / 直跑）：
- `python3 cu-draw-card.py --prompt "..." --lora xxx`
- `python3 cu-draw-card.py --prompt-file /tmp/p.txt --lora xxx --mode moody_moss --seed 123`
- `python3 cu-draw-card.py --prompt-file /tmp/p.txt --amateur`（素人卡：不挂明星 LoRA）
- `python3 cu-draw-card.py --pick-celebrity [--model-type z|krea2|flux]`（仅抽签，输出 JSON，不渲染）
"""

import sys
from pathlib import Path as _Path
for _p in [_Path(__file__).resolve().parent] + list(_Path(__file__).resolve().parent.parents):
    _native = _p / 'card_engine_core' / 'native'
    if _native.is_dir() and (
        list(_native.glob('card_asset_loader*.so'))
        or list(_native.glob('card_asset_loader*.pyd'))
    ):
        if str(_native) not in sys.path:
            sys.path.insert(0, str(_native))
        break
import hashlib, json, os, random, re, sys, time, argparse
from pathlib import Path
from card_config import TMP_DIR
import requests
import logging
import logging.handlers
from collections import deque

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR.parent) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR.parent))
import amazingdraw_paths  # noqa: E402
SYSTEM_CONFIG_PATH = amazingdraw_paths.config_file()
STATE_DIR = TMP_DIR                              # 运行期临时状态目录（日志 / DONE 标记 / 抽签历史）
RANDOM_HISTORY_FILE = STATE_DIR / "random-history.json"       # 明星抽签历史，用于避免短期内重复
RECENT_CELEBRITY_WINDOW = 3                                   # 最近 N 次抽中的明星不再重复（池耗尽时回退全池）
API = "http://127.0.0.1:8188"                                 # 默认 ComfyUI 地址；加载 config 后由 comfyui_host 覆盖
LOG_FILE = str(TMP_DIR) + "/cu-draw-card.log"

def load_global_config() -> dict:
    """加载 ~/.amazingdraw/config.json（全局配置 + workflows 元数据）；文件缺失或损坏时返回空 dict，不抛异常。"""
    cfg_path = amazingdraw_paths.config_file()
    if cfg_path.exists():
        try:
            with open(cfg_path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}

GLOBAL_CONFIG = load_global_config()
COMFYUI_DIR = os.path.expanduser(GLOBAL_CONFIG.get("comfyui_dir", "~/ComfyUI"))
API = GLOBAL_CONFIG.get("comfyui_host", "http://127.0.0.1:8188")

def resolve_workflow_path(path_str: str) -> str:
    """把 config 里的 workflow_path 解析成本机实际文件路径。

    解析顺序：
    1. 替换 `{comfyui_dir}` 占位符
    2. 绝对路径不存在、但含 `ComfyUI/` 时，取其后半段重新挂到本机 COMFYUI_DIR 下（兼容别的机器写入的绝对路径）
    3. 相对路径：先按 COMFYUI_DIR 拼接；不存在时按文件名在 workflows/ 子树、再在整个 COMFYUI_DIR 下搜索
       （工作流被整理进子目录后无需改 config）
    4. 其余按 `~` 展开后原样返回；调用方需自行校验文件是否存在
    """
    if not path_str:
        return ""
    # 占位符替换
    path_str = path_str.replace("{comfyui_dir}", COMFYUI_DIR)
    # 兼容他机写入的绝对路径：取 "ComfyUI/" 之后的部分重新挂到本机 COMFYUI_DIR
    if "ComfyUI" in path_str and not os.path.exists(path_str):
        parts = path_str.split("ComfyUI/", 1)
        if len(parts) > 1:
            resolved = str(Path(COMFYUI_DIR) / parts[1])
            if os.path.exists(resolved):
                return resolved
    # 相对路径
    if not os.path.isabs(path_str):
        resolved = str(Path(COMFYUI_DIR) / path_str)
        if os.path.exists(resolved):
            return resolved
        # 兜底：workflow 被收进子目录时按文件名搜索（先 workflows/ 子树，避免遍历 models/ 等巨型目录）
        for _base in (Path(COMFYUI_DIR) / "workflows", Path(COMFYUI_DIR)):
            if not _base.is_dir():
                continue
            try:
                hit = next(_base.rglob(Path(path_str).name))
                return str(hit)
            except StopIteration:
                continue
        return resolved
    return os.path.expanduser(path_str)



def init_logger():
    """初始化文件日志：按天午夜轮转，保留 30 份；要求 /tmp/cu-card 已存在（由 cu-submit.sh 提前创建，直跑本脚本前需先 mkdir -p）。"""
    logger = logging.getLogger("cu-draw-card")
    logger.setLevel(logging.INFO)
    handler = logging.handlers.TimedRotatingFileHandler(
        LOG_FILE, when="midnight", interval=1, backupCount=30, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)-5s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    ))
    logger.addHandler(handler)
    return logger

log = init_logger()
# 明星池统一从 card-engine 的 role_resolver 读取，保持与建卡阶段同一份角色配置
# z=Z-Image 系（moody_zit / moody_moss）、krea2=Krea 2 人物包、flux=Flux GGUF
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'card-engine'))
from resolver import role_resolver

celebs_data = role_resolver.load_celebrities()
CELEBRITY_MAP = celebs_data.get("z", {})
KREA2_CELEBRITY_MAP = celebs_data.get("krea2", {})
FLUX_CELEBRITY_MAP = celebs_data.get("flux", {})


# UI 格式 widgets_values 里的「种子控制」下拉值（randomize/fixed 等）：它们只存在于前端，
# 不是 API 输入；转换时遇到要跳过，否则会把后面的真实 widget 值整体错位一格
RGTHREE_CONTROLS = {'randomize', 'fixed', 'increment', 'decrement', 'randomize (GPU)', 'fixed (GPU)'}
def _resolve_builtin_aliases() -> dict:
    """内置工作流别名（zi/z/krea/moody_moss 等 → 工作流 ID），取自 card_config；导入失败时用写死的最小集兜底。"""
    try:
        from card_config import get_builtin_aliases
        return get_builtin_aliases()
    except Exception:
        return {
            "zi": "moody_zit",
            "z": "moody_zit",
            "krea": "krea2_turbo",
            "moody_moss": "moody_moss",
            "moodymoss": "moody_moss",
        }


BUILTIN_WORKFLOW_ALIASES = _resolve_builtin_aliases()

def load_workflow_defaults() -> dict:
    """默认工作流与别名：每次调用都实时读取 ~/.amazingdraw/config.json（用户自定义别名覆盖内置别名）。

    返回 default_workflow / lock_size_to_workflow / aliases 三项；lock_size_to_workflow 本脚本不消费，供上游读取。
    """
    live_cfg = load_global_config() or GLOBAL_CONFIG
    merged_aliases = _resolve_builtin_aliases()
    if isinstance(live_cfg.get("workflows_aliases"), dict):
        merged_aliases.update(live_cfg["workflows_aliases"])
    return {
        "default_workflow": live_cfg.get("default_workflow", "moody_moss"),
        "lock_size_to_workflow": live_cfg.get("lock_size_to_workflow", True),
        "aliases": merged_aliases,
    }


# 节点类型 → widgets_values 按位置对应的 widget 名称表（convert_ui_to_api 的第三层兜底）。
# widget 取值来源按优先级共三层：
#   1) node.inputs[] 里声明了 widget 的项（新版前端保存的 JSON），按声明名取值；
#   2) node.widgets_values_named（部分 JSON 带的非标准具名字段），补充 1) 没覆盖的项；
#   3) 本表：按位置给 widgets_values 命名，顺序必须与前端 widgets_values 完全一致。
# 工作流里出现新节点类型且转换结果缺参数时，在这里补一行。
# 注意：rgthree 的 Seed (rgthree) / Power Lora Loader (rgthree) 的 widget 没有稳定名称来源，
# 种子与 LoRA 由 config 的 seed_nodes / lora_nodes 在 inject_and_submit 里显式注入，不依赖转换结果。
WIDGET_NAMES = {
    "SaveImage": ["filename_prefix"],
    "LoraLoader": ["lora_name", "strength_model", "strength_clip"],
    "LoraLoaderModelOnly": ["lora_name", "strength_model"],
    "CLIPTextEncode": ["text"],
    "UnetLoaderGGUF": ["unet_name"],
    "DualCLIPLoaderGGUF": ["clip_name1", "clip_name2", "type"],
    "VAELoader": ["vae_name"],
    "EmptySD3LatentImage": ["width", "height", "batch_size"],
    "FluxSamplerParams+": ["seed", "sampler", "scheduler", "steps", "guidance", "max_shift", "base_shift", "denoise"],
    "CheckpointLoaderSimple": ["ckpt_name"],
    "UNETLoader": ["unet_name", "weight_dtype"],
    "CLIPLoader": ["clip_name", "type", "device"],
    "EmptyLatentImage": ["width", "height", "batch_size"],
    "KSampler": ["seed", "control_after_generate", "steps", "cfg", "sampler_name", "scheduler", "denoise"],
    "KSamplerAdvanced": ["add_noise", "noise_seed", "control_after_generate", "steps", "cfg", "sampler_name", "scheduler", "start_at_step", "end_at_step", "return_with_leftover_noise"],
    "ModelSamplingAuraFlow": ["shift"],
    "LatentUpscaleBy": ["upscale_method", "scale_by"],
    "SeedNode": ["seed", "control_after_generate"],
}



def load_random_history() -> dict:
    """读取明星抽签历史 {"recent_celebrities": [...]}；文件缺失 / 损坏时返回空历史。"""
    if RANDOM_HISTORY_FILE.exists():
        try:
            with open(RANDOM_HISTORY_FILE) as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"recent_celebrities": []}


def save_random_history(data: dict):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(RANDOM_HISTORY_FILE, "w") as f:
        json.dump(data, f, ensure_ascii=False)


def load_recent_celebrities(limit: int = RECENT_CELEBRITY_WINDOW) -> list[str]:
    history = load_random_history().get("recent_celebrities", [])
    return history[-limit:]


def save_recent_celebrity(name: str, limit: int = RECENT_CELEBRITY_WINDOW):
    data = load_random_history()
    history = data.get("recent_celebrities", [])
    history.append(name)
    data["recent_celebrities"] = history[-limit:]
    save_random_history(data)


def pick_non_repeating_celebrity(pool: dict, model_name: str):
    """从指定模型池随机抽一位明星，排除最近 RECENT_CELEBRITY_WINDOW 次已抽中的；池被排空时回退全池。

    pool: {lora_key: (name, trigger)}；返回 (lora_key, name, trigger, model_name) 并写入抽签历史。
    """
    recent_names = set(load_recent_celebrities())
    available_keys = [key for key, (name, _trigger) in pool.items() if name not in recent_names]
    if not available_keys:
        available_keys = list(pool.keys())
    key = random.choice(available_keys)
    name, trigger = pool[key]
    save_recent_celebrity(name)
    log.info(f"CELEBRITY_PICK | model={model_name} name={name} recent={list(recent_names)}")
    return key, name, trigger, model_name


def pick_celebrity(args):
    """按 --model-type（auto 时跟随 --mode 对应的工作流）选明星池并抽签，供 --pick-celebrity 使用。

    优先级：--lora 精确命中池内 key → --trigger 在池内按名称/触发词匹配（未命中报 ValueError）→ 去重随机。
    返回 (lora_key, name, trigger, pool_name)。
    """
    model_type = getattr(args, 'model_type', 'auto')
    if model_type == 'auto':
        model_type = role_resolver.celebrity_pool_name_for_workflow(
            getattr(args, 'mode', None) or get_default_workflow_name()
        )
    pool_maps = {
        'z': (CELEBRITY_MAP, 'z'),
        'krea2': (KREA2_CELEBRITY_MAP, 'krea2'),
        'flux': (FLUX_CELEBRITY_MAP, 'flux'),
    }
    pool, pool_name = pool_maps.get(model_type, (CELEBRITY_MAP, 'z'))
    if args.lora and args.lora in pool:
        return args.lora, *pool[args.lora], pool_name
    if args.trigger:
        for k, (n, t) in pool.items():
            if args.trigger in t or args.trigger in n:
                return k, n, t, pool_name
        raise ValueError(f"{pool_name} 明星池没有「{args.trigger}」")
    if not pool:
        raise RuntimeError(f"{pool_name}_celebrity_pool_empty")
    return pick_non_repeating_celebrity(pool, pool_name)


def normalize_workflow_name(mode: str) -> str:
    """别名 → 工作流 ID（大小写不敏感）；空值取 default_workflow；未命中别名则原样返回。"""
    defaults = load_workflow_defaults()
    aliases = defaults.get('aliases') or {}
    raw = str(mode or defaults.get('default_workflow') or 'moody_moss').strip()
    lowered = raw.lower()
    if lowered in aliases:
        return aliases[lowered]
    return aliases.get(raw, raw)


def get_default_workflow_name() -> str:
    defaults = load_workflow_defaults()
    return normalize_workflow_name(defaults.get('default_workflow') or 'moody_moss')


def load_workflow_config(mode: str) -> dict:
    """加载指定工作流的元数据（prompt_nodes / lora_nodes / seed_nodes / size_nodes 等节点 ID 与注入参数）。

    来源优先级：~/.amazingdraw/config.json 的 workflows.<id> → card-engine/config/workflows.json 基底。
    两处都没有则列出当前可用工作流并以退出码 1 终止；找到后立即校验工作流文件与节点引用。
    """
    mode = normalize_workflow_name(mode)
    live_cfg = load_global_config() or GLOBAL_CONFIG
    workflows = live_cfg.get("workflows")
    cfg = None
    if isinstance(workflows, dict) and mode in workflows and isinstance(workflows[mode], dict):
        cfg = dict(workflows[mode])
        cfg["_workflow_id"] = mode

    if not cfg:
        try:
            from card_config import load_workflow_config as _load_base_wf
            base_cfg = _load_base_wf(mode)
            if base_cfg and isinstance(base_cfg, dict):
                cfg = dict(base_cfg)
                cfg["_workflow_id"] = mode
        except Exception:
            pass

    if not cfg:
        from card_config import get_all_workflows
        available = sorted(get_all_workflows().keys())
        print(
            f"❌ 工作流配置不存在: {mode}\n"
            f"   请在 ~/.amazingdraw/config.json 的 workflows 中配置，或确认是否属于 workflows.json 基底。\n"
            f"   当前可用: {', '.join(available) if available else '(无)'}",
            file=sys.stderr,
        )
        sys.exit(1)

    cfg.setdefault("name", mode)
    validate_config_and_workflow(mode, cfg)
    log.info(f"WORKFLOW_CFG_SOURCE | ~/.amazingdraw/config.json#workflows.{mode}")
    return cfg


# load_workflow_config 的旧名，main 仍在使用
def load_config(mode: str) -> dict:
    return load_workflow_config(mode)


def validate_config_and_workflow(mode: str, cfg: dict):
    """提交前的静态校验，任一项失败即打印原因并以退出码 1 终止：
    1. workflow_path 对应文件存在且是合法 JSON
    2. 格式为 UI 格式（nodes[] + links[]）或 API 格式（{id: {class_type, inputs}}）
    3. config 里 prompt_nodes / negative_nodes / lora_nodes / seed_nodes / size_nodes 引用的节点 ID 都在工作流里
    4. 工作流含 SaveImage 节点（否则没有输出可等待）
    """
    workflow_path = resolve_workflow_path(cfg.get("workflow_path"))
    if not workflow_path or not os.path.exists(workflow_path):
        print(f"❌ workflow 不存在: {workflow_path}", file=sys.stderr)
        sys.exit(1)
    try:
        with open(workflow_path) as f:
            wf = json.load(f)
    except Exception as e:
        print(f"❌ workflow JSON 解析失败: {workflow_path} | {e}", file=sys.stderr)
        sys.exit(1)

    if not isinstance(wf, dict):
        print(f"❌ workflow 格式无效: {workflow_path}", file=sys.stderr)
        sys.exit(1)

    nodes = wf.get("nodes")
    links = wf.get("links")
    is_api_format = False

    if not isinstance(nodes, list) or not isinstance(links, list):
        # Check if it looks like API format (dict of node_id -> node_details)
        if all(isinstance(v, dict) and "class_type" in v for v in wf.values() if isinstance(v, dict)):
            is_api_format = True
        else:
            print(f"❌ workflow 不是受支持的 UI 格式（需要 nodes[] + links[]）或 API 格式: {workflow_path}", file=sys.stderr)
            sys.exit(1)

    if is_api_format:
        node_ids = set(wf.keys())
        for key in ("prompt_nodes", "negative_nodes", "lora_nodes", "seed_nodes", "size_nodes"):
            for nid in cfg.get(key, []):
                if str(nid) not in node_ids:
                    print(f"❌ config={mode} 引用了不存在的节点: {key} -> {nid}", file=sys.stderr)
                    sys.exit(1)
        if not any(n.get("class_type") == "SaveImage" for n in wf.values() if isinstance(n, dict)):
            print(f"❌ workflow 缺少 SaveImage 节点: {workflow_path}", file=sys.stderr)
            sys.exit(1)
    else:
        node_ids = {str(n.get('id')) for n in nodes if isinstance(n, dict) and n.get('id') is not None}
        for key in ("prompt_nodes", "negative_nodes", "lora_nodes", "seed_nodes", "size_nodes"):
            for nid in cfg.get(key, []):
                if str(nid) not in node_ids:
                    print(f"❌ config={mode} 引用了不存在的节点: {key} -> {nid}", file=sys.stderr)
                    sys.exit(1)

        if not any((n.get("type") or n.get("class_type")) == "SaveImage" for n in nodes if isinstance(n, dict)):
            print(f"❌ workflow 缺少 SaveImage 节点: {workflow_path}", file=sys.stderr)
            sys.exit(1)



def prompt_hash(text: str) -> str:
    """对 prompt 文本做 SHA256，返回前 32 字符；写入 SUBMIT 日志，便于把日志和卡片 prompt 对上"""
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def convert_ui_to_api(workflow_data: dict) -> dict:
    """将前端保存的 UI 格式（nodes[] + links[]）转换为 API 格式 {节点ID: {class_type, inputs}}。

    转换规则：
    - 跳过纯注释节点（MarkdownNote / Note / Label (rgthree)）
    - 连线输入 → [源节点ID, 输出槽位]，通过 links 表反查
    - widget 值三层来源：node.inputs 声明的 widget → widgets_values_named → WIDGET_NAMES 按位置兜底
    - widgets_values 为 dict 时按键直接展开；为 list 时按 widget 顺序逐个取值
    - 经 node.inputs 声明的 widget，遇到种子控制值（RGTHREE_CONTROLS，如 randomize / fixed）会跳过并取下一个值，
      这类值只在前端存在，不是 API 输入
    - 取不到值的 widget 以空字符串占位

    有意保留 mode=4（Bypass）节点，不摘除也不直通（回归测试 test_convert_ui_to_api_does_not_skip_mode4_nodes）：
    稳定版里 Bypass 的 LoRA 节点（Krea2 / Moss Standard 的 854）是「静态 LoRA 槽位」，要到 inject_and_submit 才决定：
    有明星 LoRA 就启用并注入，没有就由 1.1 步摘除并把下游改连其上游。转换阶段若提前摘掉，LoRA 就无处可注入。
    通用的「按前端规则处理静音 / Bypass」转换在 scripts/webui/workflow_convert_lib.py（WebUI 转换接口使用），不要混用。

    已知限制（稳定版工作流均不涉及；换用含下列内容的工作流前需先处理，否则转换结果不能直接提交）：
    - 不展开前端专用节点：Reroute、PrimitiveNode、Get/SetNode、子图（definitions.subgraphs）会被当成普通节点输出，
      ComfyUI 后端不认识这些类型
    - 判断 widget 的类型清单是写死的：未连线且类型不在清单里的 socket 输入（如 CLIP_VISION / SAMPLER / SIGMAS）
      会被误当作 widget，占用一个 widgets_values 位置，造成后面的值错位
    - UI 专用控件（如 control_after_generate）会作为多余输入保留；ComfyUI 后端会忽略未声明的输入，无害
    """
    nodes = {str(n["id"]): n for n in workflow_data.get("nodes", [])}
    links = workflow_data.get("links", [])

    # 构建 link 索引: link_id → (源节点ID, 源输出槽位)；link 格式 [id, 源节点, 源槽位, 目标节点, 目标槽位, 类型]
    link_index = {}
    for link in links:
        if len(link) >= 6:
            lid, src_nid, src_slot, tgt_nid, tgt_slot, ltype = link
            link_index[lid] = (str(src_nid), src_slot)

    api = {}
    for nid_str, node in nodes.items():
        class_type = node.get("class_type", node.get("type", ""))
        if class_type in {"MarkdownNote", "Note", "Label (rgthree)"}:
            continue
        inputs = {}
        input_defs = node.get("inputs", [])
        wv = node.get("widgets_values", [])

        # 部分节点的 widgets_values 是 dict（键即 widget 名），直接展开
        if isinstance(wv, dict):
            for wk, wv_val in wv.items():
                if wv_val is not None:
                    inputs[wk] = wv_val
            wv = []

        widget_idx = 0
        for inp in input_defs:
            if not isinstance(inp, dict):
                continue
            name = inp.get("name", "")
            link_id = inp.get("link")
            # 声明了 widget 键，或类型不在常见 socket 类型清单里，都视为 widget（清单外的 socket 类型会被误判，见函数文档）
            is_widget = "widget" in inp or inp.get("type") not in ["MODEL", "CLIP", "VAE", "LATENT", "IMAGE", "CONDITIONING", "MASK", "INT", "FLOAT", "STRING"]

            if link_id is not None and link_id in link_index:
                # 连线输入 -> [src_node, src_slot]
                src_nid, src_slot = link_index[link_id]
                inputs[name] = [src_nid, src_slot]
                if is_widget:
                    widget_idx += 1
            elif is_widget and isinstance(wv, list) and widget_idx < len(wv):
                val = wv[widget_idx]
                # 跳过种子控制值（randomize/fixed 等，仅前端使用），改取下一个 widgets_values
                if isinstance(val, str) and val.lower() in RGTHREE_CONTROLS:
                    widget_idx += 1
                    if widget_idx < len(wv):
                        val = wv[widget_idx]
                widget_idx += 1
                if val is not None:
                    inputs[name] = val
            elif is_widget:
                inputs[name] = ""

        # 兜底补齐尚未填入的 widget：先用 widgets_values_named（具名），再用 WIDGET_NAMES（按位置）
        wvn = node.get("widgets_values_named")
        if isinstance(wvn, dict):
            for k, val in wvn.items():
                if k not in inputs and val is not None:
                    inputs[k] = val
        known_names = WIDGET_NAMES.get(class_type, [])
        for i, name in enumerate(known_names):
            if name not in inputs and i < len(wv):
                val = wv[i]
                if val is not None:
                    inputs[name] = val
        for i in range(widget_idx, len(wv)):
            if i < len(known_names) and known_names[i] not in inputs:
                val = wv[i]
                if val is not None:
                    inputs[known_names[i]] = val

        api[nid_str] = {"class_type": class_type, "inputs": inputs}

    return api


def inject_and_submit(cfg: dict, prompt_text: str, lora_file: str = None, seed: int = None, width: int = None, height: int = None):
    """加载工作流 → UI 格式转 API 格式（API 格式直接使用）→ 按 config 注入各类参数 → POST /prompt，返回 prompt_id。

    注入顺序与规则（各步均由 cfg 里的节点 ID 列表限定作用范围，列表里没有的节点一概不动）：
      0.5 明星 LoRA 与目标工作流架构对齐（见 role_resolver.resolve_lora_for_workflow）
      1   UI→API 转换
      1.1 无明星 LoRA 且 lora_input_key=lora_name 时，摘除 lora_nodes 里未配置 static_loras 的
          LoraLoader / LoraLoaderModelOnly 节点，并把下游改连其上游（Power Lora Loader 空槽天然直通，不动）
      1.5 prompt 含纹身但缺皮肤融合词时自动补齐
      2   prompt 写入 prompt_nodes 的 text
      2.5 filename_prefix 写入所有 SaveImage
      2.6 node_input_overrides：按节点 ID 覆盖任意输入（LoRA 强度 / CFG / 采样器等）
      3   LoRA 注入（lora_nodes；static_loras 里的节点用固定路径，其余用明星 LoRA）；权重文件不存在直接退出
      4   负面词写入 negative_nodes
      5   种子写入 seed_nodes（并可按 default_steps 覆盖 steps）
      5.5 画幅写入 size_nodes（未传则用 default_width/default_height；没有 size_nodes 时自动找含 width+height 的节点）
      6   POST /prompt；非 200 直接退出
    """
    with open(resolve_workflow_path(cfg.get("workflow_path"))) as f:
        data = json.load(f)

    # 0.5 明星 LoRA 与目标工作流架构对齐（zi <-> krea2 同名自动重映射，异构缺失显式阻断）
    if lora_file:
        wf_identity = cfg.get("_workflow_id") or cfg.get("name") or ""
        try:
            lora_file = role_resolver.resolve_lora_for_workflow(lora_file, wf_identity)
        except ValueError as exc:
            print(f"❌ {exc}", file=sys.stderr)
            sys.exit(1)

    # 1. UI→API 格式转换
    if "nodes" in data and "links" in data:
        api = convert_ui_to_api(data)
    else:
        api = data

    # 1.1 素人无人物包时，仅摘除静态挂载类明星 LoRA 节点（LoraLoader / LoraLoaderModelOnly，如 Krea@23），
    #     将下游连回其上游；Power Lora Loader (rgthree) 空槽天然直通，原样保留。
    if not lora_file and cfg.get("lora_input_key", "LORA_1") == "lora_name":
        static_loras_cfg = cfg.get("static_loras") or {}
        for nid in cfg.get("lora_nodes") or []:
            nid_str = str(nid)
            if nid_str in static_loras_cfg or nid_str not in api:
                continue
            cls_name = api[nid_str].get("class_type")
            if cls_name not in {"LoraLoader", "LoraLoaderModelOnly"}:
                continue
            node_in = api[nid_str].get("inputs") or {}
            up_model = node_in.get("model")
            up_clip = node_in.get("clip")
            for other in api.values():
                other_in = other.get("inputs")
                if not isinstance(other_in, dict):
                    continue
                for k, v in list(other_in.items()):
                    if isinstance(v, list) and len(v) == 2 and str(v[0]) == nid_str:
                        if int(v[1]) == 0 and up_model is not None:
                            other_in[k] = up_model
                        elif int(v[1]) == 1 and up_clip is not None:
                            other_in[k] = up_clip
            del api[nid_str]


    # 1.5. 自动注入纹身皮肤融合词（有纹身但缺融合词时补齐）
    TATTOO_FUSION = (
        "realistic tattoo, ink embedded in dermis, "
        "beneath skin surface, follows body contours, "
        "pores visible through ink"
    )
    FUSION_SIGNALS = [
        "realistic tattoo", "ink embedded in dermis",
        "beneath skin surface", "follows body contour",
        "slightly faded edge", "pores visible through ink"
    ]
    if re.search(r'\b(tattoo|tattooed|branded.*skin|brand mark|hand-poked|irezumi|ink.*dermis|ink.*tattoo)', prompt_text, re.IGNORECASE):
        if sum(1 for s in FUSION_SIGNALS if s in prompt_text.lower()) < 2:
            prompt_text = prompt_text.rstrip() + ", " + TATTOO_FUSION
            logging.info("tattoo auto-inject: appended skin fusion words")

    # 2. 注入 prompt
    for nid in cfg["prompt_nodes"]:
        nid_str = str(nid)
        if nid_str in api:
            api[nid_str]["inputs"]["text"] = prompt_text

    # 2.5 注入 filename_prefix（确保 wait_for_result / rename / deliver 能找到正确文件）
    filename_prefix = cfg.get("filename_prefix")
    if filename_prefix:
        for nid_str, node in api.items():
            if node.get("class_type") == "SaveImage":
                node.setdefault("inputs", {})["filename_prefix"] = filename_prefix

    # 2.6 config 节点输入覆盖（例如 workflow 内置 LoRA 强度、CFG、采样器参数等）
    for nid_str, overrides in (cfg.get("node_input_overrides") or {}).items():
        nid_key = str(nid_str)
        if nid_key in api and isinstance(overrides, dict):
            api[nid_key].setdefault("inputs", {}).update(overrides)

    # 3. 注入 LoRA
    lora_dir = cfg.get("lora_subdir", "girls_like_zi")
    lora_input_key = cfg.get("lora_input_key", "LORA_1")
    static_loras = cfg.get("static_loras", {})
    has_any_lora = bool(lora_file or static_loras)

    if has_any_lora:
        for nid in cfg.get("lora_nodes", []):
            nid_str = str(nid)
            if nid_str not in api:
                continue

            lora_path = None
            if nid_str in static_loras:
                # 静态 LoRA（如皮肤细节）：始终使用 config 里写死的路径，不受明星 LoRA 影响
                lora_path = static_loras[nid_str]
            elif lora_file:
                # 明星 LoRA：统一落到 lora_subdir 下，支持带路径 / 带后缀 / 纯名称三种写法
                if "/" in lora_file:
                    lora_name = os.path.basename(lora_file)
                    lora_path = f"{lora_dir}/{lora_name}"
                elif lora_file.endswith('.safetensors'):
                    lora_path = f"{lora_dir}/{lora_file}"
                else:
                    lora_path = f"{lora_dir}/{lora_file}.safetensors"

            if not lora_path:
                continue

            disk_lora = Path(COMFYUI_DIR) / "models" / "loras" / lora_path
            if not disk_lora.is_file():
                print(f"❌ LoRA 权重文件不存在: {disk_lora}", file=sys.stderr)
                sys.exit(1)

            if lora_input_key == "lora_name":
                # LoraLoader / LoraLoaderModelOnly：子目录相对 models/loras
                api[nid_str]["inputs"]["lora_name"] = lora_path
                if "strength_model" in api[nid_str].get("inputs", {}) or api[nid_str].get("class_type") == "LoraLoaderModelOnly":
                    api[nid_str]["inputs"]["strength_model"] = 1.0
            else:
                # Z-Image PowerLoraLoader 格式：LORA_1 dict
                api[nid_str]["inputs"]["LORA_1"] = {
                    "on": True,
                    "lora": lora_path,
                    "strength": 1.0
                }

    # 4. 注入负面词
    for nid in cfg.get("negative_nodes", []):
        nid_str = str(nid)
        if nid_str in api:
            api[nid_str]["inputs"]["text"] = cfg.get("negative_text", "")

    # 5. 随机种子 + 默认 steps
    seed_val = seed if seed else random.randint(1, 2**48 - 1)
    default_steps = cfg.get("default_steps")
    if default_steps:
        for nid in cfg.get("seed_nodes", []):
            nid_str = str(nid)
            if nid_str in api and "steps" in api[nid_str].get("inputs", {}):
                api[nid_str]["inputs"]["steps"] = int(default_steps)
    seed_type = cfg.get("seed_type", "rgthree")
    for nid in cfg.get("seed_nodes", []):
        nid_str = str(nid)
        if nid_str in api:
            if seed_type == "flux":
                # FluxSamplerParams+ seed 是 string widget
                api[nid_str]["inputs"]["seed"] = str(seed_val)
            else:
                api[nid_str]["inputs"]["seed"] = seed_val

    # 5.5 注入画幅（未显式传入时，使用 config 默认尺寸）
    if not width and not height:
        width = cfg.get("default_width")
        height = cfg.get("default_height")

    if width and height:
        size_nodes = [str(n) for n in cfg.get("size_nodes", [])]
        injected = False
        if not size_nodes:
            size_nodes = [nid for nid, node in api.items()
                         if isinstance(node, dict)
                         and isinstance(node.get("inputs"), dict)
                         and "width" in node["inputs"] and "height" in node["inputs"]]
        for nid_str in size_nodes:
            if nid_str in api and "width" in api[nid_str].get("inputs", {}) and "height" in api[nid_str].get("inputs", {}):
                api[nid_str]["inputs"]["width"] = int(width)
                api[nid_str]["inputs"]["height"] = int(height)
                injected = True
        if injected:
            log.info(f"SIZE | {width}x{height}")
            print(f"📐 画幅: {width}x{height}")
        else:
            log.warning(f"SIZE_UNSUPPORTED | requested={width}x{height} workflow={cfg.get('name','?')}")
            print(f"⚠️ 工作流未找到可注入的 width/height 节点，画幅请求 {width}x{height} 未生效")

    # 6. 提交
    payload = {"prompt": api, "client_id": "cu-draw-card"}
    resp = requests.post(f"{API}/prompt", json=payload, timeout=10)

    if resp.status_code != 200:
        print(f"❌ 提交失败: {resp.status_code} {resp.text[:300]}", file=sys.stderr)
        sys.exit(1)

    pid = resp.json().get("prompt_id")
    log.info(f"SUBMIT | pid={pid} prompt_hash={prompt_hash(prompt_text)}")
    print(f"✅ PID: {pid}")
    return pid


def _tail_lines(path: Path, limit: int = 80) -> list[str]:
    """读取文件末尾最多 limit 行；文件不存在或无法读取时返回空列表。"""
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as f:
            return list(deque(f, maxlen=limit))
    except Exception:
        return []


def detect_recent_output_dir_interrupt(output_dir: str) -> bool:
    """超时分类用：ComfyUI 日志（user/comfyui_8188.log）最近 120 行里，是否同时出现
    `Interrupted system call`、该输出目录路径和 `save_images`，即保存图片时被系统中断。"""
    comfy_log = Path(COMFYUI_DIR) / "user/comfyui_8188.log"
    lines = _tail_lines(comfy_log, 120)
    if not lines:
        return False
    blob = "".join(lines)
    return (
        "Interrupted system call" in blob
        and output_dir in blob
        and "save_images" in blob
    )


def wait_for_result(pid: str, output_dir: str, filename_prefix: str, timeout: int = 3600, done_file: str = str(TMP_DIR) + "/cu-draw-card-done.json"):
    """每 10s 轮询 /history/{pid}，直到图片真正落到 output_dir，再写 DONE 标记并返回图片路径。

    判定出图：history completed 且 outputs 里有 images，且 output_dir 下存在以 filename_prefix 开头的对应文件。
    DONE 标记 JSON 含 file / filename / prompt_id / seed / done_at / elapsed_min（走搜救路径时另有 fallback=true）。

    异常（RuntimeError，由 main 决定是否重试）：
    - output_dir_interrupted：保存目录阶段被系统中断（Interrupted system call），main 会自动重试
    - comfyui_execution_error: <原因>：节点执行失败，立即退出不空等
    - comfyui_completed_without_outputs：执行完成但没有任何输出
    - comfyui_died：连续连接 ComfyUI 失败超过 6 次（约 1 分钟）
    - timeout：超过 timeout 秒（默认 1 小时）仍未出图
    """
    start = time.time()
    last_progress_mark = 0
    seen_outputs_without_file = False
    outputs_seen_at = None          # 首次检测到 OUTPUTS_SEEN_WAIT_FILE 的时间
    consecutive_connection_failures = 0
    log.info(f"WAIT_START | pid={pid} timeout={timeout}s output_dir={output_dir} prefix={filename_prefix}")
    while time.time() - start < timeout:
        elapsed = int(time.time() - start)
        if elapsed >= last_progress_mark + 60:
            print(f"  ⏳ {elapsed}s...")
            last_progress_mark = elapsed
        try:
            h = requests.get(f"{API}/history/{pid}", timeout=5).json()
            consecutive_connection_failures = 0
            if pid in h:
                status = h[pid].get("status", {})
                completed = status.get("completed", False)
                status_str = status.get("status_str", "")
                messages = status.get("messages", [])
                # ── 错误早退：Comfy 节点级失败（如 SaveImage EINTR）时 completed=false，
                #    不再空等；Interrupted 映射为 output_dir_interrupted 以走渐进重试。
                err_msgs = [m for m in messages if isinstance(m, list) and len(m) > 1 and m[0] == "execution_error"]
                if status_str == "error" or err_msgs:
                    err_details = (err_msgs[0][1].get("exception_message", "Unknown ComfyUI Error") if err_msgs else f"status_str={status_str}")
                    log.error(f"COMFYUI_NODE_ERROR | pid={pid} completed={completed} status_str={status_str} error={err_details}")
                    if "Interrupted system call" in str(err_details):
                        raise RuntimeError("output_dir_interrupted")
                    raise RuntimeError(f"comfyui_execution_error: {err_details}")
                if completed:

                    if "outputs" in h[pid]:
                        found_output_entry = False
                        for node_id, output in h[pid]["outputs"].items():
                            if "images" in output:
                                found_output_entry = True
                                for img in output["images"]:
                                    name = img.get("filename", "")
                                    fpath = os.path.join(output_dir, name)
                                    if os.path.exists(fpath) and name.startswith(filename_prefix):
                                        elapsed_min = int((time.time() - start) / 60)
                                        log.info(f"DONE | pid={pid} file={name} elapsed_min={elapsed_min}")
                                        print(f"\n✅ {name}\n📁 {fpath}\n⏱️ {elapsed_min}min")
                                        seed_val = None
                                        try:
                                            prompt_nodes = h[pid].get("prompt", [])
                                            if isinstance(prompt_nodes, list) and len(prompt_nodes) > 2:
                                                api_nodes = prompt_nodes[2]
                                                for nid, node in api_nodes.items():
                                                    s = node.get("inputs", {}).get("seed")
                                                    if s is not None:
                                                        seed_val = s
                                                        break
                                        except Exception:
                                            pass

                                        marker = {
                                            "file": fpath,
                                            "filename": name,
                                            "prompt_id": pid,
                                            "seed": seed_val,
                                            "done_at": time.time(),
                                            "elapsed_min": elapsed_min
                                        }
                                        os.makedirs("/tmp/cu-card", exist_ok=True)
                                        with open(done_file, "w") as mf:
                                            json.dump(marker, mf)
                                        log.info(f"DONE_MARKER | pid={pid} done_file={done_file}")
                                        return fpath

                        if found_output_entry and not seen_outputs_without_file:
                            log.warning(f"OUTPUTS_SEEN_WAIT_FILE | pid={pid} output_dir={output_dir} prefix={filename_prefix}")
                            seen_outputs_without_file = True
                            outputs_seen_at = time.time()

                        # ── 搜救：history 已有输出但 output_dir 里 60s 仍无文件时，改到 {COMFYUI_DIR}/output 找，
                        #    找到后拷回 output_dir（两者同目录则直接使用）；找不到则重置计时继续等 ──
                        if seen_outputs_without_file and outputs_seen_at and (time.time() - outputs_seen_at) > 60:
                            comfy_output = os.path.join(COMFYUI_DIR, "output")
                            log.warning(f"FALLBACK_TRIGGERED | pid={pid} searching in {comfy_output}")
                            print(f"\n⚠️ 主输出目录 60s 未出现文件，触发搜救，搜索 ComfyUI 本地目录...")
                            expected_files = set()
                            for node_id, output in h[pid]["outputs"].items():
                                if "images" in output:
                                    for img in output["images"]:
                                        name = img.get("filename", "")
                                        if name:
                                            expected_files.add(name)
                            candidates = []
                            if os.path.isdir(comfy_output):
                                rescue_time_limit = (outputs_seen_at - 10) if outputs_seen_at else start
                                for f in expected_files:
                                    src_path = os.path.join(comfy_output, f)
                                    if os.path.exists(src_path) and os.path.getmtime(src_path) >= rescue_time_limit:
                                        candidates.append(f)
                                # Fallback to prefix matching if exact files not found
                                if not candidates:
                                    candidates = [
                                        f for f in os.listdir(comfy_output)
                                        if f.startswith(filename_prefix) and f.endswith(".png")
                                        and os.path.getmtime(os.path.join(comfy_output, f)) >= rescue_time_limit
                                    ]
                            candidates = sorted(
                                candidates,
                                key=lambda f: os.path.getmtime(os.path.join(comfy_output, f)),
                                reverse=True
                            )

                            if candidates:
                                src = os.path.join(comfy_output, candidates[0])
                                # 若主目录与 Comfy output 不同，拷到主目录；否则直接用源路径
                                dst = os.path.join(output_dir, candidates[0])
                                if os.path.abspath(src) != os.path.abspath(dst):
                                    import shutil
                                    os.makedirs(output_dir, exist_ok=True)
                                    shutil.copy2(src, dst)
                                else:
                                    dst = src
                                elapsed_min = int((time.time() - start) / 60)
                                log.info(f"FALLBACK_DONE | pid={pid} src={src} dst={dst} elapsed_min={elapsed_min}")
                                print(f"✅ [搜救] {candidates[0]}\n📁 {dst}\n⏱️ {elapsed_min}min")
                                seed_val = None
                                try:
                                    prompt_nodes = h[pid].get("prompt", [])
                                    if isinstance(prompt_nodes, list) and len(prompt_nodes) > 2:
                                        api_nodes = prompt_nodes[2]
                                        for nid, node in api_nodes.items():
                                            s = node.get("inputs", {}).get("seed")
                                            if s is not None:
                                                seed_val = s
                                                break
                                except Exception:
                                    pass
                                marker = {
                                    "file": dst,
                                    "filename": candidates[0],
                                    "prompt_id": pid,
                                    "seed": seed_val,
                                    "done_at": time.time(),
                                    "elapsed_min": elapsed_min,
                                    "fallback": True
                                }
                                os.makedirs("/tmp/cu-card", exist_ok=True)
                                with open(done_file, "w") as mf:
                                    json.dump(marker, mf)
                                log.info(f"FALLBACK_MARKER | pid={pid} done_file={done_file}")
                                return dst
                            else:
                                log.error(f"FALLBACK_NOT_FOUND | pid={pid} comfy_output={comfy_output}")
                                print(f"❌ [Fallback] ComfyUI 本地 output 目录也未找到 {filename_prefix}*.png，继续等待...")
                                outputs_seen_at = time.time()  # 重置，避免每 10s 重复搜索

                    else:
                        log.error(f"COMFYUI_COMPLETED_WITHOUT_OUTPUTS | pid={pid}")
                        raise RuntimeError("comfyui_completed_without_outputs")
        except (requests.exceptions.RequestException, ValueError) as e:
            consecutive_connection_failures += 1
            log.warning(f"CONNECTION_FAILURE | err={e} count={consecutive_connection_failures}")
            if consecutive_connection_failures > 6:
                log.error("COMFYUI_DIED | consecutive connection failures exceeded limit")
                raise RuntimeError("comfyui_died")
        time.sleep(10)

    reason = "timeout"
    if detect_recent_output_dir_interrupt(output_dir):
        reason = "output_dir_interrupted"
        log.error(f"TIMEOUT_INTERRUPT_SAVE | pid={pid} output_dir={output_dir}")
    else:
        log.error(f"TIMEOUT | pid={pid} elapsed={time.time()-start:.0f}s")
    raise RuntimeError(reason)


def main():
    """命令行入口：--pick-celebrity 仅抽签并输出 JSON；否则注入并提交，等待出图（失败按 wait_for_result 的异常分类退出）。"""
    p = argparse.ArgumentParser(description="cu-draw-card v3.2")
    p.add_argument("--pick-celebrity", action="store_true", help="只抽明星并输出 JSON，不渲染（配合 --model-type / --lora / --trigger）")
    p.add_argument("--amateur", action="store_true", help="素人卡：忽略 --lora，不挂明星 LoRA；与 --pick-celebrity 同用时输出素人占位 JSON")
    p.add_argument("--lora", help="明星 LoRA 的 key / 文件名；注入前会按目标工作流做架构对齐")
    p.add_argument("--trigger", help="仅 --pick-celebrity 使用：按触发词或姓名在明星池里查找")
    p.add_argument("--prompt", help="直接传 prompt 文本；与 --prompt-file 二选一，同时传时以 --prompt 为准")
    p.add_argument("--prompt-file", help="从文件读取 prompt（cu-worker.sh 的调用方式）")
    p.add_argument("--model-type", dest="model_type", default="auto", choices=["auto","z","krea2","flux"],
                        help="z=Z-Image, krea2=Krea 人物包, flux=Flux GGUF, auto=跟工作流走")
    p.add_argument("--mode", default=get_default_workflow_name(),
                        help="工作流 ID 或别名（默认取 config 的 default_workflow）")
    p.add_argument("--seed", type=int, default=None,
                        help="指定种子（不传则随机）")
    p.add_argument("--width", type=int, default=None,
                        help="指定输入工作流宽度（仅工作流支持时生效；需与 --height 同时传）")
    p.add_argument("--height", type=int, default=None,
                        help="指定输入工作流高度（仅工作流支持时生效；需与 --width 同时传）")

    args = p.parse_args()

    if args.pick_celebrity and args.amateur:
        print(json.dumps({
            "celebrity": "女大学生",
            "lora": None,
            "model_type": 'flux' if args.model_type == 'flux' else 'z',
            "trigger": None,
            "instruction": "根据场景匹配身份职业与穿搭，体型由引擎盲盒托管（{{BODY}}），裸露档位严格按 director.exposure_mode 可选集合分类执行"
        }, ensure_ascii=False))
        return

    if args.pick_celebrity:
        lora, name, trig, mtype = pick_celebrity(args)
        log.info(f"CELEBRITY | name={name} lora={lora} trigger={trig} model={mtype}")
        print(json.dumps({"celebrity":name,"lora":lora,"trigger":trig,"model_type":mtype}, ensure_ascii=False))
        return

    prompt_text = args.prompt or (open(args.prompt_file).read().strip() if args.prompt_file else None)
    if not prompt_text:
        print("❌ 需要 --prompt 或 --prompt-file", file=sys.stderr); sys.exit(1)

    lora_file = args.lora
    if args.amateur:
        log.info("MODE | amateur")
        lora_file = None

    try: requests.get(f"{API}/system_stats", timeout=5)
    except Exception:
        log.warning("COMFYUI_DOWN | attempting auto-start")
        print("⚠️ ComfyUI 未启动，尝试启动...")
        os.system(f"bash {Path(__file__).resolve().parent / 'comfyui-start.sh'} start")
        
        started = False
        for i in range(1, 7):
            time.sleep(5)
            try:
                requests.get(f"{API}/system_stats", timeout=5)
                started = True
                log.info(f"COMFYUI_AUTO_START_SUCCESS | connected after {i*5}s")
                break
            except Exception:
                log.warning(f"COMFYUI_AUTO_START_WAIT | elapsed {i*5}s, retrying...")
                
        if not started:
            log.error("COMFYUI_START_FAILED")
            print("❌ ComfyUI 启动失败，连接超时", file=sys.stderr)
            sys.exit(1)

    # 选择工作流：--mode 显式指定了非默认值就用它；否则 --model-type=flux 或 LoRA 属于 Flux 池（key 在 Flux 明星池 / 前缀 girlslikeflux_）时走 flux；
    # 其余用 --mode（默认即 default_workflow）
    default_mode = get_default_workflow_name()
    if args.mode and args.mode != default_mode:
        mode = args.mode
    else:
        is_flux_lora = False
        if args.lora:
            if args.lora in FLUX_CELEBRITY_MAP or args.lora.startswith('girlslikeflux_'):
                is_flux_lora = True
        if args.model_type == 'flux' or is_flux_lora:
            mode = 'flux'
        else:
            mode = args.mode
    cfg = load_config(mode)
    log.info(f"CONFIG | mode={mode} workflow={cfg['name']}")
    print(f"🔗 工作流: {cfg['name']}")
    if lora_file:
        log.info(f"LORA | {lora_file}")
        print(f"🔗 LoRA: {lora_file}")
    print(f"📝 prompt: {prompt_text[:100]}{'...' if len(prompt_text)>100 else ''}\n")

    done_file = os.environ.get("DONE_FILE", str(TMP_DIR) + "/cu-draw-card-done.json")
    output_dir = os.path.expanduser(GLOBAL_CONFIG.get("output_dir") or cfg.get("output_dir") or "~/Downloads/draw_things")
    prefix = cfg.get("filename_prefix", "Moody")

    # 最多提交 4 次（即最多自动重试 3 次），且只有「保存输出目录被系统中断」才重试，重试间隔 attempt*5 秒；
    # 其余失败（节点报错 / 无输出 / 超时 / ComfyUI 挂掉）直接退出，交给 cu-worker.sh 与队列处理
    max_attempts = 4
    for attempt in range(1, max_attempts + 1):
        pid = inject_and_submit(cfg, prompt_text, lora_file, args.seed, args.width, args.height)
        try:
            wait_for_result(pid, output_dir, prefix, done_file=done_file)
            print("\n⏸️  冷却 30s...")   # 出图成功后固定停顿，避免下一张任务背靠背抢占 GPU
            time.sleep(30)
            return
        except RuntimeError as e:
            reason = str(e)
            if attempt < max_attempts and reason == "output_dir_interrupted":
                retry_delay = attempt * 5
                log.warning(f"AUTO_RETRY_SAVE_INTERRUPT | pid={pid} attempt={attempt}/{max_attempts-1} delay={retry_delay}s")
                print(f"⚠️ 输出目录保存阶段被系统中断，自动重试第 {attempt} 次，间隔 {retry_delay} 秒...", file=sys.stderr)
                time.sleep(retry_delay)
                continue
            if reason == "output_dir_interrupted":
                print("❌ 保存图片到输出目录时被系统中断，已达最大重试次数", file=sys.stderr)
                sys.exit(42)
            elif reason.startswith("comfyui_execution_error:"):
                err_msg = reason.split(":", 1)[1].strip()
                print(f"❌ ComfyUI 执行出错: {err_msg}", file=sys.stderr)
                sys.exit(1)
            elif reason == "comfyui_completed_without_outputs":
                print("❌ ComfyUI 运行完成但未生成任何输出图片", file=sys.stderr)
                sys.exit(1)
            else:
                print("❌ 超时", file=sys.stderr)
                sys.exit(1)


if __name__ == "__main__":
    main()


# ─── 添加节点 / 修改 workflow 规则 ──────────────────────────
# 节点变更在 ComfyUI GUI 里操作并保存 JSON；常规内置节点不需要改 Python 代码，转换器会自动对齐。
# 但本脚本只按 config 里登记的节点 ID 注入参数，所以「新增 / 删除 / 换节点」后必须同步 config。
# 转换器的能力边界见 convert_ui_to_api 文档：Reroute / PrimitiveNode / Get·SetNode / 子图不受支持，稳定版工作流请保持只用普通节点；
# 静态 LoRA 槽位用 Bypass 节点表示（转换阶段有意保留，注入阶段再决定启用或摘除）。
#
# 新增 LoRA 节点（Power Lora Loader / LoraLoader）：
#   1. ComfyUI 里加入节点并连线，保存 workflow JSON 到 {comfyui_dir}/workflows/...
#   2. 打开 `~/.amazingdraw/config.json`（或基底 `card-engine/config/workflows.json`）→ workflows.<name>
#   3. 把新节点的 ID 追加到 `lora_nodes`；`lora_input_key` 按节点类型选（Power Lora Loader=LORA_1，LoraLoader*=lora_name）
#   4. 需要固定挂载的 LoRA（如皮肤细节）写进 `static_loras`；有多套 workflow 时分别同步
#
# 新增 prompt 节点（CLIPTextEncode）：
#   1. ComfyUI 加节点，保存 JSON
#   2. `prompt_nodes` 追加节点 ID（负面词节点登记到 `negative_nodes`）
#
# 新增 seed 节点（rgthree Seed / SeedNode）：
#   1. ComfyUI 加节点，保存 JSON
#   2. `seed_nodes` 追加节点 ID；种子类型不是整数 widget 时用 `seed_type` 声明（如 flux）
#
# 新增尺寸节点（EmptyLatentImage / EmptySD3LatentImage）：
#   `size_nodes` 追加节点 ID；不登记时会自动寻找含 width + height 的节点，工作流有多个时容易写错对象，建议显式登记
#
# 改参数（步数 / CFG / 分辨率等）：
#   1. 直接在 ComfyUI GUI 里改并保存 workflow JSON
#   2. 采样参数需要运行期覆盖的，用 config 的 `node_input_overrides`（按节点 ID 覆盖输入）
#   3. 同步更新工作流说明文档，并让文件名里的步数 / CFG / 分辨率与实际一致
#
# ⚠️ 删除节点后必须清理 stale link：
#   保存 JSON 后检查每个 link_id 是否都存在于 links 数组；残留的旧 link 引用会导致 /prompt 返回 400。
#
# ⚠️ widget 取值有三层来源（见 WIDGET_NAMES 上方注释）：优先读 JSON 里节点自带的 widget 声明；
#   只有声明缺失的节点才按 WIDGET_NAMES 的位置映射兜底，新增节点类型缺参数时在那里补一行即可。
