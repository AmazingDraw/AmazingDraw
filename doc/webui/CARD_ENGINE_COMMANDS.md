# 抽卡命令速查

> 工作目录：`cd scripts/card-engine` · 完整参数见 `python3 card_cli.py <子命令> --help`

---

## 一、连抽模式（默认主线）

### 1. 连抽 `chain`

```bash
python3 card_cli.py chain --count 3 --user-input "可爱风格"
python3 card_cli.py chain --count 3 --person "护士" --scene "诊室" --user-input "高冷风格"
python3 card_cli.py chain --count 3 --person "女警和OL" --scene "SM" --stage Y4,Y2 --user-input "双女反差"
python3 card_cli.py chain --resume <card_id>            # 自动 render → check → autofix → submit
python3 card_cli.py chain --resume <card_id> --dry-run  # 仅校验不入 GPU 队列
```

> 流程：**一次** `fill --json-file` 填完后逐张 `--resume`（引擎级全局串行，不会自动删旧草稿）。

### 2. 填词 `fill`

```bash
# 连抽主力：一次导入（勿拆 --phase）
python3 card_cli.py fill --card <id> --json-file fill.json
python3 card_cli.py fill --card <id> --json '{"theme_zh":"...","director":{...},"slots":{...},"story_elevation_zh":"...","lighting_palette_zh":"...","style_recipe_zh":"..."}'

# 常规精修可选分阶段（连抽禁止）
python3 card_cli.py fill --card <id> --phase director|slots|elevation
```

> 盲盒卡勿填 `body_shape`；人物气质写 `expression_gaze`（逐字段参数见 `fill --help`）。

### 3. 连抽修复 `mend`

```bash
python3 card_cli.py mend --card <id> --set slots.clothing --value "xxx" [--dry-run]
python3 card_cli.py mend --card <id> --get slots.clothing   # 读取字段
python3 card_cli.py mend --card <id> --reroll-body          # 重抽盲盒体型（多人卡支持 1|2|all 及 --stage）
python3 card_cli.py mend --card <id> --undo | --history     # 撤销 / 修改记录
```

---

## 二、常规单卡模式（精细打磨）

> 闭环：`create` → `fill` → `options --auto` → `patch`（按需）→ `present` → `render` → `check` → `submit --confirm`。

### 4. 创建 `create`

```bash
python3 card_cli.py create --user-input "可爱风格"
python3 card_cli.py create --person "女大学生" --scene "校园" --aspect portrait --user-input "高冷风格"
python3 card_cli.py create --person "母女" --stage Y5,Y2 --user-input "双女家庭日常"
python3 card_cli.py create --person "护士" --profile nurse-milk --seed 123456 --workflow moody_zit --bundle --user-input "加入宠物元素"
```

| 参数 | 说明 |
| :--- | :--- |
| `--user-input` | **必填**。风格/元素等用户补充 |
| `--person` | 角色身份；多人卡可传关系/组合（如 `母女`/`女医生和护士`/`双女`），1女1男自动收敛为单女盲盒，多女按 `{{BODY:1}}`/`{{BODY:2}}` 托管 |
| `--stage` | 显式指定年龄阶段 `Y1~Y5`；多人卡支持 `Y5,Y2` 或 `1:Y5,2:Y2`（母女/长晚辈默认 $Y_{\text{长}} > Y_{\text{晚}}$） |
| `--mode` | `amateur`（默认，开启体型盲盒 `{{BODY}}`）/ `celebrity` |
| `--bundle` | 扩充词库：不带值按场景扩一圈；带值指定章节（如 `"tattoo:图案速查"`） |
| `--no-blind` | 关闭体型盲盒，退回明文 `slots.body_shape` |
| `--trope` | 特色桥段：不带值随机；带值 `深喉[:机位][:全插\|半插]` / `鱼眼` |

### 5. 动态选项 `options`

```bash
python3 card_cli.py options --card <id> --auto   # 自动分配 6 个动态方向（推荐）
python3 card_cli.py options --card <id> --json '{"2":{"kind":"exposure","name":"裸露","emoji":"🍆","targets":["slots.clothing","director.exposure_mode"]}}'
```

### 6. 局部修改 `patch`

```bash
python3 card_cli.py patch --card <id> --direction 9                    # 组合如 51 须按位拆开多次传 --direction
python3 card_cli.py patch --card <id> --user-input "not nude"          # 只传文字/裸露指令，不拆数字
python3 card_cli.py patch --card <id> --set slots.tattoo --value "small pink heart"
python3 card_cli.py patch --card <id> --direction 2 --targets-json '{"slots.clothing":"pleated skirt hiked up, lace panties pulled aside","director.exposure_mode":"lower"}'
```

> 裸露改档须同步 `slots.clothing` 与 `director.exposure_mode` 并清除旧校验；常规 `lower` 保留掀/拨衣物，连抽 `chain` 走零遮挡。

### 7. 展示 `present`

```bash
python3 card_cli.py present --card <id> [--json | --compact]
```

> 必先跑 `options --auto`；`options` 会推进 `card.version`，若在 `check` 后重跑须重新 `check`（推荐顺序：`options → render → check → submit`）。

### 8. 渲染 / 检查 / 提交

```bash
python3 card_cli.py render --card <id>
python3 card_cli.py check --card <id>
python3 card_cli.py submit --card <id> --confirm [--dry-run]
```

> `submit` 强校验 `check` 凭证（Prompt 哈希 / 卡版本 / 工作流），改过源字段须重新 `check`（精选模式豁免）。

### 9. 数字指令（常规模式）

| 指令 | 操作 | 指令 | 操作 |
| :--- | :--- | :--- | :--- |
| `1` / `画` | 提交生成 | `6` | 合理性检查 |
| `0` / `换` | 重抽 | `9` | 纹身修改 |
| `2-5,7,8` | 动态方向（先 `options`） | — | — |

---

## 三、其他抽卡模式

### 10. 直投 `direct`

```bash
python3 card_cli.py direct --prompt "英文prompt" --person "OL" --scene "卧室" --theme "主题" --narrative "中文叙事" --lighting "光影" --style "风格" [--seed 123456] [--workflow moody_moss_dual] [--width 512 --height 768] [--dry-run]
```

> 仅 `--prompt` 技术必填，其余中文元数据用于展示与归档（可省）；直走 `cu-submit --raw`，不经场景库。传 `--seed` 可固定渲染种子。

### 11. 精选 `featured`

```bash
python3 card_cli.py featured [--workflow moody_zit] [--width 512 --height 768] [--dry-run]
```

> 从 Obsidian `vault/灵感库/` 随机抽取已归档词条旁路渲染。

### 11.5 重渲 `rerender`

```bash
python3 card_cli.py rerender --card "<card_id或标题关键词>" [--workflow moss] [--random-seed | --seed 123456] [--tag v2] [--dry-run]
```

> 基于历史卡片一键重渲：默认**锁定原提示词 + 原种子**，不改原卡、不覆盖原图；跨工作流自动按横竖方适配分辨率。
> 命名后缀规则：同流同种 `-R1 / -R2`、同词换种 `-V1 / -V2`、切换工作流 `-moss / -zi / -krea`（支持 `--tag` 自定义）。

### 11.6 清理孤儿卡 `prune`

```bash
python3 card_cli.py prune                                       # 预览可清理项（不删）
python3 card_cli.py prune --yes                                 # 清理失图孤儿卡 + 失败无图 + 过期废单
python3 card_cli.py prune --include-drafts --draft-days 7 --yes # 顺带清理超 7 天未渲染草稿
```

> 自动跳过当前队列中的活跃卡；归档外置盘未挂载时自动跳过「失图」判定，防止误删。

---

## 四、查询、队列与运维

### 12. 文档/搜索

```bash
python3 card_cli.py doc pitfalls|draw|避坑         # 查阅核心文档
python3 card_cli.py search --scene 走廊|校园|颜射视角
python3 card_cli.py search --person 护士
python3 card_cli.py search --trope 深喉|鱼眼
python3 card_cli.py resolve --scene-library general_scenes --include-tags office --exposure-focus auto
python3 card_cli.py resolve --scene-id some-scene-id --mood 暧昧
```

### 13. 队列管理

```bash
python3 card_cli.py queue status | health | clear [--force]
python3 card_cli.py queue remove --job-id JOB_ID | --position N
```

### 14. 记录与进度

```bash
python3 card_cli.py progress
python3 card_cli.py record --card <id>
python3 card_cli.py archive --card <id>            # 幂等归档至 Obsidian 灵感库（须能唯一匹配当前卡 PNG）
```

### 15. 快捷操作

```bash
cat ~/.amazingdraw/cards/<card_id>.json | python3 -m json.tool
tail -20 /tmp/cu-card/cu-submit-bg_*.log
rm -f /tmp/cu-card/cu-gpu.lock                     # 清理僵尸 GPU 锁
```

### 16. 禁止事项

- ❌ `--person` / prompt 中禁止出现「素人」
- ❌ 常规模式未先执行 `options --auto` 禁止使用动态数字位
- ❌ 连抽模式禁止使用数字指令或 `--phase`

### 17. 分镜模式（Storyboard Mode · 第五种模式）

```bash
# 全新起盘（3/6/9 格，默认 3；支持 --workflow / --scene / --person / --trope）
python3 scripts/card-engine/card_cli.py storyboard init --frames 3 --user-input "<故事要求>"

# 旧图扩展（支持 card_id 或展示标题；旧图仅作锚点参考，不占第 1 格）
python3 scripts/card-engine/card_cli.py storyboard init --from-card "人物 · 场景 · 主题" --frames 3 --user-input "<故事要求>"

# 规划 N 格大纲并输出确认表（本回合必须停步，等用户回复「1」或「画」）
python3 scripts/card-engine/card_cli.py storyboard plan --id <sb_id> --plan-file <plan.json>

# 微调单格或全局参数（修改后自动重置为 awaiting_confirm，须重新确认）
python3 scripts/card-engine/card_cli.py storyboard edit --id <sb_id> --frame 2 --patch-file <patch.json>

# 用户回复「1」或「画」后执行确认、导出模板与批量出图（支持 --dry-run）
python3 scripts/card-engine/card_cli.py storyboard confirm --id <sb_id>
python3 scripts/card-engine/card_cli.py storyboard prepare-fill --id <sb_id>
python3 scripts/card-engine/card_cli.py storyboard run --id <sb_id> --fill-file <fill.json> [--dry-run] [--keep-failed-cards]

# 单格返工 / 查进度 / 查确认表
python3 scripts/card-engine/card_cli.py storyboard retry --id <sb_id> --frame 2 --fill-file <f.json> [--jitter-seed] [--dry-run]
python3 scripts/card-engine/card_cli.py storyboard status --id <sb_id>
python3 scripts/card-engine/card_cli.py storyboard show --id <sb_id> [--json]
```

**分镜约束**：
- **禁止套用连抽的「中途不停问」**：`plan` 输出 `NEXT=WAIT_USER_CONFIRM` 后必须停步展示确认表。
- **景别硬校验**：禁止连续三镜 `shot_scale` 相同（允许相邻两镜相同），整组至少覆盖两类景别（远全 / 中 / 近特）。
- **Plan ↔ Fill 对齐**：`run` 强校验每格 `exposure_mode` 与确认表一致；预检失败自动清理半成品卡并零提交。

### 18. ComfyUI 维护

```bash
curl -s http://127.0.0.1:8188/api/settings/Comfy.Queue.ShowRunProgressBar
curl -s -X POST http://127.0.0.1:8188/api/settings/Comfy.Queue.ShowRunProgressBar -H "Content-Type: application/json" -d 'true'
```
