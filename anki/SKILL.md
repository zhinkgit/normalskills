---
name: anki
description: >-
  Obsidian 笔记制卡与 Anki 复习闭环工具：按制卡规则把学习笔记起草成卡片草稿，
  审核后通过 AnkiConnect 推送到 Anki 并同步 AnkiWeb，再反向读取 Anki 答错和顽固卡片做弱项分析。
  当用户明确涉及 Anki 或闪卡制卡/复习（如提到 Anki、制卡、做卡片、闪卡、记忆卡、间隔复习、推送卡片、
  "这篇笔记做成卡"、"看看我最近 Anki 哪里老忘"、"分析一下 Anki 错题/弱项"）时自动触发，也兼容 /anki 显式调用。
  推送与取数依赖当前主机可访问的 AnkiConnect。
argument-hint: "[draft|push|weak|sync] ..."
---

# Anki — 笔记制卡与弱项分析

三个流程组成一个闭环：

```mermaid
flowchart LR
    N[Obsidian 笔记] --> D[draft 起草卡片]
    D --> R{用户审核}
    R --> P[push 推送并同步]
    P --> A[(Anki / 手机复习)]
    A --> W[weak 弱项分析]
    W --> N
```

| 流程 | 谁来做 | 是否写 Anki |
|---|---|---|
| draft | 当前 Agent 按 `references/card-rules.md` 起草 | 否 |
| push | `anki.py push` | 只新增 |
| weak | `anki.py weak` 取数据，当前 Agent 分析并写报告 | 否（只读） |

**安全边界**：本 skill 只新增卡片，从不修改或删除 Anki 中已有的卡片和卡组。用户要求修改或删除时，请他在 Anki 里手动操作。

## 配置

用户主目录 `~/.normalskills/config.json` 中的 `"anki"` 配置段（个人配置，**不要复制到 Skill 安装目录**；参考 `<SKILL_DIR>/config.example.json` 合并填写；支持 `NORMALSKILLS_CONFIG` 环境变量或 `--config <路径>` 覆写）：

| 字段 | 说明 |
|---|---|
| `anki_url` | AnkiConnect 地址，默认 `http://127.0.0.1:8765` |
| `root_deck` | 父卡组 |
| `sub_decks` | 可选的子卡组列表，draft 时从中选择 |
| `basic_model` / `cloze_model` | 本 skill 专用的问答、填空笔记类型名（默认 `笔记问答` / `笔记填空`），由 `setup` 按 `templates/` 创建 |
| `draft_dir` | 卡片草稿目录 |
| `weak_dir` | 弱项分析报告目录 |
| `auto_sync` | push 后是否自动同步 AnkiWeb |

取值优先级：**用户本次明确指定 > 草稿 frontmatter > `~/.normalskills/config.json`（`--config` / `NORMALSKILLS_CONFIG` 可覆写）**。

## 命令

```bash
python "<SKILL_DIR>/scripts/anki.py" check                      # 连接、卡组、笔记类型字段
python "<SKILL_DIR>/scripts/anki.py" config                     # 生效配置 + deck_choices
python "<SKILL_DIR>/scripts/anki.py" setup [--update]           # 创建缺失笔记类型；加 --update 才更新已有模板与样式
python "<SKILL_DIR>/scripts/anki.py" list [--deck D]            # 卡组内已有卡片正面
python "<SKILL_DIR>/scripts/anki.py" push FILE [--deck D] [--dry-run] [--no-sync]
python "<SKILL_DIR>/scripts/anki.py" weak [--days 7] [--lapses 3] [--deck D]
python "<SKILL_DIR>/scripts/anki.py" sync
```

- `<SKILL_DIR>` 是本 SKILL.md 所在目录的绝对路径。
- 数据类输出为 JSON；`[INFO]` / `[WARN]` / `[ERROR]` 为状态提示。
- 报“无法连接 AnkiConnect”时，请用户先打开 Anki 电脑端，不要重试循环。
- push 报“笔记类型不存在”时，先运行 `setup` 创建缺失类型（默认不覆盖已有同名类型）。
- 支持通过 `--config <路径>` 或环境变量 `NORMALSKILLS_CONFIG` 显式指定配置文件（`--config` 兼容分段格式与旧平面格式）。

## 卡片模板

`templates/` 下是两个笔记类型的模板，`setup` 会把它们写进 Anki：

| 文件 | 作用 |
|---|---|
| `card.css` | 共用样式：卡片容器、子卡组和标签胶囊、答案强调条、代码块、填空高亮；`.nightMode` 下切换深色配色 |
| `meta.html` | 顶部信息栏：显示子卡组，并用一小段 JS 把标签渲染成胶囊（隐藏 `obsidian` 和与子卡组同名的标签） |
| `basic-front.html` / `basic-back.html` | 问答卡正面 / 背面 |
| `cloze-front.html` / `cloze-back.html` | 填空卡正面 / 背面 |

模板中的 `{{META}}` 会替换为 `meta.html`，`{{FIELD0}}` / `{{FIELD1}}` 会替换为笔记类型的第 1、2 个字段名。用户要求调整卡片外观时，修改这些文件后运行 `setup --update`（先校验字段与 Basic/Cloze 类型匹配，再更新模板和整套样式），已有卡片会套用新样式。`meta.html` 中的标签胶囊脚本属渐进增强，各端渲染差异以 Anki 客户端实际显示为准。

---

## 流程一：draft 起草卡片

### 第一步：准备

1. 确认源笔记路径（用户未给出时询问）。读取源笔记全文。
2. 读取 `<SKILL_DIR>/references/card-rules.md`。
3. 运行 `config`，从 `deck_choices` 中选出与笔记领域匹配的卡组。都不匹配时询问用户，**不要自造卡组**。
4. 运行 `list --deck <卡组>`，拿到已有卡片正面，起草时避开语义重复的卡。

### 第二步：起草

按 card-rules 分流和写卡，生成草稿文件 `<draft_dir>/<源笔记名>-卡片.md`。目标文件已存在时不要覆盖，改用 `<源笔记名>-卡片-YYYYMMDD.md`。

草稿格式（脚本按此解析，必须严格遵守）：

```markdown
---
deck: 嵌入式面试::RTOS
tags: [RTOS, 互斥量]
source: "[[FreeRTOS 互斥量]]"
status: 待审核
---

## FreeRTOS 互斥量相比二值信号量多了什么机制？为什么需要它？
- 优先级继承
- 防止优先级翻转

## FreeRTOS 的任务切换在 {{c1::PendSV}} 异常中完成
```

- 每个 `## ` 标题是一张卡：标题是正面，下面的正文是背面。
- 正面含 `{{c1::...}}` 时为填空卡，正文作为“背面额外”，可以为空。
- `tags` 写主题关键词，不含空格；脚本会自动追加 `obsidian` 标签。
- `source` 用源笔记的双链；推送时背面会自动附上“来源：笔记名”。
- 正文里不要出现 `## ` 标题。

### 第三步：交给用户审核

回复中给出：
1. 草稿文件路径（可点击的链接）和卡片数量。
2. 分流结果：哪些内容建议画进链路图、补进对比表或放进模拟面试题。
3. “建议补充”：笔记里缺失或模糊、因此没有出卡的点。

然后**停下**，等用户审核和修改草稿。不要在同一轮里直接推送。

---

## 流程二：push 推送

用户确认审核完成后执行：

1. `push <草稿> --dry-run`：展示将新增、将跳过（重复）或新卡组下待验证的卡片。
2. 用户无异议后执行 `push <草稿>`。脚本会：
   - 卡组不存在时新建；
   - 用 AnkiConnect 查重，重复的卡跳过（因此同一草稿重复推送是安全的）；
   - 按 `addNotes` 逐条返回的笔记 ID 汇报真实新增与失败数，仅全部实际写入成功时将草稿 frontmatter 的 `status` 改为 `已推送 YYYY-MM-DD`，部分失败或新增 0 张时保留原状态；
   - `auto_sync` 为 true 且有实际新增时触发 AnkiWeb 同步请求，失败只给 `[WARN]`，不影响已推送的卡。
3. 汇报真实新增数、跳过数、失败数及原因、同步请求结果。

---

## 流程三：weak 弱项分析

### 第一步：取数据

```bash
python "<SKILL_DIR>/scripts/anki.py" weak --days 7 --lapses 3 [--deck D]
```

- `again_recently`：最近 N 天内按过“重来”。
- `leech`：累计遗忘次数达到阈值。
- 返回 0 张卡时，告诉用户目前没有明显弱项，可以放宽参数（如 `--days 14 --lapses 2`），不要生成空报告。

### 第二步：分析

不要逐卡复述，要找规律：
- **按主题聚类**：结合 deck、tags 和卡片内容，把错卡归成几个知识簇。
- **诊断根因**：每个簇判断是哪一种问题——前置概念缺失（例如不懂异常优先级，导致 PendSV 相关的卡全错）、两个概念混淆、链路中间断了一环，还是卡片本身写得不好（问法含糊、答案过长）。
- 卡片本身写得不好时，建议用户在 Anki 里改写，并说明怎么改。

### 第三步：写报告

写入 `<weak_dir>/弱项-YYYY-MM-DD.md`（同名文件已存在时追加 `-2` 等后缀）。使用 Obsidian 语法，结构如下：

```markdown
---
date: YYYY-MM-DD
tags: [弱项分析]
range: 最近 7 天重来 + 遗忘 ≥3 次
---
# 弱项分析 YYYY-MM-DD

## 概览
（错卡总数、各卡组分布，一张表）

## 知识簇与根因
### 簇 1：<名称>
- 涉及卡片：…
- 根因：…
- 回看：[[源笔记]]

## 补强行动
- [ ] 需要重读或补写的笔记
- [ ] 需要画或补的链路图
- [ ] 需要改写的卡片

## 追问练习
（5 道面试式追问题，针对上面的根因，按“是什么 → 为什么 → 换做法会怎样”递进）
```

回复中给出报告链接和最重要的 1～2 个结论。
