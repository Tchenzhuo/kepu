# V2 升级实施状态

方案原文：[UPGRADE_V2_SPEC.md](UPGRADE_V2_SPEC.md)。按 Phase A → E 顺序推进；每个阶段补齐单测，并在 `episodes/ice-slippery` 上不加 `--soft-gates` 跑通 `python -m kepu build episodes/ice-slippery --quality final --allow-draft` 后才进入下一阶段。

| 阶段 | 状态 |
|---|---|
| A 紧急止血（模块一） | ✅ 2026-12-03 完成 |
| B 防穿模与接触、宏观大景（模块二、三） | 进行中 |
| C 建模风格模块（模块四） | 未开始 |
| D 双引擎渲染、画质/音频门禁（模块五、六.1–6.2） | 未开始 |
| E 多后端 TTS、ASR 增强、导演前置与分镜草拟（模块六.3、七） | 未开始 |

## Phase A（模块一）

### 1.1 `Line.say` 丢失 + agy 并入主 CLI
- `Line` 新增 `say`、`rate`、`pitch`、`hush_before`，并设 `extra="forbid"`：未声明的字段直接报错，不再被 Pydantic 静默丢弃（`say` 就是这样丢的）。`Line.spoken()` 统一给 TTS、ASR、词锚使用。
- `tts.synth_lines` 先应用单句 `rate`/`pitch`，ASR 重配的覆盖值优先。`hush_before` 的混音行为（BGM 降到 −36 dB）按方案在 Phase D（6.2）实现，字段已就位。
- `python -m kepu draft|polish` 封装 `tools/agy_scriptwriter.py`，**默认 `--sandbox`**，只有 `--no-sandbox` 才关闭；`polish` 必须带用户意见。
- 出处签名 `kepu/provenance.py`：agy 写完记录**文案指纹**（只算文字字段，不含停顿/表演/审核字段，也不受字段迁移影响）。`kepu build` 开始时报告 `signed / drift / unsigned`，告警写入 `qa/provenance.json` 与 QA 报告；`--allow-manual-copy` 为知情确认。
- **屏显文字拆分（新增）**：WRITER_POLICY 规定屏显文字也是文案，但它原本写在分镜代码里，agy 改不了、签名也覆盖不到。现拆到 `02b_onscreen.yaml`（agy 专属，按 `<镜头>.<模板>` 编 key），分镜里只留版式坐标和 `copy:` 引用；`tools/migrate_onscreen_copy.py` 原样搬移（迁移前后合并数据逐字一致，有断言）。agy 的屏显文字任务附**阅读预算**（每条可见秒数 → 每块最多字数）；某条设为 `{}` 即删除该叠层。

### 1.2 readcheck 节奏塌方
- `credit`、`logo` 只查不出界；片尾卡只要求 `brand`/`title` 读完，`refs`/`credits` 细字豁免；标题卡系列名（kicker）按品牌元素对待；与正在念的台词同句的文字视同字幕。
- QA：`subtitle_coverage_ge_85pct` 成为强门禁（首句口播 → 片尾卡，扣除章节呼吸与 `hush_before` 刻意静音，像素实测；标题卡那句算覆盖）。删除写死的 `duration_30_75s`、`shots_6_10`，改为 `duration_in_target`：`00_brief.yaml` 的 `target_duration: [min, max]`，缺省为脚本估算 ±25%。
- 分镜：删去 s02/s04/s05/s07/s08 的无声停留，片尾卡 8.8 s → 4.2 s。读不完的叠层先用时间解决（s04 读数改随 l06 出现、s05 运镜收短到 1.3 s 读数随之提前、s08 名词卡改随 l16 句首出现、s04 角标随镜头结束），剩下两张要点卡交 agy：
  - agy（gemini-4-carbon-high，沙箱，1 轮通过 Lint，540 s）删除了 s07 要点卡（2.1 s 插入镜头放不下任何可读文字，且与 s08 名词卡、l16 口播重复），把 s08 名词卡精简为「表面预融 / 准液态层 · 厚度纳米级 / 据 Slater & Michaelides 2019」。变更摘要：`episodes/ice-slippery/qa/writer_changes.md`，**G2 已重置为待审，请过目**。

### 1.3 本机路径
- `kepu/paths.py`：Blender / agy 按「`KEPU_BLENDER` / `KEPU_AGY` > `kepu.local.yaml`（不进 git）> PATH > 常见安装目录」查找；`render3d.py`、`agy_scriptwriter.py` 不再写死路径。
- 随仓字体 `library/fonts/`：`tools/build_fonts.py` 用本机已装的 Noto Sans SC（Regular/Bold）与 Noto Serif SC 可变字体（取 900 字重）做 GB2312 + 符号 + 剧集用字子集，改名 Kepu Sans SC / Kepu Serif SC（上游许可保留 'Source' 字名），附 OFL-1.1 原文，共 7.5 MB；**没有下载任何文件**。叠层经 Playwright 拦截虚拟地址 `https://kepu.fonts/` 从仓库加载字体（任何系统都可用）；QA 接触表、动作条、风格帧标注用 `paths.pil_font`。

### 顺带修复
- **ASR 门禁真正跑通**：Whisper small 下载后首次真实回听拦下 7 句，全部是同音字（路面/露面、牵绊/千瓣、法拉第/法拉蒂、它/他、冻/动……）。新增**强制比对**：文字不一致时，用 Whisper 的 teacher-forcing 概率在同一段音频下比较「听到的」与「原稿」，差 Δ ≤ 9 nats 判为同音字。标定（`qa/asr_calibration.json`）：真实台词 Δ 0–6.9；合成的真读错（千→三、零下→零上、两→三、少→多、冻成一块→分成两块）Δ 12.4–28.9。另加尾部幻觉过滤。
- s04 出处角标原来 `until: +6.0`，镜头缩短后会拖进 s06 法拉第镜头，现随 s04 结束。s08 手放的 pop 音效随名词卡移到 l16 句首。

### 回归构建（不加 `--soft-gates`，exit 0）
| 指标 | V1 基线 | Phase A |
|---|---|---|
| 片长 | 68.43 s | 53.27 s（目标 39.8–66.3 s） |
| 字幕覆盖率（叙事区间，像素实测） | — | **91.5%**（计划值 98.1%） |
| 字幕覆盖率（全片像素） | 56.2% | 72.0% |
| ASR 回听 | nocheck（无模型） | 18/18 通过（9 句文字一致，9 句同音字经强制比对） |
| readcheck | 15/15（靠无声停留） | 15/15（无停留） |
| keepout | 0 | 0 |
| 响度 I / TP / LRA | −14.0 / −1.6 / 2.5 | −14.0 / −1.6 / 2.2 |
| QA | 19/19 | 19/19（新增覆盖率与目标时长两项） |
| 渲染 | — | 重渲 7 镜 1337 s，3 镜命中缓存；10 段重新合成（字体变了） |
| 跨镜 L* | 5.1 – 52.5 | 5.3 – 52.6（s10 偏黑留待 Phase D 6.1） |

测试：`tests/test_phaseA.py` 20 项 + 原有 46 项，共 66 项通过。

### 遗留（不阻塞，后续阶段处理）
- `01_facts.yaml`、`02_script.yaml` 仍是规则生效前写的（出处签名 `unsigned`，每次构建告警）；Phase D 的 `SOURCES.jsonl` 与真实文献页需要 agy 检索时一并交给 agy。
- 9 句台词的**字符**相似度 < 0.92（同音字），靠强制比对通过；若要字符级也达标，需要拼音比对（需安装 `pypinyin`，未安装）。
