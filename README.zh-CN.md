# prompt-smith

[English](README.md) · [简体中文](README.zh-CN.md)

[![CI](https://github.com/Banner-Wang/prompt-smith/actions/workflows/ci.yml/badge.svg)](https://github.com/Banner-Wang/prompt-smith/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

一个用于**编写、优化、测试 prompt** 的 **Agent Skill**，核心是自动、可度量的迭代。兼容 [Claude Code](https://claude.com/claude-code)、[Codex](https://openai.com/codex/) 和 [Cursor](https://cursor.com)——三者共用同一份 `SKILL.md` 格式。

凭感觉看一条输出不顺眼就重写 prompt，是 prompt 质量悄悄退化的根源。prompt-smith 用一个**可度量的迭代闭环**取而代之：每一次改动都是一个假设，拿固定的评测集来检验，只有分数上升才保留。它与模型无关——*运行* prompt 的模型和*评判*输出的模型都是可插拔的外部命令。

```
              ┌─ 起草 v0（从零）──┐
FRAME ────────┤                  ├─ BASELINE ─ [ 诊断 → 假设 → 改一处 → 测量 → 保留/回退 ]* ─ CONVERGE
              └─ 采用 v0（已有）──┘                 └──────────────────── 循环 ────────────────────┘
```

## 为什么

三种失败模式毁掉 prompt 质量，根源都一样——没有度量：

1. **没有基准。** 你判断不出一次改动是变好还是变坏，只知道某一条输出“看着顺眼一点”。
2. **一次改一堆。** 一轮塞五处改动——分数掉了，你说不清是哪一处造成的。
3. **拿个例当全局。** 你修好了眼前这一条，却悄悄弄坏了另外十条（回归）。

prompt-smith 让评测集成为权威。你**每轮只改一处**，重跑**同一套**评测集，只有当聚合分上升且无回归时才保留这次改动。prompt 工程从此是实验，而不是靠眼力的手艺。

## 它覆盖什么

一条流水线，两个入口：

- **编写（Authoring）**——从零写一个 prompt。对齐需求 → 对齐规则 → 把两者落成评测集（即*计划*）→ 起草能通过它的最短 `v0` → 在闭环里打磨它。
- **优化（Iteration）**——改进一个已有的 prompt。把现有版本当作 `v0`，直接进入闭环。

唯一的区别是 `v0` 从哪来。从基线开始，两者完全一致——这就是为什么它是一个 skill，而不是两个。

## 安装

一个 skill 就是一个带 `SKILL.md` 的目录。三个工具的区别只在于**去哪里找它**——所以安装就是把仓库 `git clone` 到正确的路径。在全局（处处可用）和按项目（随某个仓库提交）之间二选一：

| 工具 | 全局 | 按项目 |
|------|------|--------|
| **Claude Code** | `~/.claude/skills/prompt-smith` | `.claude/skills/prompt-smith` |
| **Codex** | `~/.agents/skills/prompt-smith` | `.agents/skills/prompt-smith` |
| **Cursor** | `~/.cursor/skills/prompt-smith` | `.cursor/skills/prompt-smith` |

```bash
# 示例：为 Claude Code 做全局安装
git clone https://github.com/Banner-Wang/prompt-smith.git ~/.claude/skills/prompt-smith
```

同一份 checkout 对三者都适用——skill 里没有任何与特定工具绑定的东西。要同时支持多个工具，克隆到各自路径（或把一个软链到其余）：

```bash
git clone https://github.com/Banner-Wang/prompt-smith.git ~/.claude/skills/prompt-smith
ln -s ~/.claude/skills/prompt-smith ~/.agents/skills/prompt-smith
ln -s ~/.claude/skills/prompt-smith ~/.cursor/skills/prompt-smith
```

每个工具都会自动从 `SKILL.md` 发现这个 skill。用自然语言调用即可——“帮我写一个 prompt……”“优化这个 prompt”“减少这个 prompt 的重复”——如果你的客户端把 skill 暴露成斜杠命令，也可以直接用 `/prompt-smith`。

### 依赖

- **Python 3.10+**——运行评测引擎（`scripts/`）。CI 覆盖 3.10–3.12。
- **[PyYAML](https://pypi.org/project/PyYAML/)** *（可选）*——仅当你用 `.yaml` 写评测集时需要。用 JSON 写评测集则零依赖。`pip install pyyaml`
- **一种调用模型的方式。** 内置的 runner/judge 支持任意 **OpenAI 兼容**的 HTTP 端点（OpenAI、xAI、llama.cpp server、Azure 风格……）以及 **Claude CLI**。新增一个 provider 只需几行 shell——见 [`references/runners.md`](references/runners.md)。

skill 本身除了 clone 之外没有任何安装步骤——脚本是纯 Python，不引入任何第三方库（除可选的 PyYAML 外）。

## 工作原理

每一次优化运行都活在一个自包含、可检视的目录里：

```
<workdir>/
  config.env       # 一处声明两个模型（runner + judge）；密钥只存环境变量的“名字”，绝不存值
  suite.yaml       # 评测集（cases + 断言 + judge rubric）——一旦建立基线就冻结
  runner.sh        # 可插拔：把 prompt 变成模型输出（读 config.env）
  judge.sh         # 可插拔：按 rubric 给输出打分（读 config.env；可选）
  prompts/
    v0.md, v1.md…  # 每个版本一个不可变文件——绝不原地修改
  runs/
    v0.json…       # 每个版本的完整评测结果，各自盖了一个 suite_hash
  registry.jsonl   # 机器可读账本：一行一个版本（分数、假设、决策、suite_hash）
  LOG.md           # 人读的叙事账本（“为什么”）
```

### 评分：确定性 + 主观性，分开度量

prompt 的质量有两类性质，用两把尺子量、再按权重合并：

- **硬约束 → 确定性断言。** 词数/行数上限、必含/禁含字符串、JSON 合法性、正则。客观可判——不需要模型。
- **软质量 → LLM-as-judge rubric。** 语气、连贯性、人设一致性、是否帮上忙。规则捕捉不到的东西，由一个（通常更强的）judge 模型打 0–1 分。

任何确定性检查*能*判定的，都不交给 judge——judge 只负责断言量不了的部分。

### 指纹守卫

最微妙的一条正确性规则：拿两个对着**不同评测集**算出来的分数比较，是没有意义的。每次运行都会盖一个 `suite_hash`（对 cases、runner、judge、权重、阈值取哈希）。如果你中途改了评测集，`diff_runs.py` 会**拒绝比较**改动前后的两次运行——逼你重新建立基线，而不是得出一个错误结论。

## 快速上手

```bash
# 1. 用内置模板搭一个 workdir
mkdir -p myprompt/prompts
cp ~/.claude/skills/prompt-smith/assets/suite.template.yaml   myprompt/suite.yaml
cp ~/.claude/skills/prompt-smith/assets/config.template.env   myprompt/config.env
cp ~/.claude/skills/prompt-smith/assets/runner.sh             myprompt/
cp ~/.claude/skills/prompt-smith/assets/judge.sh              myprompt/

# 2. 编辑 config.env——选 provider 和模型；密钥按环境变量“名字”引用
#    （在你的 shell 里 export 真实的 key，例如  export XAI_API_KEY="sk-..."）
$EDITOR myprompt/config.env

# 3. 写你的起始 prompt 和评测用例
$EDITOR myprompt/prompts/v0.md
$EDITOR myprompt/suite.yaml

# 4. 信任任何分数之前，先冒烟测试 runner
echo '{"prompt":"Say exactly: hello world","case":"smoke","vars":{}}' | bash myprompt/runner.sh

# 5. 建立基线
python3 ~/.claude/skills/prompt-smith/scripts/run_eval.py \
    myprompt/suite.yaml --prompt myprompt/prompts/v0.md --out myprompt/runs/v0.json

# 6. 迭代：复制一份去改 → 测量 → diff → 保留或回退
python3 ~/.claude/skills/prompt-smith/scripts/run_eval.py \
    myprompt/suite.yaml --prompt myprompt/prompts/v1.md --out myprompt/runs/v1.json
python3 ~/.claude/skills/prompt-smith/scripts/diff_runs.py \
    myprompt/runs/v0.json myprompt/runs/v1.json
```

实际使用中你不必手敲这些命令——你让 Claude Code（或 Codex / Cursor）运行这个 skill，它会自动执行闭环，并随手更新 `registry.jsonl` 和 `LOG.md`。上面这些命令是它在底层运行的东西，也是你想自己检视或重跑任何一步时可以直接用的。

## 仓库结构

```
SKILL.md                          # skill 本体——Claude 遵循的闭环
scripts/
  run_eval.py                     # 评测引擎：渲染 → 运行 → 断言 + judge → 打分 → 报告（退出码 = 通过/失败）
  diff_runs.py                    # 两次运行的逐 case diff，带 suite_hash 守卫
  registry.py                     # 结构化账本：record / log / best / show
references/
  authoring.md                    # 从零写 v0（从最短写起、指向而非复述、内建反馈回路）
  optimization-techniques.md      # 招式库：哪种失败试哪种改法，以及它的副作用
  iteration-loop.md               # 闭环细节：噪声、保留/回退的边界情形、break-the-loop 协议
  test-cases.md                   # 评测集 schema、每种断言类型、把模糊质量变成可测用例
  runners.md                      # runner/judge 契约 + 可直接复制的 provider 实现
assets/
  suite.template.yaml             # 可复制的起始评测集
  config.template.env             # 可复制的起始模型配置
  runner.sh, judge.sh             # 可插拔的 runner/judge，由 config.env 驱动
tests/                            # 覆盖打分、指纹守卫、账本的 pytest 套件
```

## 开发

```bash
pip install pytest pyyaml
python3 -m pytest -v        # 11 个测试，无网络——使用一个假的 echo-runner
```

CI（GitHub Actions）在每次 push 时运行测试套件，外加 `compileall` 和 `bash -n` 语法检查。

## 许可证

[MIT](LICENSE)
