# 更新日志

发行包版本是 GitHub Releases 的 tag（`v主.次.补`）。四个 zip 文件名仍是平台 × Python（`AmazingDraw-darwin-cp39.zip` 这类），不把版本写进文件名。zip 根有 `VERSION` 和本文件。

## 0.1.24 — 2026-11-29

- 工作流：`moody_moss_dual` 升级至 30 有效步（像素空间 lanczos 放大 + 二段 er_sde/beta 精修），人像脸部边缘更自然、发丝与细节更锐利
- 新增 `rerender` 一键重渲命令（默认锁原词与原种子，支持换流自动适配尺寸及 `-R1/-V1` 命名）；`direct` 直投新增 `--seed`
- 填槽与引导精简：导演构思转为中文简报，合并冗余模板与过时校验提示，短标题上限放宽至 4～8 字
- 场景与词库治理：优化 30+ 处场景前景与空间关系，精简异常场景并收紧词库校验规则
- 内核修复：修复多人模式中文占位词泄漏、修正部分模式下的服饰过滤误判与细节渲染问题

## 0.1.23 — 2026-11-21

- 安装加「灵魂三问」门槛，非 AI Agent 用户劝退；推荐 Antigravity / Devin
- Windows 自动探测 C–H 盘 ComfyUI，支持便携包/整合包/偏僻目录
- 工作流：MOSS 统一 MoodyMossMix-fp8（25 步）；Krea 2 Turbo 改名「Moody Krea 2 Mix 典藏版」
- WebUI 相册与交互细节修复
- 引擎：场景字段接入提示词、桥段前景锚定、镜面/去重门禁

## 0.1.22 — 2026-11-18

- 场景库治理：新增写作规范与全库门禁，场景命名与内容更统一
- 词库扩面：服装细节化浅色系，饰品/纹身章节扩充并接入自动路由
- 内核：暴露指派更随机，擦边锚点与透视衣物拦截修正
- 桥段与视角：新增桥段类型，视线随机化，特殊视角场景扩充
- 校验强化与文档重构

## 0.1.21 — 2026-11-14

- 词库扩充与治理：饰品/纹身词库章节扩面，自动路由接入更多饰品类别
- README 重构：特性清单、三步上手、徽章引导、推荐模型更新

## 0.1.20 — 2026-11-12

- 默认工作流改为 Moody Moss Mix，画幅 768×1152
- 运行期配置改为用户目录；安装说明去掉已退役组件
- 中文叙事不再被截断；提示词校验减少误报
- 场景、纹身与道具匹配更准；服装、纹身、道具槽均支持中文标牌
- 抽卡记录按月归档

## 0.1.19 — 2026-11-07

- WebUI 移出后端 agent 和对话，专注看图。
- 加入体型四维盲盒，抽卡更流畅。
- 优化 json 词库的匹配度。

## 0.1.18 — 2026-10-23

- CLI 帮助与速查对齐实际流程，建卡到出图更不易跟错
- 文档按 CLI / WebUI 分区，入口更清晰
- 抽卡约束与连抽随机小幅优化；内核整理；Telegram 投递更稳

## 0.1.17 — 2026-10-02

- 安装与配置更稳妥（包内 scripts/config.json 为权威）；Windows 安装与控制台兼容修复；发行包精简多余 Comfy 节点；可选云端出图（默认关闭）及文档入口；场景表现与暴露约束收口；拉丁文身份标签显示修复

## 0.1.16 — 2026-09-20

- 优化多人场景解剖门禁与防穿模机制；重构部分场景表现力与物理支撑；优化通知卡片交互链接

## 0.1.15 — 2026-09-17

- 扩充角色写真 LoRA 资源并优化场景库；支持配置自定义明星禁用名单；优化启动环境探测与文档排版

## 0.1.14 — 2026-09-14

- 安装引导与交互体验优化（支持 --help、常见 Python 路径嗅探与拖拽文件夹引号处理，进阶设置回车跳过）；更新推荐模型与 Agent 支持；同步最新场景库与互斥门禁规则。

## 0.1.13 — 2026-09-09

- 强化场景视角门控与校验对齐，补充运行指标；普通场景行为保持不变。

## 0.1.12 — 2026-09-08

- 安装脚本跨平台加固（CRLF/.gitattributes、zsh PATH、插件自删防护、Linux 明示不支持、全角标点 unbound 补强）
- 施工仓去掉多余 install_dist 包装，发行包仍只用根 install.sh

## 0.1.11 — 2026-09-08

- 修复 macOS/UTF-8 环境下安装脚本因全角括号导致的变量解析失败（安装会直接退出）

## 0.1.10 — 2026-09-08

- 建卡：无人物/仅体型预设时身份与体型正确关联；孕妇类人物不再被清成随机身份
- 角色库：「甜辣微胖」「图书馆女神」独立身份，不再误挂女大学生；大学组仍为 6 个 college-*
- 安装：报告/就绪端口跟随 comfyui_host；探活在填写 host 之后；install 脚本去重；有 .venv 时轻查 comfy-aimdo（仅警告）
- 工作流：UI→API 转换加固（4-tuple 连线、Power Lora）；安装向导支持 Desktop basePath 探测

## 0.1.9 — 2026-09-07

- 新增交互安装向导与就绪矩阵（ComfyUI / OpenClaw / 工作流 / Telegram 引导）
- 中文升华字数范围调整为 60–240
- Telegram 发版改为纯文本：表格短名嵌 zip 直链（不挂包、不附 Release 页链接）
- 多人卡编号分人格式强制

## 0.1.8 — 2026-09-04

- WebUI / gpu-pipeline 子进程改用 sys.executable（Windows 无 python3 时更稳）
- OpenClaw 提示去掉 custom / 登录；安装与 WebUI 加载时自动将旧 custom / claudecode / hermes 迁为 openclaw
- 安装脚本：写入安装报告（含 install-report.txt）、安装期迁配置、card_cli 冒烟加强
- README 开头居中与徽章排版

## 0.1.7 — 2026-09-04

- WebUI：可操作错误提示、新手引导、外接状态；OpenClaw/ComfyUI 路径探测；卡片/抽卡 URL 为 #cards / #draw
- 去掉 custom 对话后端；开源默认 restrict_roles 开、enable_ai_check 关、agent_backend=openclaw
- 安装脚本自动探测本机 ComfyUI / OpenClaw（已有有效配置不覆盖）
- 用户 README：徽章横排、推荐模型（DeepSeek V4 Flash / Grok 4.x）、GitHub Releases 链接整理

## 0.1.6 — 2026-09-04

- Windows: 场景库抽样改进程内读取；子进程强制 UTF-8 输出并多编码解码（禁止裸 encoding=utf-8）
- install: 更智能的 Python 匹配/别名/硬依赖检查，并增加 workplace 进程内抽样自检

## 0.1.5 — 2026-09-03

- README 加上提示词反推 bot 入口；Windows 改为尚未真机测试
- autofix 收紧误杀（警服 KEEP、保安服浅蓝）；保留 balanced 掀裙位移
- 删除确认无调用的死函数；FALLBACK 与渲染兜底对齐

## 0.1.4 — 2026-09-01

- 无 OpenClaw 时设置页提示安装网关，推荐 DeepSeek V4 Flash；下拉不再写死模型 id
- WebUI 增加 AI check 开关（默认关）；物理互斥正则收紧
- 聊天 Markdown 兼容中文加粗侧翼与内侧空格
- 依赖文档去掉 Gateway protocol / LoRA HF 括注

## 0.1.3 — 2026-08-31

- 路径：CLI 入口 as_posix 正斜杠；文档改回 skill 根相对命令
- OpenClaw 8.1：握手、deltaText 流式；删除会话不再误标 tombstone
- WebUI 流式按帧匀开
- 保健室病床场景库调整

## 0.1.2 — 2026-08-30

- CARD_ENGINE_COMMANDS 精简工作目录说明，并只保留 doc/ 一份
- 同步精简后的 DRAW_GUIDE、PROMPT_TEMPLATE
- WebUI 文档接口改为读 doc/CARD_ENGINE_COMMANDS.md

## 0.1.1 — 2026-08-26

- 多人场景改为广义编号：合影、闺蜜等也编号，日常合影不强迫接吻
- 有站位词不再误报；多人模式保护角色代词
- 写作引导 / autofix 与姿势模板插入章节补强

## 0.1.0 — 2026-08-19

- 首个公开发行：macOS / Windows × Python 3.9 / 3.12
- 之后几次曾在同一 tag 上覆盖上传（README、WebUI 等），未升版本
