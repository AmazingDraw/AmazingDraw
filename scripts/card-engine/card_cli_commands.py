#!/usr/bin/env python3
"""
card_cli_commands.py — CLI Commands implementation layer.
Defines all cmd_xxx CLI handlers to keep card_core.py clean and importable.
"""

import argparse
import copy
import json
import random
import re
import subprocess
import os
import sys
from datetime import datetime
from pathlib import Path

# Import variables and helper APIs from card_core.py
from card_core import (
    build_user_constraints,
    auto_fix_card,
    auto_direction_patch_value,
    refresh_display_fields,
    safe_autofix_card_text_fields,
    explain_auto_fix_changes,
    robust_normalize_payload,
    run_single_chain,
    run_chain_resume,
    write_chain_fill_templates,
    CARDS_DIR,
    SLOT_RENDER_ORDER,
    CJK_ALLOWED_SLOTS,
    CJK_CLEAN_TARGET_SLOTS,
    DIRECTION_POOL,
)

# Sibling utility imports
from card_io import (
    ts_id, card_path as resolve_card_path, load_card, save_card,
    set_nested, get_nested, normalize_field_path, sync_scene_metadata_from_slots,
    set_scene_keywords_preserve_name, is_manual_custom_scene_card,
    invalidate_render_cache, card_lock,
)
from card_blind_body import (
    BODY_PLACEHOLDER,
    format_blind_summary_inline,
    format_blind_summary_multiline,
    is_blind_card,
    is_multi_blind_card,
    mask_text,
    render_multi_blind_body,
    reroll_card_blind_body,
    reveal_body,
    reveal_render_prompt,
    strip_unauthorized_body_words,
)


def _ai_fill_lock_hint(card=None, *, celebrity=False, indent=""):
    """扫库禁令始终打印；盲盒托管句只给真正进盲盒的卡。"""
    prefix = f"{indent}🔒 [AI 提示] 严禁 grep 扫库检索配置！"
    if celebrity or (isinstance(card, dict) and not is_blind_card(card)):
        return prefix
    return f"{prefix}体型已由盲盒托管，直接按模板进行 fill 填槽即可。"


from card_scene_router import (
    scene_requests_sm_theme, scene_requests_workplace_theme,
    scene_requests_school_theme, scene_requests_medical_theme, scene_requests_general_theme,
    scene_requests_special_theme, scene_requests_perspective_theme, scene_requests_ancient_theme,
    is_pure_scene_theme_classifier,
    infer_semantic_route_flags,
    resolve_scene_by_label_from_libraries, resolve_library_fields, pick_scene_for_create,
    infer_multi_subject_layout,
)
from card_validation import (
    strip_ansi,
    summarize_check_output,
    _contains_any,
    has_cjk,
    validation_binding_mismatches,
)
from card_identity import (
    _get_identity_group, _normalize_manual_identity, _pick_identity_and_profile,
    infer_profile_constraint_from_text,
)
from card_config import (
    SCRIPT_DIR,
    get_default_workflow_name,
    normalize_workflow_name,
    load_workflow_config,
    load_workflow_defaults,
    resolve_aspect_presets,
    load_system_config,
    load_direction_map,
    load_validation_rules,
    describe_default_workflow,
    set_default_workflow,
)

def run_script(script_name, *args, **kwargs):
    """调用同目录脚本（当前解释器；强制子进程 UTF-8 输出后再按 utf-8 解码）"""
    script = SCRIPT_DIR.parent / script_name
    if not script.exists():
        # 发行版 native/*.so 位于 card_engine_core/native/，回退到发行树根 scripts/
        alt = SCRIPT_DIR.parent.parent / "scripts" / script_name
        if alt.exists():
            script = alt
    cmd = [sys.executable, str(script)] + list(args)
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=kwargs.get("timeout", 30),
        env=env,
    )
    if result.returncode != 0 and kwargs.get("check", True):
        err = result.stderr or ""
        print(f"⚠️  {script_name} 失败: {err[:200]}")
    return (result.stdout or "").strip()

def _find_bash_bin() -> str:
    try:
        scripts_root = str(SCRIPT_DIR.parent)
        if scripts_root not in sys.path:
            sys.path.insert(0, scripts_root)
        from amazingdraw_paths import find_bash
        return find_bash()
    except Exception:
        return "bash"


def run_bash(script_name, *args, input_str=None, env=None):
    """调用同目录 bash 脚本；env 可注入 PERSPECTIVE_KEY 等旁路标记。"""
    import os as _os
    script = SCRIPT_DIR.parent / script_name
    cmd = [_find_bash_bin(), str(script)] + list(args)
    run_env = _os.environ.copy()
    if env:
        run_env.update(env)
    result = subprocess.run(
        cmd,
        input=input_str or None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        env=run_env,
    )
    return result

from card_record import (
    meaningful_card_name, auto_record_recommendations,
    remember_user_input, parse_patch_user_input, write_record,
)





def cmd_create(args):
    """创建新卡面骨架(解析 scene + subject + profile；旧词库仅作可选参考)"""
    print("🎴 创建卡面...\n")

    from card_core import initialize_new_card, get_role_hint
    card, path, is_custom_person, is_custom_scene = initialize_new_card(args)

    # 输出摘要
    print(f"\n{'='*50}")
    print(f"  🎴 {card['card_id']}")
    print(f"  模式: {args.mode}")
    print(f"  场景: {card['scene']['name']}")
    print(f"  人物: {card['subject']['display_name']}")
    role_hint = get_role_hint(card['subject'].get('display_name', ''))
    if role_hint:
        print(f"  角色参考: {role_hint}")
    if is_blind_card(card):
        if is_multi_blind_card(card):
            n_subj = len((card.get('blind_body') or {}).get('subjects') or [])
            print(f"  体型盲盒 (多人 · {n_subj} 人):")
            for line in format_blind_summary_multiline(card).splitlines():
                print(f"    {line}")
        else:
            print(f"  体型盲盒: {format_blind_summary_inline(card)}")
    if card['subject'].get('lora'):
        print(f"  LoRA: {card['subject']['lora']}")
    secs = card.get('_bundle_sections') or {}
    if secs:
        n_libs = len(secs)
        n_secs = sum(len(v) if isinstance(v, list) else 0 for v in secs.values())
        print(f"  词库参考: {n_libs} 库 / {n_secs} 条可选")
        picks = card.get("_bundle_picks") or []
        if not picks:
            # 旧卡只有 _bundle_pick
            one = card.get("_bundle_pick") or {}
            if isinstance(one, dict) and one.get("zh"):
                picks = [one]
        if picks:
            for pick in picks:
                sec = (pick.get("section") or "").strip()
                print(f"    · {pick.get('lib') or 'lib'}: {sec + ' · ' if sec else ''}{pick.get('zh') or ''}")
        else:
            for lib, names in secs.items():
                if isinstance(names, list) and names:
                    print(f"    · {lib}: {', '.join(names[:6])}{'…' if len(names) > 6 else ''}")
        if card.get('_bundle_sidecar'):
            print(f"  词库旁路: {card['_bundle_sidecar']}")
        print("  → fill 可将 guidance.library_bundle 的 1～2 条写入对应槽，也可留空")
    else:
        print("  词库参考: 无")
    if is_custom_scene:
        print(f"\n  💡 [SYSTEM TIPS] 场景「{card['scene']['name']}」为库外场景，请在 fill 写入英文 scene.keywords，尽情发挥，禁止留空。")
    if is_custom_person:
        print(f"\n  💡 [SYSTEM TIPS] 人物「{args.person}」为库外角色，请根据角色特质，尽情发挥，自由大胆。")
    print(_ai_fill_lock_hint(card, indent="  "))
    if getattr(args, 'workflow_mode', None) != 'chain' and card.get('workflow_mode') != 'chain':
        print("  🎬 [摘要展示] present 顶部摘要排除标点后 ≤36 字；theme_zh / lighting_palette_zh / style_recipe_zh 均为 4~8 字短标签。")
    print(f"{'='*50}")

    # 返回 card_id 便于管道
    print(f"\ncard_id={card['card_id']}")
    return card['card_id']

def _apply_director_exposure(card):
    """fill 的 exposure_mode 合法性校验 / 视角绑定 / limit 钳制 / 用户指令直通，并落盘。

    与 render / check / preflight 共用 resolve_card_exposure（同一输入、同一顺序）。
    非法值或「无视角绑定却为空/auto」时打印错误并退出。返回最终模式。
    """
    from card_exposure import (
        VALID_EXPOSURE_MODE,
        persist_perspective_exposure_meta,
        resolve_card_exposure,
    )
    ef = str(card["director"].get("exposure_mode", "")).strip().lower()
    if ef and ef not in VALID_EXPOSURE_MODE and ef != "auto":
        print(f"❌ exposure_mode 值非法: '{ef}'，可选值: {', '.join(sorted(VALID_EXPOSURE_MODE))}")
        sys.exit(1)
    hnr = str(card["director"].get("half_nude_region") or "").strip().lower()
    if hnr and hnr not in ("upper", "lower", "both"):
        print(f"❌ half_nude_region 值非法: '{hnr}'，可选值: both, lower, upper（仅 half_nude 生效）")
        sys.exit(1)
    if hnr:
        card["director"]["half_nude_region"] = hnr
    final, exp_meta = resolve_card_exposure(card, ef or "auto")
    pre_override = exp_meta.get("pre_override_mode")
    if exp_meta.get("source") == "invalid" or pre_override not in VALID_EXPOSURE_MODE:
        # 无视角绑定时仍要求显式合法值（用户指令不替 AI 补空值）
        print(f"❌ exposure_mode 值非法: '{ef or '空'}'，可选值: {', '.join(sorted(VALID_EXPOSURE_MODE))}")
        sys.exit(1)
    if exp_meta.get("user_override"):
        print(f"💡 用户指令裸露直通: {pre_override} -> {final}")
    if final != ef:
        reasons = []
        if exp_meta.get("allowed") and exp_meta.get("source") in (
            "perspective_binding", "explicit_clamped_to_binding"
        ):
            key = exp_meta.get("perspective_key") or "视角"
            reasons.append(f"视角绑定 {key}: {'/'.join(exp_meta.get('allowed') or [])}")
        if exp_meta.get("bypass"):
            reasons.append("绑定场景绕过 exposure_limit")
        elif exp_meta.get("source") == "limit_only" and pre_override != ef:
            reasons.append("exposure_limit 配置")
        reason_txt = "；".join(reasons) if reasons else "自动归一化"
        print(f"💡 自动钳制裸露模式: {ef or '空'} -> {final} ({reason_txt})")
    card["director"]["exposure_mode"] = final
    persist_perspective_exposure_meta(
        card,
        exp_meta,
        scene=card.get("scene") or {},
        seed=card.get("card_id"),
    )
    return final


def cmd_fill(args):
    """填充卡面槽位(AI 导演链输出 → card.json)"""

    def _is_blank(value):
        return value is None or str(value).strip() == ""

    def _missing_fields(mapping, fields):
        return [field for field in fields if _is_blank(mapping.get(field, ""))]

    with card_lock(args.card, owner='fill', timeout=20.0):
        card = load_card(args.card)
        card.setdefault("slots", {})
        card.setdefault("director", {})
        card.setdefault("subject", {})
        card.setdefault("history", [])

        payload = {}
        if getattr(args, 'json_file', None):
            try:
                payload = json.loads(Path(args.json_file).read_text(encoding='utf-8'))
            except Exception as e:
                print(f"❌ 读取 fill JSON 文件失败: {e}")
                sys.exit(1)
        elif getattr(args, 'json_text', None):
            try:
                payload = json.loads(args.json_text)
            except Exception as e:
                print(f"❌ 解析 fill JSON 字符串失败: {e}")
                sys.exit(1)

        # 支持批量模板文件:JSON list 中按 card_id / card 匹配当前卡
        if isinstance(payload, list):
            matched = None
            for item in payload:
                if not isinstance(item, dict):
                    continue
                item_card_id = str(item.get('card_id') or item.get('card') or '').strip()
                if item_card_id == str(args.card).strip():
                    matched = item
                    break
            if matched is None:
                print(f"❌ 批量 fill JSON 中未找到 card_id={args.card} 的条目")
                sys.exit(1)
            payload = matched

        if payload and not isinstance(payload, dict):
            print("❌ fill JSON 必须是对象,或按 card_id 匹配的对象数组")
            sys.exit(1)

        # 智能平移与归一化 payload，彻底阻断 AI 因格式漂移和拼写错误引起的填槽失败
        robust_normalize_payload(payload)

        payload_slots = payload.get('slots', {}) if isinstance(payload.get('slots', {}), dict) else {}
        payload_director = payload.get('director', {}) if isinstance(payload.get('director', {}), dict) else {}
        payload_subject = payload.get('subject', {}) if isinstance(payload.get('subject', {}), dict) else {}
        phase = getattr(args, 'phase', None)
        changed_targets = set()
        explicit_targets = set()
        progress = card.get('_fill_progress', {})
        if not isinstance(progress, dict):
            progress = {}
        progress = dict(progress)
        for phase_name in ('director', 'slots', 'elevation'):
            progress[phase_name] = bool(progress.get(phase_name))

        from trope_runtime import trope_owns_director_field

        required_director = ["intent", "exposure_mode"]
        required_director = [
            f for f in required_director if not trope_owns_director_field(card, f)
        ]
        VALID_EXPOSURE_MODE = {"upper", "lower", "both", "half_nude", "half_covered", "none"}
        required_slots = []
        optional_slots = ['lighting', 'clothing', 'pose', 'expression_gaze', 'style_quality', 'makeup_hair', 'accessories', 'imperfections', 'tattoo', 'props', 'pet', 'liquids']
        required_elevation_director = ['story_elevation_zh', 'lighting_palette_zh', 'style_recipe_zh']

        def _validate_story_elevation_zh(story_zh, errors):
            if not has_cjk(story_zh):
                errors.append("❌ story_elevation_zh 必须为中文（当前非中文）")
            else:
                slen = len(story_zh)
                rules = load_validation_rules()
                min_limit = rules.get("min_story_chars", 60)
                min_tol = rules.get("min_story_tolerance", 60)
                max_limit = rules.get("max_story_chars", 240)
                max_tol = rules.get("max_story_tolerance", 240)
                if slen < min_tol:
                    errors.append(f"❌ story_elevation_zh 过短 (最少{min_limit}字，容错{min_tol}字，当前{slen}字)")
                elif slen > max_tol:
                    errors.append(f"❌ story_elevation_zh 过长 (最多{max_limit}字，容错{max_tol}字，当前{slen}字)")

        def _progress_line():
            return (
                f"📍 当前进度: "
                f"director={'✅' if progress.get('director') else '⬜'} · "
                f"slots={'✅' if progress.get('slots') else '⬜'} · "
                f"elevation={'✅' if progress.get('elevation') else '⬜'}"
            )

        def _next_step_line():
            if not progress.get('director'):
                return "💡 下一步: fill --phase director --card <id> ..."
            if not progress.get('slots'):
                return "💡 下一步: fill --phase slots --card <id> ..."
            if not progress.get('elevation'):
                return "💡 下一步: fill --phase elevation --card <id> ..."
            if card.get('workflow_mode') == 'chain':
                return f"💡 下一步: chain --resume {card.get('card_id', '<id>')}"
            return "💡 下一步: render → present → check → submit"

        if phase == 'slots' and not progress.get('director'):
            print("❌ slots 阶段前置未完成: 必须先执行 fill --phase director --card <id> ...")
            sys.exit(1)
        if phase == 'elevation':
            if not progress.get('director'):
                print("❌ elevation 阶段前置未完成: 必须先完成 director，然后再执行 slots。")
                sys.exit(1)
            if not progress.get('slots'):
                print("❌ elevation 阶段前置未完成: 必须先执行 fill --phase slots --card <id> ...")
                sys.exit(1)

        # 逐槽填充:JSON 先作为基础,显式 CLI 再覆盖
        # 首轮 fill (was_slots_filled=False) 保护创卡预注入槽位不被模板空串意外抹除；
        # 二次重填 (was_slots_filled=True) 或 CLI 显式传空串 (--tattoo "") 则允许清空可选槽位。
        slot_fields = {}
        slots_changed = False
        was_slots_filled = bool(progress.get('slots'))
        clearable_optional_slots = {
            'tattoo', 'accessories', 'imperfections', 'props', 'pet', 'makeup_hair', 'liquids'
        }
        for k in SLOT_RENDER_ORDER:
            val = payload_slots.get(k, None)
            cli_val = getattr(args, k, None)
            slot_fields[k] = cli_val if cli_val is not None else val
        for slot, val in slot_fields.items():
            cli_val = getattr(args, slot, None)
            if is_blind_card(card) and slot in ("clothing", "pose") and val:
                cleaned_val, stripped_words = strip_unauthorized_body_words(str(val))
                if stripped_words:
                    print(f"💡 体型由引擎托管，已从 slots.{slot} 剥离越权体型词: {', '.join(stripped_words[:5])}")
                    val = cleaned_val
            if (
                slot == "style_quality"
                and val
                and (card.get("_trope") or {}).get("id")
            ):
                from trope_runtime import style_quality_keeps_trope_contract
                if not style_quality_keeps_trope_contract(card, str(val)):
                    tname = (card.get("_trope") or {}).get("name") or (card.get("_trope") or {}).get("id")
                    print(f"💡 特色桥段：fill 提交的 style_quality 丢掉【{tname}】契约证据，已保留创卡预填")
                    val = card["slots"].get("style_quality")
            if (
                slot == "pose"
                and val
                and (card.get("_trope") or {}).get("id") == "deepthroat"
            ):
                from trope_runtime import pose_keeps_deepthroat_roll
                ov = card.get("_trope") or {}
                if not pose_keeps_deepthroat_roll(
                    str(val), ov.get("roll") or {}, str(ov.get("variant") or "")
                ):
                    print("💡 特色桥段：fill 提交的 pose 丢掉本次深度或机位证据，已保留创卡预填")
                    val = card["slots"].get("pose")
            if (card.get("_trope") or {}).get("id") == "deepthroat" and slot in (
                "expression_gaze",
                "tattoo",
            ):
                from trope_runtime import keep_deepthroat_engine_slot
                engine_val = keep_deepthroat_engine_slot(card, slot, val)
                if val is not None and str(val) != engine_val:
                    print(f"💡 特色桥段：{slot} 由引擎托管，已保留创卡预填")
                val = engine_val
            allow_clear = (
                slot in clearable_optional_slots
                and val == ""
                and bool(card["slots"].get(slot))
                and (cli_val == "" or (was_slots_filled and slot in payload_slots))
            )
            if (val is not None and val != "") or allow_clear:
                if card["slots"].get(slot) != val:
                    slots_changed = True
                    changed_targets.add(f"slots.{slot}")
                explicit_targets.add(f"slots.{slot}")
                card["slots"][slot] = val
                card["history"].append({
                    "timestamp": datetime.now().isoformat(),
                    "action": "fill_slot",
                    "changes": {slot: str(val)[:80] + ("..." if len(str(val)) > 80 else "")}
                })

        # 额外支持 exposure_clothing 反向泄露剥离（若存在）
        if is_blind_card(card) and payload_slots.get("exposure_clothing"):
            ec_clean, ec_stripped = strip_unauthorized_body_words(str(payload_slots.get("exposure_clothing")))
            if ec_stripped:
                print(f"💡 体型由引擎托管，已从 slots.exposure_clothing 剥离越权体型词: {', '.join(ec_stripped[:5])}")
                card["slots"]["exposure_clothing"] = ec_clean

        # body_shape：create 身份注入为默认；盲盒卡锁定为 {{BODY}} 写保护；非盲盒卡 fill 显式提供则覆盖
        cli_bs_val = getattr(args, "body_shape", None)
        body_shape_val = cli_bs_val if cli_bs_val is not None else payload_slots.get("body_shape", None)
        if is_blind_card(card):
            if is_multi_blind_card(card):
                if not card["slots"].get("body_shape") or "{{BODY" not in str(card["slots"]["body_shape"]):
                    card["slots"]["body_shape"] = render_multi_blind_body(card)
            else:
                card["slots"]["body_shape"] = BODY_PLACEHOLDER
            if body_shape_val is not None:
                bs_str = str(body_shape_val).strip()
                if bs_str and bs_str != card["slots"].get("body_shape"):
                    print("💡 体型由引擎托管，已忽略 fill 传入的 body_shape。")
        elif body_shape_val is not None and str(body_shape_val).strip() != "":
            body_shape_val = str(body_shape_val).strip()
            if card["slots"].get("body_shape") != body_shape_val:
                slots_changed = True
                changed_targets.add("slots.body_shape")
            explicit_targets.add("slots.body_shape")
            card["slots"]["body_shape"] = body_shape_val
            card["history"].append({
                "timestamp": datetime.now().isoformat(),
                "action": "fill_slot",
                "changes": {"body_shape": body_shape_val[:80] + ("..." if len(body_shape_val) > 80 else "")}
            })

        # 场景真相源是 scene.keywords
        # 1) 优先写 payload.scene.keywords / scene_keywords（自定义场景主路径，保名）
        # 2) 兼容废弃 slots.scene_theme / scene_theme
        payload_scene = payload.get('scene') if isinstance(payload.get('scene'), dict) else {}
        explicit_keywords = str(
            (payload_scene or {}).get('keywords')
            or payload.get('scene_keywords')
            or ''
        ).strip()
        legacy_theme = str(payload_slots.get('scene_theme') or payload.get('scene_theme') or '').strip()
        keywords_to_write = explicit_keywords or legacy_theme
        if keywords_to_write:
            preserve = is_manual_custom_scene_card(card) or bool(explicit_keywords)
            if preserve:
                set_scene_keywords_preserve_name(card, keywords_to_write, source='manual-custom-fill' if is_manual_custom_scene_card(card) else 'manual-fill-keywords')
            else:
                sync_scene_metadata_from_slots(card, keywords_to_write)
            changed_targets.add('scene.keywords')
            explicit_targets.add('scene.keywords')
            card["history"].append({
                "timestamp": datetime.now().isoformat(),
                "action": "fill_scene_keywords",
                "changes": {"scene.keywords": keywords_to_write[:80] + ("..." if len(keywords_to_write) > 80 else "")}
            })

        director_fields = [
            "intent", "exposure_mode", "half_nude_region", "style_recipe", "lighting_palette",
            "pose_direction", "makeup_direction", "expression_gaze",
            "focus_detail",
        ]
        director_changed = False
        for f in director_fields:
            val = getattr(args, f"dir_{f}", None)
            if val is None:
                val = payload_director.get(f, None)
            if trope_owns_director_field(card, f):
                if val:
                    print("💡 特色桥段：表情槽由引擎托管，已忽略 director.expression_gaze")
                owned = str((card.get("slots") or {}).get("expression_gaze") or "").strip()
                if owned and not str((card.get("director") or {}).get(f) or "").strip():
                    card["director"][f] = owned
                    director_changed = True
                continue
            if val:
                if card["director"].get(f) != val:
                    director_changed = True
                    changed_targets.add(f"director.{f}")
                explicit_targets.add(f"director.{f}")
                card["director"][f] = val
                card["history"].append({
                    "timestamp": datetime.now().isoformat(),
                    "action": "fill_director",
                    "changes": {f"director.{f}": str(val)[:80] + ("..." if len(str(val)) > 80 else "")}
                })

        subject_changed = False
        for subj_key in ["display_name", "trigger", "archetype"]:
            subj_val = payload_subject.get(subj_key, None)
            if subj_val is not None and str(subj_val).strip() != "":
                if card.setdefault("subject", {}).get(subj_key) != subj_val:
                    subject_changed = True
                    changed_targets.add(f"subject.{subj_key}")
                explicit_targets.add(f"subject.{subj_key}")
                card.setdefault("subject", {})[subj_key] = subj_val
                card["history"].append({
                    "timestamp": datetime.now().isoformat(),
                    "action": "fill_subject",
                    "changes": {f"subject.{subj_key}": str(subj_val)[:80] + ("..." if len(str(subj_val)) > 80 else "")}
                })

        elevation_changed = False
        theme_zh_val = payload.get('theme_zh') if isinstance(payload, dict) else None
        if getattr(args, 'theme_zh', None) is not None:
            theme_zh_val = args.theme_zh
        if theme_zh_val:
            if card.get("theme_zh") != theme_zh_val:
                elevation_changed = True
                changed_targets.add("theme_zh")
            explicit_targets.add("theme_zh")
            card["theme_zh"] = theme_zh_val

        story_elevation_val = payload_director.get('story_elevation')
        if getattr(args, 'dir_story_elevation', None) is not None:
            story_elevation_val = args.dir_story_elevation
        if story_elevation_val:
            if card["director"].get("story_elevation") != story_elevation_val:
                elevation_changed = True
                changed_targets.add("director.story_elevation")
            explicit_targets.add("director.story_elevation")
            card["director"]["story_elevation"] = story_elevation_val

        story_elevation_zh_val = payload.get('story_elevation_zh') or payload_director.get('story_elevation_zh')
        if getattr(args, 'story_elevation_zh', None) is not None:
            story_elevation_zh_val = args.story_elevation_zh
        if getattr(args, 'story_elevation_file', None):
            try:
                story_elevation_zh_val = open(args.story_elevation_file, encoding="utf-8").read().strip()
            except Exception as e:
                print(f"❌ 读取 story_elevation 文件失败: {e}")
                sys.exit(1)
        if story_elevation_zh_val:
            if card["director"].get("story_elevation_zh") != story_elevation_zh_val:
                elevation_changed = True
                changed_targets.add("director.story_elevation_zh")
            explicit_targets.add("director.story_elevation_zh")
            card["director"]["story_elevation_zh"] = story_elevation_zh_val

        for zh_field in ["lighting_palette_zh", "style_recipe_zh"]:
            zh_val = payload_director.get(zh_field)
            cli_val = getattr(args, zh_field, None)
            zh_val = cli_val if cli_val is not None else zh_val
            if zh_val:
                if card["director"].get(zh_field) != zh_val:
                    elevation_changed = True
                    changed_targets.add(f"director.{zh_field}")
                explicit_targets.add(f"director.{zh_field}")
                card["director"][zh_field] = zh_val

        # 补充处理其余中文展示字段（pose_direction_zh / makeup_direction_zh / expression_gaze_zh / intent_zh / focus_detail_zh 等）
        _extra_zh_fields = [
            "intent_zh", "pose_direction_zh", "makeup_direction_zh",
            "expression_gaze_zh", "focus_detail_zh",
        ]
        for zh_field in _extra_zh_fields:
            zh_val = payload_director.get(zh_field)
            cli_val = getattr(args, f"dir_{zh_field}", None)
            zh_val = cli_val if cli_val is not None else zh_val
            if zh_val:
                if card["director"].get(zh_field) != zh_val:
                    director_changed = True
                    changed_targets.add(f"director.{zh_field}")
                explicit_targets.add(f"director.{zh_field}")
                card["director"][zh_field] = zh_val

        def _check_english_fields_cjk(check_director=False, check_slots=False):
            from card_validation import (
                ENGLISH_DIRECTOR_FIELDS,
                format_unquoted_cjk_error,
                normalize_fullwidth_outside_quotes,
            )
            cjk_errs = []
            if check_director:
                # 仅检查旧版 4 个英文 director 字段，绝不触碰 *_zh / intent 等中文导演字段
                for field in ENGLISH_DIRECTOR_FIELDS:
                    raw = str(card["director"].get(field, "") or "").strip()
                    if not raw:
                        continue
                    norm = normalize_fullwidth_outside_quotes(raw)
                    if norm != raw:
                        card["director"][field] = norm
                    err = format_unquoted_cjk_error(f"director.{field}", norm)
                    if err:
                        cjk_errs.append(f"❌ {err}")
            if check_slots:
                for slot_key in CJK_CLEAN_TARGET_SLOTS:
                    raw = str(card["slots"].get(slot_key, "") or "").strip()
                    if not raw:
                        continue
                    norm = normalize_fullwidth_outside_quotes(raw)
                    if norm != raw:
                        card["slots"][slot_key] = norm
                    err = format_unquoted_cjk_error(f"slots.{slot_key}", norm)
                    if err:
                        cjk_errs.append(f"❌ {err}")
            if cjk_errs:
                for msg in cjk_errs:
                    print(msg)
                sys.exit(1)

        if phase == 'director':
            missing = _missing_fields(card["director"], required_director)
            if missing:
                print(f"❌ director 阶段必填字段为空: {', '.join(missing)}")
                sys.exit(1)
            _check_english_fields_cjk(check_director=True)
            # ── exposure_mode 合法性校验 / 视角绑定 / 全局 limit 钳制（与 render/check 同源）──
            ef = _apply_director_exposure(card)
            progress['director'] = True
            if director_changed:
                progress['slots'] = False
                progress['elevation'] = False
            status_lines = [
                "✅ director 阶段完成 (中文导演构思 + exposure_mode)",
            ]
            status_lines.extend([_progress_line(), _next_step_line()])
        elif phase == 'slots':
            missing = _missing_fields(card["slots"], required_slots)
            if missing:
                print(f"❌ slots 阶段必填槽位为空: {', '.join(missing)}")
                sys.exit(1)
            _check_english_fields_cjk(check_slots=True)
            progress['slots'] = True
            filled = sum(1 for s in SLOT_RENDER_ORDER if str(card["slots"].get(s, '')).strip())
            optional_filled = sum(1 for s in optional_slots if str(card["slots"].get(s, '')).strip())
            if slots_changed:
                progress['elevation'] = False
            status_lines = [
                f"✅ slots 阶段完成 (12 槽位全部选填 · 已填 {filled}/{len(SLOT_RENDER_ORDER)} · 可选 {optional_filled}/{len(optional_slots)})",
            ]
            # ── 统一取 render 同源裸露上下文（exposure_mode + context_text + region）──
            from card_exposure import get_exposure_context_with_region
            from perspective_runtime import resolve_perspective_key
            _ctx_exposure, _ctx_mode, _ctx_text, _half_nude_reg = get_exposure_context_with_region(card, card["director"])
            ef_val = _ctx_mode or str(card["director"].get("exposure_mode", "auto")).strip().lower()
            _perspective_key = resolve_perspective_key(
                card,
                scene=card.get("scene") or {},
            )
            def _preview_filter_tip(mode, region):
                # 半裸带子约束时，删词往往来自 region，不是「改成 half_nude」能救回
                if str(mode or "").strip().lower() == "half_nude" and region in ("upper", "lower"):
                    return (
                        f"   💡 当前半裸子约束 region={region}："
                        "被移除的词与禁止区域冲突；改 mode 也救不回，除非换视角/去掉 region"
                    )
                return "   💡 如需保留被移除的词，请将 exposure_mode 改为 both（或确认未受半裸 region 子约束）"
            # ── clothing 预过滤：让 AI 当场看到哪些词会被删/加 ──
            exposure_raw = card["slots"].get("clothing", "").strip()
            if exposure_raw and ef_val != "auto":
                from card_exposure import filter_clothing_by_focus
                exposure_filtered = filter_clothing_by_focus(
                    exposure_raw,
                    exposure_mode=ef_val,
                    context_text=_ctx_text,
                    perspective_key=_perspective_key,
                    half_nude_region=_half_nude_reg,
                    card_id=card.get("card_id"),
                )
                if exposure_filtered != exposure_raw:
                    status_lines.append(f"📋 clothing 预过滤({ef_val}):")
                    status_lines.append(f"   原始: {exposure_raw}")
                    status_lines.append(f"   过滤: {exposure_filtered}")
                    status_lines.append(_preview_filter_tip(ef_val, _half_nude_reg))
                else:
                    status_lines.append(f"📋 clothing 预过滤({ef_val}): 无变动")
            # ── body_shape 预过滤：盲盒卡只展示托管档位，绝不回显真实体型 ──
            if is_blind_card(card):
                status_lines.append(
                    f"📋 body_shape 预过滤({ef_val}): 体型由引擎托管 · {format_blind_summary_inline(card)}"
                )
            else:
                body_shape_raw = card["slots"].get("body_shape", "").strip()
                if body_shape_raw:
                    from card_exposure import (
                        filter_body_shape_by_exposure,
                        split_prompt_items,
                    )
                    # 复用上方统一解析的 _ctx_* + half_nude_region + pose_text，与 render 同源。
                    filtered_bs = filter_body_shape_by_exposure(
                        body_shape_raw,
                        _ctx_exposure or exposure_raw,
                        exposure_mode=_ctx_mode,
                        context_text=_ctx_text,
                        pose_text=card["slots"].get("pose", "") or "",
                        half_nude_region=_half_nude_reg,
                    )
                    removed = set(split_prompt_items(body_shape_raw)) - set(split_prompt_items(filtered_bs))
                    if removed:
                        status_lines.append(f"📋 body_shape 预过滤({ef_val}): 移除 [{', '.join(sorted(removed))}]")
                        status_lines.append(f"   保留: {filtered_bs}")
                        status_lines.append(_preview_filter_tip(ef_val, _half_nude_reg))
                    else:
                        status_lines.append(f"📋 body_shape 预过滤({ef_val}): 无变动")
            status_lines.extend([_progress_line(), _next_step_line()])
        elif phase == 'elevation':
            missing_zh = _missing_fields(card.get("director", {}), required_elevation_director)
            missing_theme = [] if not _is_blank(card.get('theme_zh', '')) else ['theme_zh']
            all_missing = missing_theme + missing_zh
            if all_missing:
                print(f"❌ elevation 阶段必填字段为空: {', '.join(all_missing)}")
                sys.exit(1)

            # ── 硬性中文校验 ──
            zh_errors = []
            for field in ('theme_zh', 'lighting_palette_zh', 'style_recipe_zh'):
                val = card.get(field, '') if field == 'theme_zh' else card.get("director", {}).get(field, '')
                if not has_cjk(str(val or '')):
                    zh_errors.append(f"❌ {field} 必须为中文（当前非中文）")
            story_zh = str(card.get("director", {}).get('story_elevation_zh', '') or '').strip()
            _validate_story_elevation_zh(story_zh, zh_errors)
            if zh_errors:
                for msg in zh_errors:
                    print(msg)
                sys.exit(1)

            progress['elevation'] = True
            status_lines = [
                "✅ elevation 阶段完成 (theme_zh + 3 个导演中文字段)",
                _progress_line(),
                _next_step_line(),
            ]
        else:
            missing_director = _missing_fields(card["director"], required_director)
            missing_slots = _missing_fields(card["slots"], required_slots)  # 12槽位全部选填，此列表为空
            missing_elevation = []
            if _is_blank(card.get('theme_zh', '')):
                missing_elevation.append('theme_zh')
            missing_elevation.extend(_missing_fields(card.get("director", {}), required_elevation_director))
            if missing_director or missing_slots or missing_elevation:
                print("❌ fill 必填字段为空:")
                if missing_director:
                    print(f"   - director: {', '.join(missing_director)}")
                if missing_slots:
                    print(f"   - slots: {', '.join(missing_slots)}")
                if missing_elevation:
                    print(f"   - elevation: {', '.join(missing_elevation)}")
                sys.exit(1)

            # ── exposure_mode 合法性校验 / 视角绑定 / 全局 limit 钳制（与 render/check 同源）──
            _apply_director_exposure(card)

            # ── 硬性中文校验（elevation 字段） ──
            zh_errors = []
            for field in ('theme_zh', 'lighting_palette_zh', 'style_recipe_zh'):
                val = card.get(field, '') if field == 'theme_zh' else card.get("director", {}).get(field, '')
                if not has_cjk(str(val or '')):
                    zh_errors.append(f"❌ {field} 必须为中文（当前非中文）")
            story_zh = str(card.get("director", {}).get('story_elevation_zh', '') or '').strip()
            _validate_story_elevation_zh(story_zh, zh_errors)
            if zh_errors:
                for msg in zh_errors:
                    print(msg)
                sys.exit(1)

            _check_english_fields_cjk(check_director=True, check_slots=True)

            progress = {'director': True, 'slots': True, 'elevation': True}
            filled = sum(1 for s in SLOT_RENDER_ORDER if str(card["slots"].get(s, '')).strip())
            status_lines = [
                f"✅ fill 完成 (一次性完成 director + slots + elevation, {filled}/{len(SLOT_RENDER_ORDER)} 槽位)",
                _progress_line(),
                _next_step_line(),
            ]

        if phase in ('slots', None) and (card.get("_trope") or {}).get("id"):
            from trope_runtime import style_quality_trope_warnings
            trope_warns = style_quality_trope_warnings(
                card, str((card.get("slots") or {}).get("style_quality") or "")
            )
            if trope_warns:
                status_lines.extend(trope_warns)

        card['_fill_progress'] = progress
        card["history"].append({
            "timestamp": datetime.now().isoformat(),
            "action": "fill_phase_commit",
            "phase": phase or "all",
            "changes": {
                "changed_targets": sorted(changed_targets),
                "explicit_targets": sorted(explicit_targets),
                "progress": {k: bool(progress.get(k)) for k in ('director', 'slots', 'elevation')},
                "subject_changed": subject_changed,
                "elevation_changed": elevation_changed,
            }
        })

        latest_card = load_card(args.card)
        latest_card.setdefault('slots', {}).update(card.get('slots', {}))
        latest_card.setdefault('director', {}).update(card.get('director', {}))
        if card.get('theme_zh'):
            latest_card['theme_zh'] = card['theme_zh']
        latest_card.setdefault('subject', {}).update(card.get('subject', {}))
        # scene.keywords 等在内存 card 上已写入；必须整块带回，否则 custom/fill keywords 会丢
        if card.get('scene') is not None:
            latest_card['scene'] = card['scene']
        # 合并 direction_descriptions 和 direction_patch_values（逐 key 深度合并，避免覆盖已有内容）
        if isinstance(payload, dict):
            if 'direction_descriptions' in payload and isinstance(payload['direction_descriptions'], dict):
                latest_card.setdefault('direction_descriptions', {}).update(payload['direction_descriptions'])
            if 'direction_patch_values' in payload and isinstance(payload['direction_patch_values'], dict):
                latest_card.setdefault('direction_patch_values', {}).update(payload['direction_patch_values'])
        latest_card['_fill_progress'] = card.get('_fill_progress', {})
        latest_card.setdefault('history', []).extend(card.get('history', [])[len(latest_card.get('history', [])):])
        invalidate_render_cache(latest_card, reason='fill-updated-card-source')
        latest_card["status"] = "filled" if all(bool(latest_card.get('_fill_progress', {}).get(k)) for k in ('director', 'slots', 'elevation')) else "draft"

        # ── 自动进行前置物理与格式自愈纠偏（仅内存；预检通过后再一次落盘）──
        latest_card, changed = auto_fix_card(latest_card, persist=False)

        # ── Fill Preflight 预检纯文本拦截门禁 ──
        from card_validation import run_preflight_check
        preflight_errors, preflight_details = run_preflight_check(latest_card)
        if preflight_errors:
            print("\n❌ fill 预检未通过，已拒绝保存卡片变更：")
            for err in preflight_errors:
                print(f"   - {err}")
            print("\n💡 请根据上述提示修复 JSON 或参数后重新 fill。")
            sys.exit(1)

        save_card(latest_card)

        for line in status_lines:
            print(line)

def _is_exposure_direction(info):
    info = info or {}
    name = str(info.get("name") or "").strip().lower()
    return (
        str(info.get("kind") or "").strip().lower() == "exposure"
        or "裸露" in name
        or name in {"exposure", "nudity"}
    )


def _normalize_direction_info(info):
    if not isinstance(info, dict):
        return info
    normalized = dict(info)
    normalized["targets"] = list(info.get("targets") or [])
    if _is_exposure_direction(normalized):
        normalized["kind"] = "exposure"
        optional_targets = [
            target
            for target in normalized["targets"]
            if target not in {"slots.clothing", "director.exposure_mode"}
        ]
        normalized["targets"] = [
            "slots.clothing",
            *optional_targets,
            "director.exposure_mode",
        ]
    return normalized


def _resolve_numeric_exposure_patch_mode(card, target_values, direction_hint):
    """Resolve the exposure mode selected by a numeric nudity option."""
    from card_exposure import (
        VALID_EXPOSURE_MODE,
        _has_lower_exposure_signal,
        _has_upper_exposure_signal,
        apply_exposure_directive,
        infer_exposure_mode,
        parse_user_exposure_directive,
    )

    explicit = str((target_values or {}).get("director.exposure_mode") or "").strip().lower()
    if explicit:
        if explicit not in VALID_EXPOSURE_MODE:
            raise ValueError(f"裸露选项给出了无效 exposure_mode: {explicit}")
        return explicit

    clothing = str((card.get("slots") or {}).get("clothing") or "").strip()
    has_upper = _has_upper_exposure_signal(clothing)
    has_lower = _has_lower_exposure_signal(clothing)
    if has_upper or has_lower:
        resolved = str(
            infer_exposure_mode(clothing, context_text="")
        ).strip().lower()
        if resolved in VALID_EXPOSURE_MODE:
            return resolved

    current = str((card.get("director") or {}).get("exposure_mode") or "auto").strip().lower()
    directive = parse_user_exposure_directive(direction_hint)
    if directive.get("kind") != "no_directive":
        resolved = str(apply_exposure_directive(current, directive) or "").strip().lower()
        if resolved in VALID_EXPOSURE_MODE:
            return resolved

    lowered = f"{clothing} {direction_hint}".lower()
    for token, mode in (
        ("half_nude", "half_nude"),
        ("half nude", "half_nude"),
        ("半裸", "half_nude"),
        ("half_covered", "half_covered"),
        ("half covered", "half_covered"),
        ("擦边", "half_covered"),
        ("fully clothed", "none"),
        ("全遮", "none"),
    ):
        if token in lowered:
            return mode
    return None


def cmd_patch(args):
    """局部修改卡面(方向patch / 字段patch)"""
    user_input = getattr(args, 'user_input', None)
    direction = getattr(args, 'direction', None)
    is_special_direction = direction in {"0", "1", "6"}
    if (
        not user_input
        and not is_special_direction
        and not getattr(args, '_patch_lock_held', False)
    ):
        with card_lock(args.card, owner=f"patch-{direction or 'field'}", timeout=20.0):
            locked_args = copy.copy(args)
            locked_args._patch_lock_held = True
            return cmd_patch(locked_args)

    card = load_card(args.card)

    if user_input:
        from card_exposure import persist_exposure_directive

        parsed = parse_patch_user_input(user_input)
        with card_lock(args.card, owner="patch-user-input", timeout=20.0):
            card = load_card(args.card)
            remember_user_input(card, parsed['raw'])
            exposure_mode = persist_exposure_directive(card, parsed['raw'])
            if exposure_mode:
                invalidate_render_cache(card, reason='patch-user-exposure-directive')
                card.setdefault('history', []).append({
                    'timestamp': datetime.now().isoformat(),
                    'action': 'patch_exposure_directive',
                    'changes': {
                        'input': parsed['raw'],
                        'exposure_mode': exposure_mode,
                        'directive': dict((card.get('creative') or {}).get('exposure_directive') or {}),
                    },
                })
            save_card(card)

        if parsed['text_intent']:
            print(f"📝 已记录文字意图: {parsed['text_intent']}")
            print("   文字意图交给上层 AI 自由发挥；数字方向请用 --direction。")
        else:
            print("i️ 已仅记录原始输入。")
        return

    if getattr(args, 'direction', None):
        fixed_map = load_direction_map()["directions"]
        dynamic_map = card.get("option_map", {}) or {}

        # 0/1/6/9 固定;2~8 从当前卡 option_map 里读
        if args.direction in fixed_map:
            info = fixed_map[args.direction]
        elif args.direction in dynamic_map:
            info = dynamic_map[args.direction]
        else:
            print(f"❌ 当前卡没有方向 {args.direction} 的映射。固定仅 0/1/6/9,2~8 必须先写入 option_map。")
            sys.exit(1)

        info = _normalize_direction_info(info)
        targets = info.get("targets", [])

        if args.direction == "0":
            print("🎲 方向 0 = 重新生成新卡")
            cmd_create(argparse.Namespace(
                mode=card.get("mode", "amateur"),
                scene=None,
                person=None,
                workflow=card.get("render", {}).get("workflow_config"),
                aspect=None,
                size=None,
                seed=None,
            ))
            return

        if args.direction == "1":
            print("✨ 方向 1 = render → check → submit")
            cmd_render(argparse.Namespace(card=args.card))
            cmd_check(argparse.Namespace(card=args.card))
            refreshed = load_card(args.card)
            if refreshed.get("status") != "validated":
                print("⚠️  校验未通过,停止提交")
                return
            cmd_submit(argparse.Namespace(card=args.card, confirm=True))
            return

        if args.direction == "6":
            print("🔍 方向 6 = 合理性检查,直接进入 check")
            cmd_check(argparse.Namespace(card=args.card))
            return

        if not targets:
            print(f"⏭️  方向 {args.direction} ({info.get('name','?')}) 无修改目标")
            return

        # 支持按 target 分别赋值:--targets-json / --targets-file
        target_values = {}
        if args.targets_file:
            target_values = json.loads(Path(args.targets_file).read_text(encoding='utf-8'))
        elif args.targets_json:
            target_values = json.loads(args.targets_json)

        fallback_val = args.value or args.intent or ""
        changed = []
        changes_detail = {}  # 用于 diff 输出
        # 从 direction_descriptions 取出该方向的展示描述，作为改法意图注入
        d_hint = (card.get('direction_descriptions') or {}).get(args.direction, '')

        for target in targets:
            if target in target_values:
                val = target_values[target]
            elif fallback_val:
                val = fallback_val
            else:
                current_val = get_nested(card, target, "")
                val = auto_direction_patch_value(
                    args.direction, target, current_val,
                    info=info, direction_hint=d_hint,
                )
                if str(val or '').strip() == str(current_val or '').strip():
                    continue
            old_val = get_nested(card, target, "")
            set_nested(card, target, val)
            changed.append(target)
            changes_detail[target] = {"from": str(old_val)[:50], "to": str(val)[:50]}
            card["history"].append({
                "timestamp": datetime.now().isoformat(),
                "action": f"patch_direction_{args.direction}",
                "changes": {target: str(val)[:80] + ("..." if len(str(val)) > 80 else "")}
            })

        is_exposure_direction = _is_exposure_direction(info)
        if is_exposure_direction:
            from card_exposure import persist_explicit_exposure_mode

            try:
                selected_mode = _resolve_numeric_exposure_patch_mode(
                    card,
                    target_values,
                    d_hint,
                )
            except ValueError as exc:
                print(f"❌ {exc}")
                sys.exit(1)
            if not selected_mode:
                print(
                    "❌ 裸露数字选项无法确定 exposure_mode；"
                    "请在 --targets-json 中显式提供 director.exposure_mode"
                )
                sys.exit(1)

            previous_mode = str(
                (
                    changes_detail.get("director.exposure_mode", {}).get("from")
                    or (card.get("director") or {}).get("exposure_mode")
                    or "auto"
                )
            ).strip().lower()
            persist_explicit_exposure_mode(card, selected_mode)
            if previous_mode != selected_mode:
                if "director.exposure_mode" not in changed:
                    changed.append("director.exposure_mode")
                changes_detail.setdefault(
                    "director.exposure_mode",
                    {"from": previous_mode, "to": selected_mode},
                )
            card.setdefault("history", []).append({
                "timestamp": datetime.now().isoformat(),
                "action": "patch_numeric_exposure_mode",
                "changes": {
                    "direction": args.direction,
                    "previous_mode": previous_mode,
                    "exposure_mode": selected_mode,
                    "directive": dict(
                        (card.get("creative") or {}).get("exposure_directive") or {}
                    ),
                },
            })

        refresh_display_fields(card, changed_targets=changed, explicit_targets=set(changed))

        if not changed:
            print(f"⚠️  方向 {args.direction} 没有实际更新任何 target")
            return

        # 输出 diff 摘要
        print(f"✅ 方向 {args.direction} ({info.get('name','?')}) → {', '.join(changed)}")
        if changes_detail:
            print("  📋 修改摘要:")
            for tgt, diff_data in changes_detail.items():
                print(f"    {tgt}: {diff_data['from']} → {diff_data['to']}")
        invalidate_render_cache(card, reason=f'patch-direction-{args.direction}')
        if is_exposure_direction:
            from card_validation import run_preflight_check
            from card_exposure import validate_exposure_consistency

            _, preflight_details = run_preflight_check(card)
            exposure_errors = [
                str(detail.get("message") or "")
                for detail in preflight_details
                if str(detail.get("code") or "").startswith(
                    ("CHECK_PROMPT_EXPOSURE", "CHECK_CLOTHING")
                )
            ]
            # 与 check / render 同一份执行计划（解析后的 mode / region / context）
            from card_exposure import resolve_exposure_plan
            _plan = resolve_exposure_plan(card)
            consistency = validate_exposure_consistency(
                exposure_text=str((card.get("slots") or {}).get("clothing") or ""),
                body_shape=str(reveal_body(card) or ""),
                pose_text=str((card.get("slots") or {}).get("pose") or ""),
                exposure_mode=_plan["mode"],
                context_text=_plan["context_text"],
                half_nude_region=_plan["half_nude_region"],
            )
            if consistency.get("missing_signals"):
                exposure_errors.append(
                    "裸露选项缺少模式所需信号: "
                    + ", ".join(consistency["missing_signals"])
                )
            if consistency.get("conflicts"):
                exposure_errors.append(
                    "裸露选项存在方向冲突: "
                    + ", ".join(consistency["conflicts"])
                )
            if exposure_errors:
                print("❌ 裸露 patch 预检未通过，未保存本次修改：")
                for error in exposure_errors:
                    print(f"   - {error}")
                sys.exit(1)

    elif args.set:
        norm_set = normalize_field_path(args.set)
        if is_blind_card(card) and (
            norm_set == "slots.body_shape"
            or norm_set.startswith("_private")
            or norm_set.startswith("blind_body")
        ):
            print("❌ 盲盒卡体型由引擎托管，禁止手动修改 body_shape（如需重抽体型请执行 mend --card <ID> --reroll-body）")
            sys.exit(1)
        old_val = get_nested(card, args.set, "")
        val = args.value or ""
        if is_blind_card(card) and norm_set in ("slots.clothing", "slots.pose", "slots.exposure_clothing") and val:
            cleaned_val, stripped_words = strip_unauthorized_body_words(str(val))
            if stripped_words:
                print(f"💡 体型由引擎托管，已剥离越权体型词: {', '.join(stripped_words[:5])}")
                val = cleaned_val
        set_nested(card, args.set, val)
        card["history"].append({
            "timestamp": datetime.now().isoformat(),
            "action": "patch_field",
            "changes": {args.set: val[:80] + ("..." if len(val) > 80 else "")}
        })
        refresh_display_fields(card, changed_targets={args.set}, explicit_targets={args.set})
        invalidate_render_cache(card, reason=f'patch-set-{args.set}')
        print(f"✅ {args.set}")
        print(f"  📋 {str(old_val)[:50]} → {str(val)[:50]}")

    else:
        print("❌ 需要 --direction 或 --set 参数")
        return

    save_card(card)

def cmd_mend(args):
    """连抽模式手动修复：单卡单字段，修改即验证，可撤销。"""
    card_id = args.card
    field = getattr(args, 'field', None)
    value = getattr(args, 'value', None)
    get_field = getattr(args, 'get_field', None) or getattr(args, 'get', None)
    undo = getattr(args, 'undo', False)
    history = getattr(args, 'history', False)
    dry_run = getattr(args, 'dry_run', False)
    reroll_body = getattr(args, 'reroll_body', None)
    with card_lock(card_id, owner='mend', timeout=20.0):
        card = load_card(card_id, default=None)
        if not card:
            print(f"❌ 卡片不存在: {card_id}")
            return {'ok': False, 'reason': 'not_found'}

        # ── 重抽盲盒体型 ──
        if reroll_body is not None and reroll_body is not False:
            if not is_blind_card(card):
                print("❌ 当前卡片不是盲盒卡，不支持 --reroll-body")
                return {'ok': False, 'reason': 'not_blind_card'}
            target_id = "all" if reroll_body is True else str(reroll_body)
            stage_arg = getattr(args, "stage", None) or getattr(args, "stages", None)
            reroll_info = reroll_card_blind_body(card, target_id=target_id, stage=stage_arg)
            summary_txt = format_blind_summary_inline(card)
            card.setdefault('history', []).append({
                'timestamp': datetime.now().isoformat(),
                'action': 'mend_reroll_body',
                'target': target_id,
                'changes': {'blind_body': summary_txt},
            })
            invalidate_render_cache(card, reason='mend-reroll-body')
            save_card(card)
            if is_multi_blind_card(card):
                print(f"🎲 已重抽多人盲盒体型 (目标: {target_id}):")
                for line in format_blind_summary_multiline(card).splitlines():
                    print(f"  {line}")
            else:
                print(f"🎲 已重抽盲盒体型: {summary_txt}")
            if str(card.get('status') or '') not in ('draft', ''):
                print("🔄 rechecking...")
                cmd_check(argparse.Namespace(card=card_id, chain_mode=True))
                refreshed = load_card(card_id)
                status = refreshed.get('status', '')
            else:
                status = str(card.get('status') or 'draft')
            return {
                'ok': True,
                'action': 'reroll_body',
                'target': target_id,
                'tiers': reroll_info.get('tiers'),
                'status': status,
            }

        # ── 查看当前值 ──
        if get_field:
            norm_get = normalize_field_path(get_field)
            if is_blind_card(card) and (norm_get == "slots.body_shape" or norm_get.startswith("_private")):
                val_display = card.get("slots", {}).get("body_shape") or BODY_PLACEHOLDER
                print(f"📋 {get_field} = {val_display} ({format_blind_summary_inline(card)})")
                return {'ok': True, 'action': 'get', 'field': get_field, 'value': val_display}
            val = get_nested(card, get_field, "")
            print(f"📋 {get_field} = {val}")
            return {'ok': True, 'action': 'get', 'field': get_field, 'value': val}

        # ── 查看历史 ──
        if history:
            mend_history = [h for h in (card.get('history') or []) if h.get('action', '').startswith('mend')]
            if not mend_history:
                print("📝 暂无 mend 修改记录")
            else:
                print(f"📝 修改历史 (最近 {min(len(mend_history), 10)} 次):")
                for h in mend_history[-10:]:
                    ts = h.get('timestamp', '')[:16]
                    changes = h.get('changes', {})
                    for k, v in changes.items():
                        print(f"  [{ts}] {k}: → {v[:120]}")
            return {'ok': True, 'action': 'history'}

        # ── 撤销上一步 ──
        if undo:
            undo_data = card.get('_mend_undo')
            if not undo_data:
                print("❌ 没有可撤销的操作")
                return {'ok': False, 'reason': 'no_undo'}
            undo_field = undo_data.get('field', '')
            undo_value = undo_data.get('value', '')
            old_val = get_nested(card, undo_field, "")
            set_nested(card, undo_field, undo_value)
            card.setdefault('history', []).append({
                'timestamp': datetime.now().isoformat(),
                'action': 'mend_undo',
                'changes': {undo_field: str(undo_value)[:80]}
            })
            card.pop('_mend_undo', None)
            invalidate_render_cache(card, reason=f'mend-undo-{undo_field}')
            refresh_display_fields(card, changed_targets={undo_field}, explicit_targets={undo_field})
            save_card(card)
            print(f"↩️ 已撤销:")
            print(f"  {undo_field}:")
            print(f"    当前值: {str(old_val)[:120]}")
            print(f"    回退到: {str(undo_value)[:120]}")
            # 自动 recheck
            cmd_check(argparse.Namespace(card=card_id, chain_mode=True))
            refreshed = load_card(card_id)
            status = refreshed.get('status', '')
            if status == 'validated':
                print("✅ 校验通过!")
            else:
                print(f"⚠️ 校验状态: {status}")
            return {'ok': True, 'action': 'undo', 'field': undo_field, 'status': status}

        # ── 修改字段 ──
        if not field:
            print("❌ 需要 --field 或 --get 或 --undo 或 --history 或 --reroll-body 参数")
            return {'ok': False, 'reason': 'missing_args'}

        norm_field = normalize_field_path(field)
        if is_blind_card(card) and (
            norm_field == "slots.body_shape"
            or norm_field.startswith("_private")
            or norm_field.startswith("blind_body")
        ):
            print("❌ 盲盒卡体型由引擎托管，禁止手动修改 body_shape（如需重抽请使用: mend --card <ID> --reroll-body）")
            return {'ok': False, 'reason': 'blind_body_protected'}

        if value is None:
            print(f"❌ 需要 --value 参数")
            return {'ok': False, 'reason': 'missing_value'}

        if is_blind_card(card) and norm_field in ("slots.clothing", "slots.pose", "slots.exposure_clothing") and value:
            cleaned_val, stripped_words = strip_unauthorized_body_words(str(value))
            if stripped_words:
                print(f"💡 体型由引擎托管，已从 {norm_field} 剥离越权体型词: {', '.join(stripped_words[:5])}")
                value = cleaned_val

        old_val = get_nested(card, field, "")

        # --dry-run: 只预览不写入
        if dry_run:
            print(f"📋 修改预览:")
            print(f"  {field}:")
            print(f"    旧值: {str(old_val)[:80]}")
            print(f"    新值: {str(value)[:80]}")
            print(f"⚠️  --dry-run 模式，未写入")
            return {'ok': True, 'action': 'dry_run'}

        # 保存 undo 快照
        card['_mend_undo'] = {
            'field': field,
            'value': old_val,
            'timestamp': datetime.now().isoformat(),
        }

        # 写入新值
        set_nested(card, field, value)
        card.setdefault('history', []).append({
            'timestamp': datetime.now().isoformat(),
            'action': 'mend',
            'changes': {field: str(value)[:80] + ('...' if len(str(value)) > 80 else '')}
        })
        invalidate_render_cache(card, reason=f'mend-{field}')
        refresh_display_fields(card, changed_targets={field}, explicit_targets={field})
        save_card(card)

        print(f"✅ 已修改 {field}")
        print(f"  📋 {str(old_val)[:120]} → {str(value)[:120]}")

        # 自动 recheck
        print("🔄 rechecking...")
        cmd_check(argparse.Namespace(card=card_id, chain_mode=True))
        refreshed = load_card(card_id)
        status = refreshed.get('status', '')
        if status == 'validated':
            print("✅ 校验通过! 可以 chain --resume 提交了")
        else:
            validation = refreshed.get('_validation', {}) or {}
            details = validation.get('error_details') or []
            if details:
                for item in details[:3]:
                    print(f"  ❌ [{item.get('code','CHECK_PROMPT_GENERIC')}] {item.get('message','')}")
            else:
                for err in (validation.get('errors') or [])[:3]:
                    pretty = summarize_check_output(err, max_lines=4) or strip_ansi(str(err))
                    print(f"  ❌ {pretty}")

        return {'ok': True, 'action': 'mend', 'field': field, 'status': status}


def cmd_options(args):
    """写入当前卡动态 option_map(仅允许 2/3/4/5/7/8)

    --auto: 从 18 方向池随机抽 6 个,自动生成 option_map
    --json / --file: 手动指定
    """
    card = load_card(args.card)

    # --- --auto 模式:从 18 方向池随机抽 6 个 ---
    if getattr(args, 'auto', False):
        import random
        picked = random.sample(DIRECTION_POOL, 6)
        random.shuffle(picked)  # 打乱后按顺序分配到 2/3/4/5/7/8
        ports = ["2", "3", "4", "5", "7", "8"]
        normalized = {}
        print("🎲 随机抽选 6 个方向:")
        for i, port in enumerate(ports):
            d = _normalize_direction_info(picked[i])
            normalized[port] = {
                "name": d["name"],
                "emoji": d["emoji"],
                "targets": d["targets"],
            }
            if d.get("kind"):
                normalized[port]["kind"] = d["kind"]
            print(f"  {port}. {d['emoji']} {d['name']}")
        latest_card = load_card(args.card)
        latest_card["option_map"] = normalized
        # 清除已存在的废旧方向描述与 patch 值以防止错位
        dd = latest_card.get("direction_descriptions") or {}
        dpv = latest_card.get("direction_patch_values") or {}
        for d in ["2", "3", "4", "5", "7", "8", "9"]:
            dd.pop(d, None)
            dpv.pop(d, None)
        latest_card["direction_descriptions"] = dd
        latest_card["direction_patch_values"] = dpv
        latest_card.pop("_present_cache", None)

        latest_card["history"].append({
            "timestamp": datetime.now().isoformat(),
            "action": "set_option_map",
            "changes": {"option_map_keys": sorted(list(normalized.keys())), "auto": True}
        })
        # option_map 只影响交互菜单，不改变最终 prompt；保留缓存、验证和卡片状态。
        save_card(latest_card)
        print(f"✅ 已写入 option_map: {sorted(list(normalized.keys()))}(固定保留 0/1/6/9)")
        print("💡 如果某个方向不合适,用 options --json 覆盖")
        return

    # --- --json / --file 模式 ---
    if args.file:
        data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    elif args.json:
        data = json.loads(args.json)
    else:
        print("❌ 需要 --auto、--file 或 --json")
        sys.exit(1)

    allowed_dynamic = {"2", "3", "4", "5", "7", "8"}
    reserved_fixed = {"0", "1", "6", "9"}
    keys = set(str(k) for k in data.keys())

    bad_reserved = sorted(keys & reserved_fixed)
    bad_unknown = sorted(keys - allowed_dynamic - reserved_fixed)

    if bad_reserved:
        print(f"❌ option_map 不能写固定数字位: {', '.join(bad_reserved)}(固定保留给 0/1/6/9)")
        sys.exit(1)
    if bad_unknown:
        print(f"❌ option_map 只允许动态数字位 2/3/4/5/7/8,非法键: {', '.join(bad_unknown)}")
        sys.exit(1)

    normalized = {
        str(k): _normalize_direction_info(v)
        for k, v in data.items()
    }
    latest_card = load_card(args.card)
    latest_card["option_map"] = normalized
    # 清除已存在的废旧方向描述与 patch 值以防止错位
    dd = latest_card.get("direction_descriptions") or {}
    dpv = latest_card.get("direction_patch_values") or {}
    for d in ["2", "3", "4", "5", "7", "8", "9"]:
        dd.pop(d, None)
        dpv.pop(d, None)
    latest_card["direction_descriptions"] = dd
    latest_card["direction_patch_values"] = dpv
    latest_card.pop("_present_cache", None)

    latest_card["history"].append({
        "timestamp": datetime.now().isoformat(),
        "action": "set_option_map",
        "changes": {"option_map_keys": sorted(list(normalized.keys()))}
    })
    # option_map 只影响交互菜单，不改变最终 prompt；保留缓存、验证和卡片状态。
    save_card(latest_card)
    print(f"✅ 已写入 option_map: {sorted(list(normalized.keys()))}(固定保留 0/1/6/9)")

def cmd_render(args):
    """渲染 card.json → prompt / caption / meta"""
    from card_rendering import cmd_render as _cmd_render
    return _cmd_render(args)

def cmd_check(args):
    """卡面 check。tattoo 非必填；若填写 tattoo，则按纹身质量规则校验。"""
    from card_validation import check_card, run_preflight_check
    card = load_card(args.card)
    
    # 自动对低风险/高频规则（含纹身融合词、手势体液等）执行静默纠偏并就地存盘，确保单抽与连抽体验完全对齐。
    card, changed_flag = auto_fix_card(card)
    changed = bool(changed_flag)
    
    if changed:
        save_card(card)

    return check_card(
        card,
        chain_mode=getattr(args, 'chain_mode', False),
        render_silent=cmd_render_silent,
        run_bash=run_bash,
        cjk_clean_slots=CJK_CLEAN_TARGET_SLOTS,
    )

def cmd_render_silent(card):
    """内部渲染(不输出,不修改状态)"""
    from card_rendering import cmd_render_silent as _cmd_render_silent
    return _cmd_render_silent(card)

def _submit_card_unlocked(args):
    """提交核心逻辑；调用方自行决定是否已持有卡锁。"""
    card = load_card(args.card)
    from card_config import (
        abort_comfy_enqueue_if_cloud_draw,
        cloud_draw_blocks_comfy_enqueue,
        persist_cloud_draw_meta,
    )
    if cloud_draw_blocks_comfy_enqueue(card=card):
        persist_cloud_draw_meta(card)
        save_card(card)
        abort_comfy_enqueue_if_cloud_draw(card=card)
    remember_user_input(card, getattr(args, 'user_input', None))

    prev_status = card.get('status')
    trusted_requeue = bool(getattr(args, "trusted_requeue", False)) and prev_status in {
        "validated",
        "rendered",
        "delivered",
        "success",
    }
    if (
        getattr(args, "capture_restore", False)
        and not isinstance(card.get("_status_restore"), dict)
    ):
        card["_status_restore"] = {
            "schema_version": 1,
            "source": str(
                getattr(args, "restore_source", None) or "webui_checked_render"
            ),
            "status": str(prev_status or "validated"),
            "render_image": str(card.get("render_image") or ""),
            "captured_at": datetime.now().isoformat(),
        }
    if not trusted_requeue:
        cmd_render_silent(card)
        if prev_status == 'validated' and card.get('status') == 'rendered':
            card['status'] = 'validated'
    validation = card.get('_validation', {}) or {}
    validation_errors = validation.get('errors') or []
    trusted_featured = card.get('workflow_mode') == 'featured'

    if validation_errors:
        print("❌ check 未通过,禁止提交")
        details = validation.get('error_details') or []
        if details:
            for item in details[:3]:
                print(f"   - [{item.get('code','CHECK_PROMPT_GENERIC')}] {item.get('message','')[:200]}")
        else:
            for err in validation_errors[:3]:
                print(f"   - {str(err)[:200]}")
        print("   先修复问题后,再执行: python3 card_cli.py check --card <card_id>")
        sys.exit(1)

    if card.get('status') != 'validated' and not trusted_requeue:
        print("❌ 当前卡面未处于 validated 状态,禁止提交")
        print("   请先执行并通过: python3 card_cli.py check --card <card_id>")
        sys.exit(1)

    if not trusted_featured:
        binding_mismatches = validation_binding_mismatches(
            card,
            workflow_override=getattr(args, "workflow", None),
        )
        version_only_drift = (
            trusted_requeue
            and set(binding_mismatches) == {"card_version"}
        )
        if binding_mismatches and not version_only_drift:
            labels = {
                "prompt_hash": "最终 Prompt",
                "card_version": "卡片版本",
                "workflow": "工作流",
            }
            changed = "、".join(labels.get(item, item) for item in binding_mismatches)
            print(f"❌ 校验凭证已失效（不一致: {changed}）,禁止提交")
            print("   请重新执行: python3 card_cli.py check --card <card_id>")
            sys.exit(1)

    render = card.get("_render_output", {})
    masked_prompt = render.get("prompt", "")
    prompt = reveal_render_prompt(card)
    if is_blind_card(card) and (not prompt or "{{BODY" in prompt):
        print("❌ 盲盒卡缺少有效还原后的真实 Prompt，禁止入队。请重新执行 check --card <card_id>")
        sys.exit(1)
    director = card.get("director", {})
    subject = card.get("subject", {})
    scene_obj = card.get("scene", {})

    person = render.get("meta_person") or subject.get("display_name") or subject.get("archetype") or "亚洲女孩"
    scene = render.get("meta_scene") or scene_obj.get("name") or "未命名场景"
    theme = render.get("meta_theme") or card.get("theme_zh") or director.get("intent") or "神秘主题"
    focus_detail = render.get("meta_narrative") or director.get("story_elevation_zh") or render.get("meta_focus_detail") or " "
    lighting = render.get("meta_lighting_display") or render.get("meta_lighting") or director.get("lighting_palette") or card.get("slots", {}).get("lighting") or " "
    style = render.get("meta_style_display") or render.get("meta_style") or director.get("style_recipe") or card.get("slots", {}).get("style_quality") or " "

    if not prompt:
        print("❌ 无 prompt 可提交")
        sys.exit(1)

    render_cfg = card.setdefault("render", {})
    raw_override_wf = getattr(args, "workflow", None)
    card_wf = normalize_workflow_name(render_cfg.get("workflow_config") or get_default_workflow_name())
    submit_workflow = normalize_workflow_name(raw_override_wf) if raw_override_wf else card_wf

    submit_width = render_cfg.get("width")
    submit_height = render_cfg.get("height")
    if raw_override_wf and submit_workflow != card_wf and not render_cfg.get("explicit_size"):
        target_wf_cfg = load_workflow_config(submit_workflow)
        sys_cfg = load_system_config()
        presets = resolve_aspect_presets(target_wf_cfg, sys_cfg)
        if submit_width and submit_height:
            w_i, h_i = int(submit_width), int(submit_height)
            if w_i == h_i:
                submit_width, submit_height = presets["square"]
            elif w_i > h_i:
                submit_width, submit_height = presets["landscape"]
            else:
                submit_width, submit_height = presets["portrait"]
        else:
            submit_width, submit_height = presets["portrait"]

    submit_lora = (card.get("subject") or {}).get("lora")
    if submit_lora:
        from resolver.role_resolver import resolve_lora_for_workflow
        try:
            submit_lora = resolve_lora_for_workflow(submit_lora, submit_workflow)
        except ValueError as exc:
            print(f"❌ {exc}")
            sys.exit(1)

    submit_seed = (
        getattr(args, "seed", None)
        if getattr(args, "seed", None) is not None
        else render_cfg.get("seed")
    )
    submit_args = [
        str(SCRIPT_DIR.parent / "gpu-pipeline" / "cu-submit.sh"),
        "--prompt", prompt,
        "--person", person,
        "--scene", scene,
        "--theme", theme,
        "--narrative", focus_detail,
        "--lighting", lighting,
        "--style", style,
        "--card", str(card['card_id']),
    ]
    if submit_workflow:
        submit_args += ["--workflow", str(submit_workflow)]
    if submit_seed is not None:
        submit_args += ["--seed", str(submit_seed)]
    submit_idempotency_key = str(
        getattr(args, "idempotency_key", None) or ""
    ).strip()
    if submit_idempotency_key:
        submit_args += ["--idempotency-key", submit_idempotency_key]
    if submit_width and submit_height:
        submit_args += ["--width", str(submit_width), "--height", str(submit_height)]
    reply_id = card.get("delivery", {}).get("reply_id")
    if submit_lora:
        submit_args += ["--lora", submit_lora]
    if reply_id not in (None, "", "null"):
        submit_args += ["--reply-id", str(reply_id)]
    user_input = (card.get('creative', {}) or {}).get('last_user_input')
    if user_input:
        submit_args += ["--user-input", str(user_input)]

    if getattr(args, "dry_run", False):
        import shlex
        display_args = list(submit_args)
        if is_blind_card(card):
            for idx_arg in range(len(display_args) - 1):
                if display_args[idx_arg] == "--prompt":
                    display_args[idx_arg + 1] = masked_prompt or mask_text(prompt, card)
                    break
        print("✨ [DRY-RUN] Submit simulation successful.")
        print(f"  Command: bash {shlex.join(display_args)}")
        return

    print(f"🚀 提交 {card['card_id']} ...")
    result = subprocess.run([_find_bash_bin()] + submit_args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    out_stdout = mask_text(result.stdout, card) if is_blind_card(card) else result.stdout
    print(out_stdout)
    ack = {}
    for line in reversed((result.stdout or "").splitlines()):
        try:
            candidate = json.loads(line)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if isinstance(candidate, dict):
            ack = candidate
            break

    accepted = bool(ack.get("accepted") and ack.get("job_id"))
    queue_status = str(ack.get("status") or "")
    queue_state = str(ack.get("state") or "")
    if accepted:
        state_map = {
            "pending": "queued",
            "retry_wait": "queued",
            "leased": "submitted",
            "running": "submitted",
            "completed": "rendered",
            "failed": "failed",
            "paused": "queued",
        }
        if queue_status == "started":
            card["status"] = "submitted"
        elif queue_status == "queued":
            card["status"] = "queued"
        elif queue_status == "duplicate":
            card["status"] = state_map.get(queue_state, "queued")
        elif queue_status == "spawn_failed":
            card["status"] = state_map.get(queue_state, "queued")
            card["render_error"] = (ack.get("resume") or {}).get("error") or "worker spawn failed"
        else:
            card["status"] = state_map.get(queue_state, "queued")
        render_cfg["queue_job_id"] = ack.get("job_id")
        render_cfg["queue_state"] = queue_state or queue_status
        render_cfg["queue_idempotency_key"] = ack.get("idempotency_key")
        render_cfg["queue_workflow"] = ack.get("workflow")
        render_cfg["queue_seed"] = ack.get("seed")
        restore_snapshot = card.get("_status_restore")
        if isinstance(restore_snapshot, dict):
            restore_snapshot["job_id"] = str(ack.get("job_id") or "")
            restore_snapshot["bound_at"] = datetime.now().isoformat()
        if ack.get("ok") and queue_status != "spawn_failed":
            card.pop("render_error", None)
    else:
        if result.stderr:
            print(result.stderr[:500])
        card["status"] = "failed"
        card["render_error"] = (
            ack.get("error")
            or (ack.get("resume") or {}).get("error")
            or result.stderr[:500]
            or "queue submit returned no structured acceptance ACK"
        )
    save_card(card)
    if card.get("status") in {"submitted", "queued"}:
        write_record(card, user_input=(card.get('creative', {}) or {}).get('last_user_input') or "", source="auto-submit")
    if not accepted:
        sys.exit(result.returncode or 1)
    return ack


def cmd_submit(args):
    """提交卡面到 GPU 队列"""
    if not getattr(args, 'confirm', False):
        print("❌ submit 需要 --confirm 参数确认")
        print("   用法: python3 card_cli.py submit --card <id> --confirm")
        print("   AI 必须先展示给用户,等用户说「画」后再加 --confirm 提交")
        sys.exit(1)

    with card_lock(args.card, owner='submit', timeout=20.0):
        return _submit_card_unlocked(args)




# ─── 从 card_present 导入（展示模板生成器）──────────────────
from card_present import _generate_direction_descriptions, cmd_present




def _extract_scene_series_key(label):
    """从场景中文名提取系列标记（通用，适用于所有场景库）。

    规则：扫描到第一个位置字符（包含），作为系列标记；
    若位置字符在第1位导致系列标记仅1字 → 跳过继续向下找；
    找不到位置字符 + 场景名≤3字 → 返回 None（不参与系列去重）；
    否则回退取前2字。
    """
    LOCATION_CHARS = set('门室棚台场廊梯道窗园堂房站间厅馆屋楼院吧店')
    if not label:
        return None
    for i, ch in enumerate(label):
        if ch in LOCATION_CHARS:
            key = label[:i+1]
            if len(key) >= 2:
                return key
    if len(label) <= 3:
        return None
    return label[:2]

def cmd_chain(args):
    """连抽模式:AI 自动跑完整流程,失败时报告问题并继续。"""
    # --resume 模式:已 fill 好的单卡走 render→check→submit
    if getattr(args, 'resume', None):
        result = run_chain_resume(
            args.resume,
            args.user_input or '',
            dry_run=getattr(args, 'dry_run', False),
        )
        reason = result.get('reason')
        if reason == 'needs_fill':
            print(f'\n⏸️ AI 需补填:{", ".join(result.get("missing", []))}')
            print(f'   card_id: {result.get("card_id", "")}')
            print('   AI 用 fill 命令补上后,再次 chain --resume <card_id>')
        elif not result.get('ok'):
            print(f"❌ resume 失败:{reason} | card_id={result.get('card_id','')}")
        return

    # 默认模式:create N 张卡骨架(不 auto-fill,等 AI 填充)
    total = max(1, int(args.count or 1))
    results = []
    used_scenes = set()
    used_series_keys = set()
    explicit_scene = bool(getattr(args, 'scene', None))
    for i in range(1, total + 1):
        max_retries = 3
        for attempt in range(max_retries):
            try:
                result = run_single_chain(args, i, total)
                scene_name = result.get('scene', '') if result.get('ok') else ''
                if not explicit_scene and scene_name:
                    dup_reason = None
                    if scene_name in used_scenes:
                        dup_reason = f'场景「{scene_name}」已用过'
                    else:
                        series_key = _extract_scene_series_key(scene_name)
                        if series_key and series_key in used_series_keys:
                            dup_reason = f'场景「{scene_name}」与已选系列「{series_key}」冲突'
                    if dup_reason:
                        cid = result.get('card_id', '')
                        if cid:
                            duplicate_card_path = resolve_card_path(cid)
                            if duplicate_card_path.exists():
                                duplicate_card_path.unlink()
                        print(f'  ⚠️ {dup_reason},重抽 ({attempt+1}/{max_retries})')
                        continue
                if scene_name:
                    used_scenes.add(scene_name)
                    series_key = _extract_scene_series_key(scene_name)
                    if series_key:
                        used_series_keys.add(series_key)
                results.append(result)
                break
            except Exception as e:
                print(f'❌ 第 {i} 张异常:{e}')
                results.append({'ok': False, 'reason': f'exception:{e}'})
                break
        else:
            # 3 次都重复,保留最后一次
            print(f'  ⚠️ 场景去重耗尽重试,保留「{scene_name}」')
            if scene_name:
                used_scenes.add(scene_name)
                series_key = _extract_scene_series_key(scene_name)
                if series_key:
                    used_series_keys.add(series_key)
            results.append(result)

    ok = sum(1 for r in results if r.get('ok'))
    bad = len(results) - ok
    print(f'\n📊 创建完成:成功 {ok} / 失败 {bad} / 总计 {len(results)}')
    if ok:
        ids = [r['card_id'] for r in results if r.get('ok')]
        print(f'📋 card_ids: {",".join(ids)}')
        template_info = write_chain_fill_templates(ids)
        print(f'🧩 fill 批量模板: {template_info["batch_path"]}')
        if template_info.get('per_card_paths'):
            print(f'🧾 单卡模板示例: {template_info["per_card_paths"][0]}')
        print('→ AI 可直接按模板填 theme_zh / director / slots / story_elevation_zh，再用 fill --json-file 一次导入（连抽勿拆 --phase）')
        print('→ 骨架不贴合时,可在 fill 阶段原地改造,或重抽;展示用场景名须与 scene.keywords 一致')
        print('→ fill 完成后,用 chain --resume <id> 逐个提交')
        hint_card = None
        try:
            hint_card = load_card(ids[0])
        except Exception:
            hint_card = None
        print(_ai_fill_lock_hint(hint_card, celebrity=str(getattr(args, "mode", "") or "").lower() == "celebrity"))
    if bad:
        for idx, r in enumerate(results, start=1):
            if not r.get('ok'):
                print(f"  - 第 {idx} 张失败:{r.get('reason')} {r.get('card_id','')}")

def cmd_record(args):
    """手动保存抽卡记录。"""
    card = load_card(args.card)
    remember_user_input(card, args.user_input or "")
    save_card(card)
    write_record(card, user_input=args.user_input or "", source="manual-record")

from card_featured import cmd_featured

# ─── 从 card_archive 导入(归档功能) ────────────────────────
from card_archive import find_metadata_in_draw_history, extract_prompt_from_png, cmd_archive

def cmd_resolve(args):
    """独立调用 resolver 联合解析,输出 fill-ready 字段。"""
    scene_library = args.scene_library or 'general_scenes'
    include_tags = [x.strip() for x in (args.include_tags or '').split(',') if x.strip()]
    exclude_tags = [x.strip() for x in (args.exclude_tags or '').split(',') if x.strip()]

    result = resolve_library_fields(
        scene_library=scene_library,
        scene_id=args.scene_id or '',
        include_tags=include_tags,
        exclude_tags=exclude_tags,
        exposure_mode=args.exposure_focus,
        mood=args.mood or '',
    )
    if not result:
        print('❌ resolver 返回为空,请检查场景库配置')
        sys.exit(1)

    print(json.dumps(result, ensure_ascii=False, indent=2))

    # 同时输出可直接用于 fill 的命令（场景走 scene.keywords）
    parts = []
    if result.get('lighting'):
        parts.append(f"--lighting '{result['lighting']}'")
    if result.get('pose'):
        parts.append(f"--pose '{result['pose']}'")
    if result.get('scene_theme'):
        print(f"\n📌 场景关键词（写入 create 的 scene.keywords，fill 无对应 CLI 参数）:")
        print(f"   {result['scene_theme']}")
    if parts:
        print(f"\n💡 fill 命令参考:")
        print(f"   python3 card_cli.py fill --card <CARD_ID> {' '.join(parts)}")

def cmd_progress(args):
    """查看当前进度/健康状态(progress 比 health 更贴近工作流语义)"""
    print("📊 Progress 面板\n")

    # 1. 基础 progress/health
    progress_script = SCRIPT_DIR.parent / "gpu-pipeline" / "cu-progress.sh"
    if progress_script.exists():
        result = subprocess.run([_find_bash_bin(), str(progress_script)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
        print(result.stdout.strip())
    else:
        print("⚠️  cu-progress.sh 不存在")

    # 2. 最新 card.json
    latest_cards = sorted(CARDS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if latest_cards:
        latest = latest_cards[0]
        try:
            card = json.loads(latest.read_text(encoding="utf-8"))
            print("\n━━ 最新卡面 ━━")
            print(f"  card_id: {card.get('card_id')}")
            print(f"  status: {card.get('status')}")
            print(f"  mode: {card.get('mode')}")
            print(f"  scene: {card.get('scene', {}).get('name')}")
            print(f"  person: {card.get('subject', {}).get('display_name')}")
            print(f"  version: v{card.get('version')}")
            if card.get('_validation'):
                print(f"  validation: errors={len(card.get('_validation', {}).get('errors', []))} warnings={len(card.get('_validation', {}).get('warnings', []))}")
            if card.get('delivery', {}).get('reply_id') not in (None, '', 'null'):
                print(f"  reply_id: {card.get('delivery', {}).get('reply_id')}")
        except Exception as e:
            print(f"\n⚠️  最新卡面读取失败: {e}")
    else:
        print("\n━━ 最新卡面 ━━")
        print("  暂无 card.json")


def cmd_workflow(args):
    """查询或切换默认抽卡工作流（zi = Z-Image，krea = Krea2 Turbo，moss = MOSS Image）。"""
    raw_set = str(getattr(args, "set", None) or "").strip()
    try:
        info = set_default_workflow(raw_set) if raw_set else describe_default_workflow()
    except ValueError as exc:
        print(f"❌ {exc}")
        raise SystemExit(2) from exc
    verb = "已切换" if info.get("changed") else "当前"
    print(f"{verb}默认工作流：{info['label']}（{info['id']}）")
    print(json.dumps(info, ensure_ascii=False))


def cmd_direct(args):
    """直投模式：绕过卡片引擎，直接投递 prompt 至 GPU 队列"""
    from card_config import abort_comfy_enqueue_if_cloud_draw
    abort_comfy_enqueue_if_cloud_draw()
    # 构造 submit_args，直投模式必须带 --raw
    submit_args = [
        str(SCRIPT_DIR.parent / "gpu-pipeline" / "cu-submit.sh"),
        "--raw",
        "--prompt", args.prompt,
    ]

    # 可选参数
    if getattr(args, "person", None):
        submit_args += ["--person", args.person]
    if getattr(args, "scene", None):
        submit_args += ["--scene", args.scene]
    if getattr(args, "theme", None):
        submit_args += ["--theme", args.theme]
    if getattr(args, "narrative", None):
        submit_args += ["--narrative", args.narrative]
    if getattr(args, "lighting", None):
        submit_args += ["--lighting", args.lighting]
    if getattr(args, "style", None):
        submit_args += ["--style", args.style]
    direct_wf = normalize_workflow_name(getattr(args, "workflow", None) or get_default_workflow_name())
    direct_lora = getattr(args, "lora", None)
    if direct_lora:
        from resolver.role_resolver import resolve_lora_for_workflow
        try:
            direct_lora = resolve_lora_for_workflow(direct_lora, direct_wf)
        except ValueError as exc:
            print(f"❌ {exc}")
            sys.exit(1)
        submit_args += ["--lora", direct_lora]
    if getattr(args, "width", None):
        submit_args += ["--width", str(args.width)]
    if getattr(args, "height", None):
        submit_args += ["--height", str(args.height)]
    if direct_wf:
        submit_args += ["--workflow", direct_wf]
    if getattr(args, "seed", None) is not None:
        submit_args += ["--seed", str(args.seed)]
    if getattr(args, "reply_id", None) not in (None, "", "null"):
        submit_args += ["--reply-id", str(args.reply_id)]
    if getattr(args, "user_input", None):
        submit_args += ["--user-input", args.user_input]

    if getattr(args, "dry_run", False):
        import shlex
        print("✨ [DRY-RUN] Direct submit simulation successful.")
        print(f"  Command: bash {shlex.join(submit_args)}")
        return

    print("🚀 提交直投任务...")
    result = subprocess.run([_find_bash_bin()] + submit_args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    print(result.stdout)
    if result.returncode != 0:
        print(result.stderr[:500])
        sys.exit(result.returncode)


_RERENDER_WORKFLOW_SLUGS = {
    "moody_moss": "moss",
    "moody_moss_dual": "moss2",
    "moody_zit": "zi",
    "moody_zib_zit": "zi",
    "krea2_turbo": "krea",
}


def _sanitize_archive_stem(person: str, scene: str, theme: str) -> str:
    raw = f"{person}-{scene}-{theme}" if theme else f"{person}-{scene}"
    cleaned = re.sub(r"[^\u4e00-\u9fff\w.-]", "-", raw)
    return re.sub(r"-+", "-", cleaned).strip("-")


def _rerender_archive_dirs():
    from card_config import load_system_config

    dirs = []
    cfg = load_system_config() or {}
    for key in ("output_dir_archive", "output_dir"):
        val = str(cfg.get(key) or "").strip()
        if val:
            p = Path(val).expanduser()
            if p.is_dir() and p not in dirs:
                dirs.append(p)
    return dirs


def _archive_file_exists(stem: str, archive_dirs) -> bool:
    fname = f"{stem}.png"
    return any((d / fname).exists() for d in archive_dirs)


def _build_rerender_theme(
    person: str,
    scene: str,
    base_theme: str,
    *,
    seed_mode: str,
    orig_wf: str,
    target_wf: str,
    custom_tag: str = "",
    archive_dirs=None,
) -> str:
    """生成重渲文件名后缀：
    - 同工作流同种重渲：-R1 / -R2 ...
    - 同工作流换种重抽：-V1 / -V2 ...
    - 切换工作流同种对比：-<slug>（已有则 -<slug>-R2 ...）
    - 切换工作流换种重抽：-<slug>-V1 / -<slug>-V2 ...
    - 自定义 --tag：直接拼接 -<tag>
    """
    dirs = archive_dirs if archive_dirs is not None else _rerender_archive_dirs()
    base = (base_theme or "").strip()

    def _join(suffix: str) -> str:
        return f"{base}-{suffix}" if base else suffix

    tag = re.sub(r"[^\u4e00-\u9fff\w.-]", "-", str(custom_tag or "").strip()).strip("-")
    if tag:
        return _join(tag)

    switched_wf = bool(target_wf and orig_wf and target_wf != orig_wf)
    if switched_wf:
        slug = _RERENDER_WORKFLOW_SLUGS.get(target_wf, target_wf)
        if seed_mode == "random":
            k = 1
            while True:
                cand_theme = _join(f"{slug}-V{k}")
                if not _archive_file_exists(_sanitize_archive_stem(person, scene, cand_theme), dirs):
                    return cand_theme
                k += 1
        cand_theme = _join(slug)
        if not _archive_file_exists(_sanitize_archive_stem(person, scene, cand_theme), dirs):
            return cand_theme
        k = 2
        while True:
            cand_theme = _join(f"{slug}-R{k}")
            if not _archive_file_exists(_sanitize_archive_stem(person, scene, cand_theme), dirs):
                return cand_theme
            k += 1

    if seed_mode == "random":
        k = 1
        while True:
            cand_theme = _join(f"V{k}")
            if not _archive_file_exists(_sanitize_archive_stem(person, scene, cand_theme), dirs):
                return cand_theme
            k += 1

    k = 1
    while True:
        cand_theme = _join(f"R{k}")
        if not _archive_file_exists(_sanitize_archive_stem(person, scene, cand_theme), dirs):
            return cand_theme
        k += 1


def _resolve_rerender_card(query: str):
    """按 card_id 精确查找，或按标题/主题/场景/图片名模糊匹配历史卡片。"""
    q = str(query or "").strip()
    if not q:
        return None, []
    try:
        exact_path = card_path(q)
        if exact_path.exists():
            return load_card(q), []
    except SystemExit:
        pass
    except Exception:
        pass

    q_lower = q.lower()
    matches = []
    if CARDS_DIR.is_dir():
        files = sorted(CARDS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for fp in files:
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
            except Exception:
                continue
            ro = data.get("_render_output") or {}
            person = str(ro.get("meta_person") or (data.get("subject") or {}).get("display_name") or "")
            scene = str(ro.get("meta_scene") or (data.get("scene") or {}).get("name") or "")
            theme = str(ro.get("meta_theme") or data.get("theme_zh") or "")
            img = str(data.get("render_image") or "")
            cid = str(data.get("card_id") or fp.stem)
            haystack = " ".join([cid, person, scene, theme, img, f"{person} · {scene} · {theme}"]).lower()
            if q_lower in haystack:
                matches.append(data)
    if len(matches) == 1:
        return matches[0], []
    return None, matches


def _resolve_rerender_size(card: dict, orig_wf: str, target_wf: str, width_arg, height_arg):
    if width_arg and height_arg:
        return int(width_arg), int(height_arg)
    render_cfg = card.get("render") or {}
    orig_w = render_cfg.get("width")
    orig_h = render_cfg.get("height")
    if not (orig_w and orig_h):
        return (int(width_arg) if width_arg else None, int(height_arg) if height_arg else None)
    orig_w, orig_h = int(orig_w), int(orig_h)
    if not target_wf or target_wf == orig_wf:
        return orig_w, orig_h
    try:
        from card_config import load_system_config, load_workflow_config, resolve_aspect_presets

        aspect = resolve_aspect_presets(load_workflow_config(target_wf), load_system_config())
        if orig_w > orig_h:
            return aspect["landscape"]
        if orig_h > orig_w:
            return aspect["portrait"]
        return aspect["square"]
    except Exception:
        return orig_w, orig_h


def cmd_rerender(args):
    """基于历史卡片一键重渲：默认锁原提示词 + 原种子，不改动原卡、不覆盖原图。"""
    from card_config import abort_comfy_enqueue_if_cloud_draw
    from card_storyboard import resolve_card_effective_seed

    abort_comfy_enqueue_if_cloud_draw()

    if getattr(args, "random_seed", False) and getattr(args, "seed", None) is not None:
        print("❌ --random-seed 与 --seed 不能同时使用")
        sys.exit(1)

    card, matches = _resolve_rerender_card(args.card)
    if card is None:
        if matches:
            print(f"❌ 关键词「{args.card}」命中 {len(matches)} 张卡，请指定更精确的 card_id：")
            for m in matches[:10]:
                ro = m.get("_render_output") or {}
                r = m.get("render") or {}
                title = " · ".join(
                    x for x in (
                        ro.get("meta_person") or (m.get("subject") or {}).get("display_name") or "",
                        ro.get("meta_scene") or (m.get("scene") or {}).get("name") or "",
                        ro.get("meta_theme") or m.get("theme_zh") or "",
                    ) if x
                )
                print(f"  - {m.get('card_id')} | {title} | seed={r.get('queue_seed') or r.get('seed')}")
        else:
            print(f"❌ 未找到匹配卡片：{args.card}")
        sys.exit(1)

    priv = card.get("_private") or {}
    ro = card.get("_render_output") or {}
    render_cfg = card.get("render") or {}
    subj = card.get("subject") or {}

    prompt = str(priv.get("render_prompt") or ro.get("prompt") or "").strip()
    if not prompt or "{{BODY" in prompt:
        print("❌ 该卡缺少已展开的 render_prompt，无法直接重渲（请先执行 render）")
        sys.exit(1)

    person = str(ro.get("meta_person") or subj.get("display_name") or "").strip()
    scene = str(ro.get("meta_scene") or (card.get("scene") or {}).get("name") or "").strip()
    base_theme = str(ro.get("meta_theme") or card.get("theme_zh") or "").strip()
    narrative = str(ro.get("meta_narrative") or (card.get("director") or {}).get("story_elevation_zh") or "").strip()
    lighting = str(ro.get("meta_lighting_display") or (card.get("director") or {}).get("lighting_palette_zh") or "").strip()
    style = str(ro.get("meta_style_display") or (card.get("director") or {}).get("style_recipe_zh") or "").strip()

    orig_wf = normalize_workflow_name(
        render_cfg.get("queue_workflow") or render_cfg.get("workflow_config") or get_default_workflow_name()
    )
    target_wf = normalize_workflow_name(args.workflow) if getattr(args, "workflow", None) else orig_wf

    if getattr(args, "random_seed", False):
        seed_val = None
        seed_mode = "random"
        seed_source = "random"
    elif getattr(args, "seed", None) is not None:
        seed_val = int(args.seed)
        seed_mode = "explicit"
        seed_source = "cli:--seed"
    else:
        seed_val, seed_source = resolve_card_effective_seed(card)
        seed_mode = "lock"
        if seed_source == "fallback_generated":
            print(f"⚠️ 未在历史记录中找到原卡 seed，已生成兜底 seed={seed_val}")

    width, height = _resolve_rerender_size(
        card,
        orig_wf,
        target_wf,
        getattr(args, "width", None),
        getattr(args, "height", None),
    )

    rerender_theme = _build_rerender_theme(
        person,
        scene,
        base_theme,
        seed_mode=seed_mode,
        orig_wf=orig_wf,
        target_wf=target_wf,
        custom_tag=getattr(args, "tag", "") or "",
    )
    expected_filename = f"{_sanitize_archive_stem(person, scene, rerender_theme)}.png"

    submit_args = [
        str(SCRIPT_DIR.parent / "gpu-pipeline" / "cu-submit.sh"),
        "--prompt", prompt,
    ]
    if person and scene and rerender_theme and narrative and lighting and style:
        submit_args += [
            "--person", person,
            "--scene", scene,
            "--theme", rerender_theme,
            "--narrative", narrative,
            "--lighting", lighting,
            "--style", style,
        ]
    else:
        submit_args.append("--raw")
        if person:
            submit_args += ["--person", person]
        if scene:
            submit_args += ["--scene", scene]
        if rerender_theme:
            submit_args += ["--theme", rerender_theme]
        if narrative:
            submit_args += ["--narrative", narrative]
        if lighting:
            submit_args += ["--lighting", lighting]
        if style:
            submit_args += ["--style", style]

    raw_lora = subj.get("lora")
    if raw_lora:
        from resolver.role_resolver import resolve_lora_for_workflow
        try:
            resolved_lora = resolve_lora_for_workflow(raw_lora, target_wf)
        except ValueError as exc:
            print(f"❌ {exc}")
            sys.exit(1)
        submit_args += ["--lora", resolved_lora]

    if width and height:
        submit_args += ["--width", str(width), "--height", str(height)]
    if target_wf:
        submit_args += ["--workflow", target_wf]
    if seed_val is not None:
        submit_args += ["--seed", str(seed_val)]
    import uuid
    submit_args += ["--idempotency-key", f"rerender:{card.get('card_id')}:{uuid.uuid4().hex[:12]}"]
    if getattr(args, "reply_id", None) not in (None, "", "null"):
        submit_args += ["--reply-id", str(args.reply_id)]

    print(
        f"🎞️ 重渲目标：{person} · {scene} · {base_theme} ({card.get('card_id')})\n"
        f"   工作流：{orig_wf} → {target_wf} | 尺寸：{width}×{height} | "
        f"种子：{seed_val if seed_val is not None else '随机'} ({seed_source})\n"
        f"   输出名：{expected_filename}"
    )

    if getattr(args, "dry_run", False):
        import shlex
        print("✨ [DRY-RUN] Rerender simulation successful.")
        print(f"  Command: bash {shlex.join(submit_args)}")
        return

    print("🚀 提交重渲任务...")
    result = subprocess.run([_find_bash_bin()] + submit_args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    print(result.stdout)
    if result.returncode != 0:
        print(result.stderr[:500])
        sys.exit(result.returncode)


def _active_queue_card_ids() -> set:
    """读取当前活跃（非终态）队列中的 card_id，防止误删正在排队的卡。"""
    from card_config import TMP_DIR

    active = set()
    qpath = Path(TMP_DIR) / "cu-queue.json"
    if not qpath.is_file():
        return active
    try:
        data = json.loads(qpath.read_text(encoding="utf-8"))
        for job in data.get("jobs") or []:
            if not isinstance(job, dict):
                continue
            if str(job.get("state") or "") in ("pending", "leased", "running", "retry_wait", "paused"):
                cid = str(job.get("card_id") or "").strip()
                if cid:
                    active.add(cid)
    except Exception:
        pass
    return active


def cmd_prune(args):
    """扫描并清理孤儿卡/失败残留/过期废单（默认仅预览，加 --yes 才执行删除）。"""
    import time
    from card_config import load_system_config

    cfg = load_system_config() or {}
    archive_raw = str(cfg.get("output_dir_archive") or "").strip()
    local_raw = str(cfg.get("output_dir") or "").strip()
    archive_dir = Path(archive_raw).expanduser() if archive_raw else None
    local_dir = Path(local_raw).expanduser() if local_raw else None

    archive_mounted = bool(archive_dir and archive_dir.is_dir())
    existing_imgs = set()
    for d in (archive_dir, local_dir):
        if d and d.is_dir():
            for p in d.glob("*.png"):
                existing_imgs.add(p.name)

    active_cids = _active_queue_card_ids()
    now = time.time()
    stale_sec = max(1, int(getattr(args, "stale_hours", 24) or 24)) * 3600
    draft_sec = max(1, int(getattr(args, "draft_days", 7) or 7)) * 86400
    include_drafts = bool(getattr(args, "include_drafts", False))
    apply_delete = bool(getattr(args, "yes", False))

    buckets = {
        "missing_image": [],
        "failed_no_image": [],
        "stale_pending": [],
        "old_drafts": [],
    }

    if CARDS_DIR.is_dir():
        for fp in sorted(CARDS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                c = json.loads(fp.read_text(encoding="utf-8"))
                mtime = fp.stat().st_mtime
            except Exception:
                continue
            cid = str(c.get("card_id") or fp.stem).strip()
            if cid in active_cids:
                continue
            st = str(c.get("status") or "").strip()
            rimg = str(c.get("render_image") or "").strip()
            age = now - mtime

            if rimg:
                if archive_mounted and rimg not in existing_imgs:
                    buckets["missing_image"].append((fp, cid, st, rimg))
                continue

            if st == "failed":
                buckets["failed_no_image"].append((fp, cid, st, ""))
            elif st in ("submitted", "queued", "rendering") and age >= stale_sec:
                buckets["stale_pending"].append((fp, cid, st, ""))
            elif include_drafts and st in ("draft", "filled", "validated") and age >= draft_sec:
                buckets["old_drafts"].append((fp, cid, st, ""))

    labels = [
        ("missing_image", "失图孤儿卡（PNG 已不存在）"),
        ("failed_no_image", "失败无图残留卡（status=failed）"),
        ("stale_pending", f"过期废单（queued/submitted 超过 {int(stale_sec // 3600)}h）"),
        ("old_drafts", f"旧草稿（draft/filled/validated 超过 {int(draft_sec // 86400)} 天）"),
    ]
    if not archive_mounted and archive_raw:
        print(f"⚠️ 归档目录未挂载（{archive_raw}），已自动跳过「失图孤儿卡」检测以防误删。")

    to_delete = []
    for key, title in labels:
        items = buckets[key]
        if key == "old_drafts" and not include_drafts:
            continue
        print(f"• {title}：{len(items)} 张")
        for fp, cid, st, rimg in items[:15]:
            extra = f" -> {rimg}" if rimg else ""
            print(f"    - {fp.name} [{st}]{extra}")
        if len(items) > 15:
            print(f"    ... 另有 {len(items) - 15} 张")
        to_delete.extend(items)

    if not to_delete:
        print("✨ 卡片目录很干净，没有可清理的孤儿/废单。")
        return

    if not apply_delete:
        print(f"\n🔎 共发现 {len(to_delete)} 张可清理卡片（当前为预览模式，未删除）。")
        print("   确认删除请追加 --yes（如需顺带清旧草稿可加 --include-drafts）。")
        return

    removed = 0
    for fp, _cid, _st, _rimg in to_delete:
        try:
            fp.unlink(missing_ok=True)
            removed += 1
        except Exception as exc:
            print(f"⚠️ 删除失败 {fp.name}: {exc}")
    print(f"\n🧹 清理完成：已删除 {removed}/{len(to_delete)} 张无用卡片 JSON。")


def cmd_queue(args):
    """队列管理：调用 cu-queue.py 执行各种动作"""
    # 构造 cu-queue.py 的执行参数
    queue_script = SCRIPT_DIR.parent / "gpu-pipeline" / "cu-queue.py"

    cmd_args = [sys.executable, str(queue_script), args.action]

    if args.action == "clear":
        if getattr(args, "force", False):
            cmd_args.append("--force")
    elif args.action == "remove":
        if getattr(args, "job_id", None):
            cmd_args += ["--job-id", args.job_id]
        elif getattr(args, "position", None) is not None:
            cmd_args += ["--position", str(args.position)]
        elif getattr(args, "fingerprint", None) is not None:
            cmd_args += ["--fingerprint", args.fingerprint]
        else:
            print("❌ remove 操作需要指定 --job-id、--position 或 --fingerprint")
            sys.exit(1)

    result = subprocess.run(cmd_args)
    sys.exit(result.returncode)


DOC_MAP = {
    "pitfalls": "cli/CHECK_PITFALLS.md",
    "draw": "cli/DRAW_GUIDE.md",
    "commands": "webui/CARD_ENGINE_COMMANDS.md",
    "config": "webui/CONFIG_GUIDE.md",
}

# 短名之外的别名与关键词归一化：让 doc 也认文件名、doc 相对路径和常见叫法
_DOC_ALIASES = {
    "draw_guide": "draw",
    "check_pitfalls": "pitfalls",
    "card_engine_commands": "commands",
    "config_guide": "config",
    "cloud_draw": "cloud",
}
_DOC_KEYWORDS = [
    ("pitfall", "pitfalls"), ("避坑", "pitfalls"),
    ("draw_guide", "draw"), ("draw", "draw"), ("绘图", "draw"),
    ("command", "commands"), ("速查", "commands"),
    ("config", "config"), ("配置", "config"),
    ("cloud", "cloud"), ("云端", "cloud"),
]


def _resolve_doc_name(raw):
    """把任意输入归一化为 DOC_MAP 短名：短名/文件名/相对路径/关键词均可。"""
    key = str(raw or "").strip().lower()
    if key in DOC_MAP:
        return key
    base = key.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if base.endswith(".md"):
        base = base[:-3]
    if base in _DOC_ALIASES:
        return _DOC_ALIASES[base]
    for kw, name in _DOC_KEYWORDS:
        if kw in base:
            return name
    return None


def cmd_doc(args):
    """打印指定的设计与维护手册文档的全部内容。"""
    import difflib

    raw = getattr(args, "name", "pitfalls") or "pitfalls"
    doc_name = _resolve_doc_name(raw)
    if doc_name is None:
        pool = list(DOC_MAP) + [Path(v).name.lower() for v in DOC_MAP.values()]
        close = difflib.get_close_matches(str(raw).strip().lower(), pool, n=1, cutoff=0.4)
        print(f"❌ 未知文档：{raw}")
        print(f"   可用短名：{' / '.join(DOC_MAP)}（也接受 doc 下的文件名或路径，如 CHECK_PITFALLS.md）")
        if close:
            print(f"   💡 你是不是想要：{close[0]}")
        sys.exit(2)
    filename = DOC_MAP[doc_name]

    doc_path = SCRIPT_DIR.parent.parent / "doc" / Path(filename)
    if not doc_path.exists():
        print(f"❌ 未找到对应文档：{doc_path}")
        sys.exit(1)
    try:
        content = doc_path.read_text(encoding="utf-8")
        print(content)
    except Exception as e:
        print(f"❌ 读取文档失败：{e}")
        sys.exit(1)


_PERSPECTIVE_SHORT = ("颜射", "后入", "丝袜", "偷拍")
_PERSPECTIVE_FULL = ("颜射视角", "后入视角", "丝袜视角", "偷拍视角")
_PERSPECTIVE_GENERIC = frozenset({
    "特殊视角", "视角库", "perspective", "perspective_scenes",
})


def _load_scene_catalog():
    catalog = []
    lib_dir = SCRIPT_DIR / "libraries"
    if not lib_dir.exists():
        return catalog
    for p in sorted(lib_dir.glob("*.json")):
        if p.name == "registry.json":
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        items = data.get("items", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        for item in items:
            if not isinstance(item, dict):
                continue
            theme = item.get("scene_theme") or item.get("prompt") or ""
            catalog.append({
                "label": item.get("label") or item.get("scene") or "",
                "library": p.stem,
                "tags": item.get("tags", []) or [],
                "moods": item.get("moods", []) or [],
                "notes": item.get("notes") or "",
                "theme": theme[:80] + "..." if len(theme) > 80 else theme,
                "theme_full": theme,
            })
    return catalog


def _dedupe_scene_matches(matches):
    seen = set()
    out = []
    for m in matches:
        if m["label"] not in seen:
            seen.add(m["label"])
            out.append(m)
    return out


def _print_scene_matches(matches, miss_as_custom=False):
    if matches:
        print(f"✨ 找到 {len(matches)} 个匹配场景 (最多展示前 15 条)：")
        print("-" * 80)
        for idx, m in enumerate(matches[:15], 1):
            tags_str = f" | 标签: {','.join(m['tags'])}" if m["tags"] else ""
            print(f"  {idx}. 🎬 \033[32m{m['label']}\033[0m ({m['library']}){tags_str}")
            print(f"     💡 描述: {m['theme']}")
        print("-" * 80)
    else:
        print("❌ 未在场景库中找到匹配场景")
        if miss_as_custom:
            print("💡 库外场景：原词传 create/chain --scene 即可（manual-custom），fill 必写英文 scene.keywords。")
    print()


def _search_scene_pool(raw):
    """主题/视角分类词 → (说明, 过滤函数)；地点查询返回 None。"""
    if scene_requests_perspective_theme(raw):
        raw_l = raw.lower()
        if raw in _PERSPECTIVE_GENERIC or raw_l in _PERSPECTIVE_GENERIC:
            return (
                "perspective_scenes 全库",
                lambda m: m["library"] == "perspective_scenes",
            )
        for word in _PERSPECTIVE_FULL:
            if word in raw:
                return (f"{word} 池", lambda m, w=word: w in (m.get("label") or ""))
    is_theme = is_pure_scene_theme_classifier(raw) or raw in {
        "古风", "古风场景", "古风主题", "古代", "古代场景", "古代主题",
        "ancient", "ancient theme", "ancient_scenes",
    }
    if not is_theme:
        return None
    routes = (
        (scene_requests_school_theme, "school_scenes"),
        (scene_requests_medical_theme, "medical_scenes"),
        (scene_requests_workplace_theme, "workplace_scenes"),
        (scene_requests_sm_theme, "sm_scenes"),
        (scene_requests_ancient_theme, "ancient_scenes"),
        (scene_requests_special_theme, "special_scenes"),
        (scene_requests_general_theme, "general_scenes"),
    )
    for checker, lib in routes:
        if checker(raw):
            return (lib, lambda m, lib=lib: m["library"] == lib)
    return None


def cmd_search(args):
    """搜索场景和角色预设，支持模糊和拼音匹配。"""
    has_query = False

    # 中文别名 → 英文 tag 映射（搜中文时自动扩展英文 tag）
    SCENE_ALIAS_MAP = {
        "生活": "daily", "日常": "daily", "生活感": "daily", "日常感": "daily",
        "生活化": "daily", "更日常": "daily", "市井": "daily",
        "反差": "contrast", "反差感": "contrast", "强反差": "contrast",
        "sm": "sm", "捆绑": "bondage", "调教": "discipline",
        "医院": "medical", "诊室": "medical",
        "学校": "school", "教室": "school", "校园": "school",
    }

    if getattr(args, "scene", None):
        has_query = True
        raw_scene = str(args.scene).strip()
        q = raw_scene.lower()
        extra_tags = [SCENE_ALIAS_MAP[k] for k in SCENE_ALIAS_MAP if k in q]
        catalog = _load_scene_catalog()
        pool = _search_scene_pool(raw_scene)

        if extra_tags and not pool:
            print(f"🔍 正在检索场景库，关键字: '{q}' (展开别名: {', '.join(extra_tags)}) ...\n")
        else:
            print(f"🔍 正在检索场景库，关键字: '{q}' ...\n")

        if raw_scene in _PERSPECTIVE_SHORT:
            print(f"⚠️ 短词不进视角池。请改传「{raw_scene}视角」，create/chain 才会随机该视角。\n")

        if pool:
            pool_name, filt = pool
            matches = _dedupe_scene_matches([m for m in catalog if filt(m)])
            print(f"📌 「{raw_scene}」→ create/chain --scene {raw_scene} 随机 {pool_name}（{len(matches)}）。勿手拣。\n")
            _print_scene_matches(matches)
        else:
            ascii_short = len(q) <= 2 and q.isascii()
            matches = []
            for item in catalog:
                label = item.get("label") or ""
                tags = item.get("tags") or []
                moods = item.get("moods") or []
                if ascii_short:
                    hay = " ".join([label] + tags + moods).lower()
                else:
                    hay = " ".join(
                        [label, item.get("theme_full") or "", item.get("notes") or ""] + tags + moods
                    ).lower()
                tag_match = extra_tags and any(t in tags or t in moods for t in extra_tags)
                if q in hay or tag_match:
                    matches.append(item)
            _print_scene_matches(_dedupe_scene_matches(matches), miss_as_custom=True)

    if getattr(args, "person", None):
        has_query = True
        q = str(args.person).strip().lower()
        print(f"🔍 正在检索素人身份库/明星库，关键字: '{q}' ...\n")
        
        matches = []
        try:
            from resolver.role_resolver import load_amateurs
            presets = load_amateurs()
            profiles = presets.get("profiles", {}) or {}
            for key, val in profiles.items():
                if not isinstance(val, dict):
                    continue
                disp = val.get("display_name") or ""
                raw_tiers = val.get("body_tiers")
                if not isinstance(raw_tiers, dict) or not raw_tiers:
                    from card_blind_body import derive_tiers_from_body_text
                    raw_tiers = derive_tiers_from_body_text(str(val.get("body_shape") or ""), profile_key=key)
                tiers_summary = format_blind_summary_inline(raw_tiers)
                match_text = " ".join([key, disp, tiers_summary]).lower()
                if q in match_text:
                    matches.append({
                        "key": key,
                        "display_name": disp,
                        "tiers_summary": tiers_summary,
                    })
        except Exception:
            pass

        celeb_matches = []
        try:
            from resolver.role_resolver import CONFIG_DIR as _CELEB_CONFIG_DIR, is_celebrity_disabled
            celebs_path = _CELEB_CONFIG_DIR / "celebrities.json"
            if celebs_path.exists():
                raw_celebs = json.loads(celebs_path.read_text(encoding="utf-8"))
                for pool_name, pool in raw_celebs.items():
                    if not isinstance(pool, dict):
                        continue
                    for lora_key, val in pool.items():
                        name = val[0] if isinstance(val, (list, tuple)) and val else str(val)
                        trig = val[1] if isinstance(val, (list, tuple)) and len(val) > 1 else name
                        match_text = " ".join([str(name), str(trig), str(lora_key)]).lower()
                        if q in match_text:
                            for entry in celeb_matches:
                                if entry["name"] == name:
                                    if pool_name not in entry["pools"]:
                                        entry["pools"].append(pool_name)
                                    break
                            else:
                                celeb_matches.append({
                                    "name": str(name),
                                    "trigger": str(trig),
                                    "lora_key": str(lora_key),
                                    "pools": [pool_name],
                                    "disabled": is_celebrity_disabled(str(name)),
                                })
        except Exception:
            pass

        if matches:
            print(f"✨ 找到 {len(matches)} 个匹配角色/身份 (最多展示前 15 条)：")
            print("-" * 80)
            for idx, m in enumerate(matches[:15], 1):
                print(f"  {idx}. 👥 \033[36m{m['display_name']}\033[0m (key: \033[33m{m['key']}\033[0m)")
                print(f"     💡 档位: {m['tiers_summary']}")
            print("-" * 80)

        if celeb_matches:
            print(f"🌟 找到 {len(celeb_matches)} 个匹配明星 (最多展示前 15 条)：")
            print("-" * 80)
            for idx, m in enumerate(celeb_matches[:15], 1):
                status = " \033[31m[已禁用]\033[0m" if m["disabled"] else ""
                pools = "/".join(m["pools"])
                print(f"  {idx}. 🌟 \033[36m{m['name']}\033[0m{status} (LoRA: \033[33m{m['lora_key']}\033[0m · 池: {pools})")
                print(f"     💡 触发词: {m['trigger']}")
            print("-" * 80)

        if not matches and not celeb_matches:
            print("❌ 未在角色库/明星库中找到匹配角色")
            print("💡 库外角色：原词直接 --person 即可，不必搜到才传。")
        print()

    trope_query = getattr(args, "trope", None)
    if trope_query:
        has_query = True
        q = str(trope_query).strip().lower()
        print(f"🔍 正在检索特色桥段，关键字: '{q}' ...\n")
        from trope_runtime import load_tropes_config
        cfg = load_tropes_config().get("tropes", {})
        found_any = False
        for p_id, p_data in cfg.items():
            name = p_data.get("name", "")
            cat = p_data.get("category", "")
            desc = str(p_data.get("description") or "").strip()
            aliases = [
                str(a).lower()
                for a in (list(p_data.get("explicit_aliases") or []) + list(p_data.get("aliases") or []))
                if a
            ]
            variants = p_data.get("variants", {})
            matched_vars = []
            for v_id, v_data in variants.items():
                v_name = v_data.get("name", "")
                v_aliases = [a.lower() for a in v_data.get("aliases", [])]
                kws = [k.lower() for k in v_data.get("keywords", [])]
                v_desc = str(v_data.get("description") or "").strip()
                match_text = " ".join(
                    [name, v_name, desc, v_desc] + aliases + v_aliases + kws
                ).lower()
                if q in match_text or q in ("all", "*", "桥段", "体位", "动作"):
                    matched_vars.append((v_id, v_data))
            if matched_vars or q in name.lower() or any(q in a for a in aliases) or (desc and q in desc.lower()):
                found_any = True
                print(f"✨ 桥段: \033[36m{name}\033[0m · {cat}")
                if desc:
                    print(f"   📖 说明: {desc}")
                all_trigs = list(dict.fromkeys(
                    list(p_data.get("explicit_aliases") or []) + list(p_data.get("aliases") or [])
                ))
                trig = "、".join(all_trigs)
                if trig:
                    print(f"   🔑 触发: {trig}")
                cli_name = (all_trigs or [name])[0]
                if p_id == "deepthroat":
                    print(f"   抽卡: create/chain --trope {cli_name}  或  --trope {cli_name}:变体名  或  --trope {cli_name}:变体名:全插/半插")
                else:
                    print(f"   抽卡: create/chain --trope {cli_name}")
                print("   可选用变体:")
                target_vars = matched_vars if matched_vars else list(variants.items())
                for v_id, v_data in target_vars:
                    v_name = v_data.get("name") or v_id
                    v_desc = str(v_data.get("description") or "").strip()
                    trigs = list(dict.fromkeys(
                        list(v_data.get("aliases") or []) + list(v_data.get("keywords") or [])
                    ))
                    print(f"     • \033[32m{v_name}\033[0m  传参: \033[33m{cli_name}:{v_name}\033[0m")
                    if v_desc:
                        print(f"       📖 {v_desc}")
                    if trigs:
                        print(f"       🔑 触发: {', '.join(trigs)}")
                print("-" * 80)
        if not found_any:
            print("❌ 未找到匹配的特色桥段。")
            print("💡 当前可用桥段: 深喉 (变体: 第一人称、第三人称)；鱼眼")
        print()

    if not has_query:
        print("❌ 错误: 请指定 --scene, --person 或 --trope 关键字进行搜索。")
        print("  例: python3 card_cli.py search --scene 教室")
        print("  例: python3 card_cli.py search --scene 校园")
        print("  例: python3 card_cli.py search --scene 颜射视角")
        print("  例: python3 card_cli.py search --person jk")
        print("  例: python3 card_cli.py search --trope 深喉")
        print("  例: python3 card_cli.py search --trope 鱼眼")
        sys.exit(1)


def _load_json_arg(json_str=None, json_file=None, label="JSON"):
    if json_file:
        p = Path(json_file).expanduser()
        if not p.exists():
            print(f"❌ {label} 文件不存在: {p}")
            sys.exit(1)
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"❌ {label} 文件解析失败: {exc}")
            sys.exit(1)
    if json_str:
        try:
            return json.loads(json_str)
        except Exception as exc:
            print(f"❌ {label} 参数解析失败: {exc}")
            sys.exit(1)
    return None


def cmd_storyboard(args):
    """第五种顶层模式：分镜模式（Storyboard Mode）"""
    import argparse as _argparse
    from card_storyboard import (
        StoryboardError,
        confirm_storyboard,
        edit_storyboard,
        format_anchor_summary,
        format_confirmation_table,
        format_storyboard_director_tips,
        init_storyboard_from_card,
        init_storyboard_from_template_card,
        load_storyboard,
        plan_storyboard,
        prepare_fill_template,
        redact_storyboard_for_ai,
        retry_storyboard_frame,
        run_storyboard,
    )

    action = getattr(args, "sb_action", None)
    try:
        if action == "init":
            from_card = getattr(args, "from_card", None)
            frames = getattr(args, "frames", 3)
            user_input = str(getattr(args, "user_input", "") or "").strip()
            title_zh = str(getattr(args, "title", "") or "").strip()
            lock_strategy = str(getattr(args, "lock_strategy", "face_lock") or "face_lock")
            seed_override = getattr(args, "seed", None)
            base_outfit = getattr(args, "base_outfit", None)

            if from_card:
                sb = init_storyboard_from_card(
                    from_card,
                    frames=frames,
                    user_input=user_input,
                    title_zh=title_zh,
                    lock_strategy=lock_strategy,
                    seed_override=seed_override,
                    base_outfit_override=base_outfit,
                )
            else:
                from card_core import initialize_new_card
                w_arg = getattr(args, "width", None)
                h_arg = getattr(args, "height", None)
                size_arg = f"{w_arg}x{h_arg}" if (w_arg and h_arg) else None
                create_ns = _argparse.Namespace(
                    mode=getattr(args, "mode", "amateur") or "amateur",
                    scene=getattr(args, "scene", None),
                    person=getattr(args, "person", None),
                    profile=getattr(args, "profile", "default") or "default",
                    user_input=user_input or "分镜模式全新起盘",
                    workflow=getattr(args, "workflow", None),
                    aspect=getattr(args, "aspect", None),
                    size=size_arg,
                    width=w_arg,
                    height=h_arg,
                    seed=seed_override,
                    bundle=getattr(args, "bundle", None),
                    no_bundle=getattr(args, "no_bundle", False),
                    no_blind=getattr(args, "no_blind", False),
                    stage=getattr(args, "stage", None),
                    trope=getattr(args, "trope", None),
                    workflow_mode="storyboard",
                )
                template_card, template_path, _, _ = initialize_new_card(create_ns)
                try:
                    sb = init_storyboard_from_template_card(
                        template_card,
                        frames=frames,
                        user_input=user_input,
                        title_zh=title_zh,
                        lock_strategy=lock_strategy,
                        seed_override=seed_override,
                        base_outfit_override=base_outfit,
                    )
                finally:
                    # 清理临时骨架卡，保持 cards/ 目录干净
                    try:
                        if template_path and Path(template_path).exists():
                            Path(template_path).unlink()
                    except OSError:
                        pass

            print(format_anchor_summary(sb))
            print()
            print(format_storyboard_director_tips(sb["frame_total"]))
            scene_kw = str(((sb.get("anchor") or {}).get("scene") or {}).get("keywords") or "").strip()
            if scene_kw:
                print(f"\nscene_keywords={scene_kw}")
            print(f"storyboard_id={sb['storyboard_id']}")
            print("💡 下一步：请编写 N 格分镜大纲 JSON，执行 storyboard plan --id <sb_id> --plan-file <plan.json> 后展示确认表。")
            return sb["storyboard_id"]

        if action == "plan":
            plan_data = _load_json_arg(
                getattr(args, "plan_json", None),
                getattr(args, "plan_file", None),
                label="plan",
            )
            if not isinstance(plan_data, dict):
                print("❌ storyboard plan 需要 --plan-file 或 --plan-json")
                sys.exit(1)
            sb, warnings = plan_storyboard(args.id, plan_data)
            for w in warnings:
                print(f"⚠️  {w}")
            print(format_confirmation_table(sb))
            print(f"\nstoryboard_id={sb['storyboard_id']}")
            print("NEXT=WAIT_USER_CONFIRM")
            print("FORBIDDEN=confirm,prepare-fill,run")
            print("🔒 [停步契约] 本回合必须结束并将上方确认表展示给用户，等用户回复「1」或「画」后再执行 storyboard confirm 与 storyboard run。")
            return sb["storyboard_id"]

        if action == "show":
            sb = load_storyboard(args.id)
            if getattr(args, "json", False):
                print(json.dumps(redact_storyboard_for_ai(sb), ensure_ascii=False, indent=2))
            else:
                print(format_confirmation_table(sb))
            return sb["storyboard_id"]

        if action == "edit":
            patch_data = _load_json_arg(
                getattr(args, "patch_json", None),
                getattr(args, "patch_file", None),
                label="patch",
            )
            sb = edit_storyboard(
                args.id,
                frame_index=getattr(args, "frame", None),
                patch_data=patch_data,
                frames_total=getattr(args, "frames", None),
                seed_override=getattr(args, "seed", None),
                title_zh=getattr(args, "title", None),
                base_outfit=getattr(args, "base_outfit", None),
            )
            print(format_confirmation_table(sb))
            print(f"\nstoryboard_id={sb['storyboard_id']} (已重置为 {sb['status']}，须重新确认)")
            return sb["storyboard_id"]

        if action == "confirm":
            sb = confirm_storyboard(args.id)
            print(f"✅ 分镜已确认：{sb['storyboard_id']}（{sb['frame_total']} 格 · status={sb['status']}）")
            print("💡 下一步：执行 storyboard prepare-fill --id <sb_id> 导出批量填槽模板，填完后执行 storyboard run。")
            return sb["storyboard_id"]

        if action == "prepare-fill":
            out_path = prepare_fill_template(args.id)
            print(f"📝 分镜批量填槽模板已导出 → {out_path}")
            return str(out_path)

        def _render_card_cb(card):
            from card_rendering import _render_card_outputs
            _render_card_outputs(card, persist=True, echo=False)

        def _check_card_cb(card):
            from card_validation import check_card as _check_card
            card, changed_flag = auto_fix_card(card)
            if changed_flag:
                save_card(card)
            return _check_card(
                card,
                chain_mode=True,
                render_silent=cmd_render_silent,
                run_bash=run_bash,
                cjk_clean_slots=CJK_CLEAN_TARGET_SLOTS,
            )

        def _submit_card_cb(card):
            cmd_submit(_argparse.Namespace(card=card["card_id"], confirm=True))
            updated = load_card(card["card_id"], default=card) or card
            return {
                "job_id": (updated.get("render") or {}).get("queue_job_id"),
                "status": updated.get("status"),
            }

        if action == "run":
            fill_data = _load_json_arg(
                getattr(args, "fill_json", None),
                getattr(args, "fill_file", None),
                label="fill",
            )
            if fill_data is None:
                print("❌ storyboard run 需要 --fill-file 或 --fill-json")
                sys.exit(1)
            res = run_storyboard(
                args.id,
                fill_data,
                dry_run=bool(getattr(args, "dry_run", False)),
                keep_failed_cards=bool(getattr(args, "keep_failed_cards", False)),
                render_fn=_render_card_cb,
                check_fn=_check_card_cb,
                submit_fn=_submit_card_cb,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            if not res.get("ok"):
                sys.exit(1)
            return res

        if action == "retry":
            fill_item = _load_json_arg(
                getattr(args, "fill_json", None),
                getattr(args, "fill_file", None),
                label="retry fill",
            )
            if not isinstance(fill_item, dict):
                print("❌ storyboard retry 需要 --fill-file 或 --fill-json（单格 JSON 对象）")
                sys.exit(1)
            res = retry_storyboard_frame(
                args.id,
                args.frame,
                fill_item,
                jitter_seed=bool(getattr(args, "jitter_seed", False)),
                dry_run=bool(getattr(args, "dry_run", False)),
                render_fn=_render_card_cb,
                check_fn=_check_card_cb,
                submit_fn=_submit_card_cb,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            if not res.get("ok"):
                sys.exit(1)
            return res

        if action == "status":
            sb = load_storyboard(args.id)
            summary = {
                "storyboard_id": sb["storyboard_id"],
                "title_zh": sb["title_zh"],
                "status": sb["status"],
                "frame_total": sb["frame_total"],
                "source_mode": sb.get("source_mode"),
                "source_card_id": sb.get("source_card_id"),
                "identity_lock": sb.get("identity_lock"),
                "frames": [
                    {
                        "frame_index": fr["frame_index"],
                        "shot_title_zh": fr["shot_title_zh"],
                        "status": fr["status"],
                        "card_id": fr.get("card_id"),
                        "job_id": fr.get("job_id"),
                        "seed_override": fr.get("seed_override"),
                        "history_count": len(fr.get("history_card_ids") or []),
                    }
                    for fr in (sb.get("frames") or [])
                ],
            }
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return summary

        print(f"❌ 未知的 storyboard 子动作: {action}")
        sys.exit(1)
    except StoryboardError as exc:
        print(f"❌ [分镜模式] {exc}")
        sys.exit(1)
