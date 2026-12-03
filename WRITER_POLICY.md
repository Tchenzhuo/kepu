# 文案子代理规则：agy（Gemini 4 Carbon High）专责文案

> 生效：2026-12-02 起，对本管线所有剧集强制执行。实现：`tools/agy_scriptwriter.py`（规则写死在代码常量里）。

## 1. 职责边界

| 谁 | 负责 |
|---|---|
| **agy 子代理**（本机 `agy` CLI，`gemini-4-carbon-high`，`--effort high`） | 联网权威资料检索与事实表 `01_facts.yaml`；导演阐述 `01.5_treatment.md`（3 套候选结构 + 6 步强勾留开场 + 数字生活化类比 + 因果桥）；中文口播稿 `02_script.yaml`（`text` 字幕 + `say` 读法）；屏显文字 `02b_onscreen.yaml`（读数注释、要点卡、标签、印章、片尾卡等，V2 起从分镜中拆出，分镜只用 `copy:` 引用）；所有基于用户反馈的文案润色 |
| **Claude 主控** | 组装写作任务单、调用 agy、Schema/Lint 校验、分镜代码（时间、构图、镜头）、3D/Web 渲染、音频编曲与母带、自动化 QA |

**Claude 不直接代写、不私自润色中文口播正文。** 用户提出文案修改意见时，Claude 把意见原文写进任务单（`--feedback`），再委派 agy 修改。

## 2. 模型与权限铁律（写死在代码里）
- 固定使用 `--model gemini-4-carbon-high --effort high`，不提供改模型的参数；`claude-*` 模型一律拒绝（`PolicyError`）。
- agy 调用失败（找不到程序、非零退出、超时）时，脚本恢复调用前的文件并以退出码 3 中止，**不会退回由 Claude 代写**。
- 只有用户显式传 `--writer claude`，才允许由 Claude 主控撰写：此时脚本只准备任务单、记录日志，不调用 agy。

## 3. 流程与人工门禁
1. Claude 运行脚本：生成 UTF-8 任务单 `<ep>/.cache/agy_script_task.md`（全部上下文 + 红线规则 + 用户意见 + 目标文件），命令行只传一句短提示，避免 Windows 乱码和长度截断。
2. agy 联网核查并直接写入目标文件。
3. 脚本自动跑文案 Lint：YAML 语法、结构、`fact_refs` 外键、违禁标点 `，。；：！`、单行 ≤ 22 字、含数字的行必须有出处、改动的事实不得自标 approved、预估字幕覆盖率 ≥ 85%、treatment 必备章节。
4. 有错误时，把带行号的报错追加为「待修复清单」，再呼叫同一模型**只修复报错处**，最多 2 轮；仍不通过则以退出码 2 中止（agy 的产出保留以便查看，原文件在备份目录）。
5. 通过后：写变更摘要 `qa/writer_changes.md`，按改动把 **G1（事实）/ G2（口播）重置为 pending**，记录出处哈希 `.cache/writer_provenance.json`。
6. **Claude 必须把文案和变更摘要展示给用户，并暂停等待审核**；批准前不得进入正式渲染。
7. 文案改动导致分镜词锚或镜头覆盖失效时，由 Claude 修分镜代码（不改文案），并在报告中说明。

## 4. 调用
V2 起主 CLI 直接封装本脚本（默认带 `--sandbox`，显式 `--no-sandbox` 才关闭）：
```powershell
python -m kepu draft  episodes/<slug>                                   # 初稿：facts,treatment,script
python -m kepu polish episodes/<slug> --feedback "用户意见原文"          # 改稿：默认 script,onscreen
```
底层脚本：
```powershell
python tools/agy_scriptwriter.py episodes/<slug> --targets facts,treatment,script
python tools/agy_scriptwriter.py episodes/<slug> --targets script --feedback "用户意见原文"
python tools/agy_scriptwriter.py episodes/<slug> --targets script --dry-run      # 只生成任务单、打印命令
python tools/agy_scriptwriter.py episodes/<slug> --targets facts,script --lint-only
python tools/agy_scriptwriter.py episodes/<slug> --targets onscreen --feedback "..."   # 屏显文字，附阅读预算
```
屏显文字任务会附上每条文字的**阅读预算**（来自上次构建的 `qa/readcheck.json`：可见秒数 → 每块最多字数）。agy 读不完时先精简，放不下就把该条设为 `{}`（对应叠层随之删除）；Lint 检查 key 不增不减、预算、高亮词在正文里、估算标记不丢。
实际执行的 agy 命令（固定）：
`agy -p "<一句话：以 UTF-8 读取并执行任务单>" --model gemini-4-carbon-high --effort high --mode accept-edits --add-dir <工作区> --dangerously-skip-permissions --print-timeout 15m`，环境变量 `PYTHONUTF8=1`。

退出码：0 成功 · 2 Lint 回炉 2 轮仍失败 · 3 agy 调用失败 · 4 违反写作规则 · 5 agy 未改动任何目标文件。

## 5. 安全说明
- `--dangerously-skip-permissions` 会让 agy 自动批准所有工具调用，而它同时在联网检索。网页里的恶意指令有可能借此在本机执行命令。
- 为缩小影响范围，脚本默认只把**当前剧集目录**交给 agy（`--add-dir` 与工作目录都是剧集目录），可用 `--workspace` 放宽。
- V2 起**默认加 `--sandbox`**（agy 自带的终端限制），只有显式 `--no-sandbox` 才关闭。文案任务只需要读任务单、写文案文件和联网，不需要终端。

## 6. 出处签名（V2）
每次 agy 成功写入后，脚本在 `.cache/writer_provenance.json` 记录各文案文件的**文案指纹**（只算文字字段：口播 `text/say/asr/fact_refs`、事实 `claim/source/url/basis/kind/note`、屏显文字全部、treatment 全文；不含 `pause_after`、`rate`、`hush_before`、`status` 等时间/表演/审核字段，也不受字段迁移影响）。
`python -m kepu build` 开始时逐个比对：`signed`（就是 agy 写的）/ `drift`（agy 写过，之后被别人改了字）/ `unsigned`（没有 agy 记录，例如本规则生效前的文件）。后两者打印告警并写入 `qa/provenance.json` 与 QA 报告；`--allow-manual-copy` 表示知情确认。

## 7. 现状备注
- `episodes/ice-slippery` 现有的 `01_facts.yaml` 和 `02_script.yaml` 是本规则生效前由 Claude 撰写的（MVP 阶段）。2026-12-02 只做了事实表的字段迁移（basis/kind），没有改动措辞。
- 按新的文案 Lint，现有口播稿预估字幕覆盖率 72%，低于 85%。下一次改稿交给 agy 处理。
