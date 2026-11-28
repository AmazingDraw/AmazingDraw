#!/usr/bin/env python3
"""
template_bundle.py — 结构化 JSON 词库打包加载器（v3.0）
===========================================================
整合并过滤 AI 组装 Prompt 所需的各类组件模板（饰品、宠物、纹身），
不包含具体的场景数据库（场景由卡片引擎前端/配置库主导）。
道具走场景库 `prop_hint`，不再走独立 JSON 词库。

使用示例：
  ① 无场景兜底（甜美/项链/耳饰/眼镜）。create/chain 的 `--bundle auto` 不走这里，而走场景路由：
    python3 scripts/card-engine/template_bundle.py --auto

  ② 精准定向提取（按需拉取指定文件的指定章节；可加 --sample N 对大表格按类随机抽样）：
    python3 scripts/card-engine/template_bundle.py --sections "tattoo:图案速查|皮肤融合,pets:猫" --sample 10
    → 返回：定向过滤后的章节内容

  ③ 仅返回词库索引（轻量化导航目录）：
     python3 scripts/card-engine/template_bundle.py --index-only
     → 返回：所有可用 JSON 组件的章节标题索引

# ═══════════════════════════════════════════════════════════════
# 🔧 维护注意事项（模板文件更新时必读）
# ═══════════════════════════════════════════════════════════════
#
# 词库真相源是 templates-jav/ 下的 markdown，JSON 由转换脚本生成：
#   python3 scripts/gpu-pipeline/md2json.py          # 重新生成全部
#   python3 scripts/gpu-pipeline/md2json.py tattoo   # 只转一个
#
# 以下变更 **不需要** 修改脚本：
#   ✅ 在 markdown 词库里增/删/改名任意章节和词条内容（重新跑 md2json.py 即可）
#
# 以下变更 **需要** 修改脚本：
#   ⚠️  词库目录位置变化 → 改 JSON_TEMPLATE_DIR
#   ⚠️  新增/删除注册的 JSON 词库文件 → 改 TEMPLATE_FILES 列表
#   ⚠️  --auto 默认章节匹配关键词变化 → 改 AUTO_SECTIONS 字典
# ═══════════════════════════════════════════════════════════════
"""

import json
import argparse
import random
import re
from pathlib import Path

# ─── 路径配置 ────────────────────────────────────────────────
SKILL_DIR = Path(__file__).resolve().parent.parent.parent
JSON_TEMPLATE_DIR = SKILL_DIR / "library" / "templates-json"

# ⚠️  只读 json 格式的文件，markdown 仅作查阅。未来若新增词库，在此注册 .json 即可。
TEMPLATE_FILES = [
    "accessories.json",
    "tattoo.json",
    "pets.json",
]

# ⚠️  章节名匹配到以下模式时跳过（索引/导航/生成规则类，无实际词库）
SKIP_SECTION_PATTERNS = [
    r"^📋\s*索引",
    r"^🎲\s*.*(生成|选择)",
    r"^📐\s*.*原则",
    r"^⚠️",
    r"^常见问题",
    r"^正确写法",
    r"^翻车词",
    r"^组合公式",
]

# ⚠️  --auto 模式自动加载的章节（按文件前缀 → 章节名关键词列表）
# 这些是 AI 组装 prompt 时几乎必读的章节，自动返回可省第二步调用。
# 模板文件增删章节时，如果 AI 的「必读」范围变化，更新此字典。
# 无场景时的 CLI `--auto` 兜底（create/chain 的 `--bundle auto` 走场景路由 expand_auto_bundle_spec）
AUTO_SECTIONS = {
    "accessories": ["甜美", "项链", "耳饰", "眼镜"],
}


def should_skip(section_name: str) -> bool:
    import re
    return any(re.search(p, section_name) for p in SKIP_SECTION_PATTERNS)


def _normalize_match_key(text: str) -> str:
    """去掉 /、空白与常见标点，便于「学院制服」命中「学院/制服」。"""
    import re
    return re.sub(r"[\s/\\|_·•\-—–,，.。:：;；()（）\[\]【】{}<>《》\"'`~～]+", "", str(text or ""))


def _section_key_matches(key: str, section_name: str) -> bool:
    """关键词匹配章节名：原文子串 或 规范化后子串。"""
    if not key:
        return False
    if key in section_name:
        return True
    nk, ns = _normalize_match_key(key), _normalize_match_key(section_name)
    return bool(nk) and nk in ns


def parse_sections(filepath: Path, content_only: bool = True) -> dict:
    """
    加载 JSON 词库（{章节名: [行数组]} 结构，由 md2json.py 生成）。
    索引/规则类章节按 SKIP_SECTION_PATTERNS 过滤。

    content_only=True  → {章节名: 内容字符串}
    content_only=False → {章节名: None}（仅索引）
    """
    if not filepath.exists() or filepath.suffix != ".json":
        return {}
    try:
        with open(filepath, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        items = ((k, v) for k, v in data.items() if not should_skip(k))
        if content_only:
            return {k: "\n".join(v) if isinstance(v, list) else v for k, v in items}
        return {k: None for k, _ in items}
    except Exception:
        return {}


def filter_sections(all_sections: dict, spec: str) -> dict:
    """
    按需过滤章节。
    spec 格式: "文件前缀:关键词1|关键词2,文件前缀2:关键词3"
    关键词模糊匹配章节名。
    """
    if not spec:
        return all_sections

    filtered = {}
    for item in spec.split(","):
        item = item.strip()
        if ":" not in item:
            continue
        file_prefix, section_keys = item.split(":", 1)
        file_prefix = file_prefix.strip()
        section_keys = [s.strip() for s in section_keys.split("|")]

        matched_file = None
        for fname in all_sections:
            if fname.startswith(file_prefix):
                matched_file = fname
                break
        if not matched_file:
            continue

        for sname, content in all_sections[matched_file].items():
            for key in section_keys:
                if _section_key_matches(key, sname):
                    filtered.setdefault(matched_file, {})[sname] = content
                    break

    return filtered


def auto_pick_sections(all_sections: dict) -> dict:
    """
    --auto 模式：按 AUTO_SECTIONS 字典自动挑选常用章节。
    不在字典中的文件 → 跳过。
    ⚠️  AUTO_SECTIONS 需与模板章节保持同步。
    """
    result = {}
    notices = []
    for fname, sections in all_sections.items():
        keys = AUTO_SECTIONS.get(fname)
        if not keys:
            continue
        matched = 0
        for sname, content in sections.items():
            for key in keys:
                if _section_key_matches(key, sname):
                    result.setdefault(fname, {})[sname] = content
                    matched += 1
                    break
        if matched == 0 and sections:
            notices.append(f"⚠️ {fname} 的 --auto 关键词 {keys} 未匹配到任何章节，请检查 AUTO_SECTIONS 是否与词库同步。")
    if notices:
        result["_notices"] = notices
    return result


_MD_TABLE_SEP_RE = re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$")


def _sample_table_rows(rows: list, limit: int, rng: random.Random) -> list:
    """对大表格行优先按最后一列类别分层轮询抽样，覆盖尽量多的类别；无类别列时均匀抽样。"""
    if len(rows) <= limit:
        return rows
    groups = {}
    for row in rows:
        cols = [c.strip() for c in row.strip().strip("|").split("|")]
        cat = cols[-1] if len(cols) >= 4 else ""
        groups.setdefault(cat, []).append(row)
    # 存在有意义的分组（至少 2 个不同类别且至少有 1 组含多条）时走分层轮询
    if len(groups) >= 2 and any(len(v) > 1 for v in groups.values()):
        keys = list(groups.keys())
        rng.shuffle(keys)
        for k in keys:
            rng.shuffle(groups[k])
        picked = []
        idx = 0
        while len(picked) < limit:
            progressed = False
            for k in keys:
                if idx < len(groups[k]):
                    picked.append(groups[k][idx])
                    progressed = True
                    if len(picked) >= limit:
                        break
            if not progressed:
                break
            idx += 1
        return picked
    return rng.sample(rows, limit)


def sample_markdown_tables(content: str, limit: int, rng: random.Random) -> str:
    """仅对超过 limit 行的 Markdown 表格做抽样，短表格与非表格规则文本原样保留。"""
    if not isinstance(content, str) or limit <= 0:
        return content
    lines = content.splitlines()
    out = []
    i = 0
    n = len(lines)
    while i < n:
        if (
            i + 1 < n
            and lines[i].lstrip().startswith("|")
            and _MD_TABLE_SEP_RE.match(lines[i + 1])
        ):
            header = lines[i]
            sep = lines[i + 1]
            j = i + 2
            rows = []
            while j < n and lines[j].lstrip().startswith("|"):
                rows.append(lines[j])
                j += 1
            out.append(header)
            out.append(sep)
            if len(rows) > limit:
                sampled = _sample_table_rows(rows, limit, rng)
                out.extend(sampled)
                out.append(f"> （已从 {len(rows)} 条中按类随机抽样 {len(sampled)} 条；去掉 --sample 可看全量）")
            else:
                out.extend(rows)
            i = j
        else:
            out.append(lines[i])
            i += 1
    return "\n".join(out)


def apply_sample_to_sections(sections_by_file: dict, limit: int, rng: random.Random) -> dict:
    if not limit or limit <= 0 or not isinstance(sections_by_file, dict):
        return sections_by_file
    out = {}
    for fname, sec_map in sections_by_file.items():
        if isinstance(sec_map, dict):
            out[fname] = {
                sname: sample_markdown_tables(content, limit, rng) if isinstance(content, str) else content
                for sname, content in sec_map.items()
            }
        else:
            out[fname] = sec_map
    return out


def main():
    p = argparse.ArgumentParser(description="词库一键加载")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--auto", action="store_true",
                      help="无场景兜底：只加载饰品甜美/项链/耳饰/眼镜。带场景请用 create --bundle")
    mode.add_argument("--sections", default=None,
                      help="按需加载章节: '文件前缀:关键词|关键词,...'")
    mode.add_argument("--index-only", action="store_true",
                      help="仅返回章节索引（标题），不含内容")
    p.add_argument("--sample", type=int, default=0,
                   help="对超过 N 行的大表格按类随机抽样 N 条（短规则节完整保留；默认 0 不抽样）")
    p.add_argument("--seed", type=int, default=None,
                   help="配合 --sample 使用的可选随机种子")
    args = p.parse_args()

    result = {}

    # ═══ 章节解析 ═══
    if args.sections or args.auto:
        # 有内容模式：解析完整内容
        all_sections = {}
        for filename in TEMPLATE_FILES:
            filepath = JSON_TEMPLATE_DIR / filename
            sections = parse_sections(filepath, content_only=True)
            if sections:
                all_sections[filename.replace(".json", "")] = sections
    else:
        # 索引模式：仅标题，无内容（轻量）
        all_sections = {}
        for filename in TEMPLATE_FILES:
            filepath = JSON_TEMPLATE_DIR / filename
            sections = parse_sections(filepath, content_only=False)
            if sections:
                all_sections[filename.replace(".json", "")] = list(sections.keys())

    # ═══ 按需过滤 ═══
    if args.auto:
        result["sections"] = auto_pick_sections(all_sections)
    elif args.sections:
        result["sections"] = filter_sections(all_sections, args.sections)
    else:
        result["sections"] = all_sections  # 仅索引

    if args.sample and args.sample > 0 and (args.sections or args.auto):
        rng = random.Random(args.seed)
        result["sections"] = apply_sample_to_sections(result["sections"], args.sample, rng)

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
