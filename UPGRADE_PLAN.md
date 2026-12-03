# kepu 管线升级计划：6 模块 × 3 Phase（待确认，尚未改代码）

> 目标目录：`E:\claude code\video\kepu`（原文的 `<你的目标Pipeline目录>` 按本项目理解）
> 参考核对：已读 lemo-opuscar 的 `readcheck.mjs`、`asr_check.py`、`mux.sh`、`INSTRUMENTS.md`、`sampler.py`（sampler.py 只读到约 40k/52k 字符）。
> 标注：**[现状]** 本仓库已有；**[新增]** / **[改]** 本次计划；**[冲突]** 方案与实测或参考实现不一致，需要你拍板。

---

## 0. 现状基线（改造从这里出发）

| 能力 | 现状 | 位置 |
|---|---|---|
| 音频驱动整数帧时间轴 | ✓ 每行 `ceil(时长×fps)` 帧，停顿取整帧；行间 0.14 / 意群 0.45 / 章节呼吸 1.0–1.4 s | `kepu/timeline.py` |
| 三级哈希缓存 | ✓ TTS（单句）/ 3D 镜头（单镜）/ 合成段（分段）。实测改一句只重渲 s04、只重做 s04 合成段 | `tts.py`、`render3d.py`、`segment.py` |
| 结构化事实绑定 | △ 行有 `fact_refs`，事实有 `kind: literature/calculation/history/common_knowledge`；**没有**“科学论断必须有 fact_refs”的强制检查，也没有估算/推断上屏标注检查 | `schemas.py`、`episode.py` |
| 词锚 | ✗ **静默回退**：`timeexpr.resolve()` 找不到子串时 `return rel0(lid)`（回到行首），不报错 | `timeexpr.py` 第 42 行 |
| SFX | ✗ **确认存在双响**：s07、s08 的 keycard 自动音效 `pop_soft` 与手写 `pop_soft` 落在同一个词锚上 | `compose.plan_compose`、`05_storyboard.yaml` |
| 配乐 | ✗ 正弦/失谐 pad（`audio.pad`）+ 14 种合成音效 | `audio.py` |
| 母带 | ✗ 单遍增益 + `alimiter`（无过采样）；成片 TP −1.0 dBTP、LRA 4.9 LU | `audio.loudnorm` |
| 颗粒 | 逐帧烘焙（`segment.PostLook`，单通道高斯平滑噪声） | `segment.py` |
| keepout | △ 有，但**按镜头手动声明**；而且名单进了渲染 key（只改 QA 元数据也会重渲） | `kit.py`、`qa.overlay_keepout` |
| QA | 14 项；无 ASR 回听、无阅读时长、无动作条、无 blackdetect | `qa.py` |
| 交付 | `final.mp4` + 同名 `final.srt`（烧录字幕成片 + 同名外挂字幕 → 本地播放器会出双字幕） | `compose.py` |

---

## 1. 需要你先拍板的冲突与取舍

| # | 方案原文 | 问题 | 我的建议 |
|---|---|---|---|
| C1 | readcheck：每条非装饰文本满足 `CJK/4.5 + 其他/15 + 1.5 s`，且 ≥ 1.8 s | ① 参考实现**豁免字幕条**（其停留时长由口播决定）。若字幕也套用，15 字字幕需 4.8 s，而口播一行平均 2.2 s，全片必挂。② 对设计叠层会强制加长停留：s07 要点卡需约 6 s（现在约 1.8 s），s04 读数约 5 s（现在约 1.3 s）。样片大概率超过 60 s | 字幕豁免；设计叠层（读数/要点卡/标签/铭牌/印章/标题）全检；3D 贴图里的字（论文版面、表盘刻度）默认 `pass`；**来源角标（16 px 灰字）是否必检需要你定**（必检会显著拉长镜头）。样片时长上限从 60 s 放宽到 75 s |
| C2 | 母带硬门槛 TP ≤ −1.5 dBTP；重试条件“TP > −1.0 时下调天花板” | 两个阈值不一致：TP 在 −1.0~−1.5 之间时既不重试又不达标 | 重试条件统一为 **TP > −1.5** |
| C3 | 两遍线性 `loudnorm` + LRA ≤ 3.0 LU | linear 模式只做整体增益，**不会压缩 LRA**；现在 LRA 4.9 来自配乐起伏和闪避深度 | 在音乐总线加慢压缩（2:1，约 6 dB GR），章节呼吸 swell 从 +2.5 dB 降到 +1.5 dB，并把 LRA 作为门禁检查 |
| C4 | 颗粒移到最终 FFmpeg 封装（`noise=c0s=2:allf=t`） | 最终封装加滤镜意味着**整片重新编码**，会抵消 P0-4 的增量合成（现在是 `-c copy` 无损拼接） | 改在**每个合成段编码时**加同一个 `noise` 滤镜（种子固定）：效果一致，增量不受影响 |
| C5 | 行级 `style_prompt` | Edge-TTS 免费接口不接受自定义 SSML（`mstts:express-as`），只能调 rate / pitch / volume | 字段保留；用 Edge-TTS 时 lint 给警告“未生效”。真要情绪表演需换引擎（另行决定） |
| C6 | 字幕在屏覆盖率 ≥ 85% | 本片 55 s 里标题卡 2.6 s + 片尾 4.0 s 没有字幕条，占 12%；只靠缩短停顿，上限约 88% | 标题卡上的大标题算作“该行在屏”；片尾缩到 3 s；配合新停顿规则后可达 ≥ 85% |
| C7 | 字幕“单行 12～20 字” | 现有短句（“可是算一算”5 字、“下次脚下一滑”6 字）是刻意的节奏短句 | > 20 字报错；< 12 字只警告 |
| C8 | 去水印预处理 | 去除 CC BY 作品上的署名/水印可能违反许可（移除权利管理信息） | **不做去水印**：带水印的图直接拒收；只做去黑边、对比度和色调归一化 |
| C9 | 真实论文摘录 | Rosenberg 2005（Physics Today）是付费文章，我无法核对原文；不能编造引文 | 两种方式二选一：(a) 改用开放获取、许可明确的论文，我取原文并逐字核对；(b) 你提供摘录原文。只放 1–2 句短引用 + 规范出处 |
| C10 | 语义对比色带 | 上一轮的教训：表盘红弧没有含义，结果和指针拼成了“✓” | 色带必须编码一个**对比**（例如“要融化 −15 ℃ 的冰需要的降幅” vs “实际 −0.003 ℃”），并在 G3 风格帧里人工确认 |
| C11 | Phase 3 端到端样片 | — | 用《冰为什么那么滑》作回归样片（指标可与前两轮对比）；是否再做一个新题目由你决定 |

---

## 2. 需要你单独批准的下载/安装（不会在未批准时进行）

| Phase | 内容 | 来源 | 大小（约） | 许可 |
|---|---|---|---|---|
| 1 | `soxr`、`soundfile`（pip） | PyPI | < 5 MB | BSD/LGPL |
| 1 | `faster-whisper` 及依赖（ctranslate2、tokenizers、av、onnxruntime） | PyPI | 约 100–150 MB | MIT 等 |
| 1 | Whisper `small` 模型（中文默认） | Hugging Face `Systran/faster-whisper-small` | 约 480 MB | MIT |
| 1 | 采样库：VSCO 2 CE（弦乐/竖琴/钢片琴等，按需取子集） | github.com/sgossner/VSCO-2-CE | 全量 395 MB；子集约 150 MB | CC0 |
| 1 | Salamander Grand Piano V3（暖色归位和弦） | freepats.zenvoid.org | 218 MB | CC BY 3.0（片尾署名） |
| 1 | Karoryfer（可选：低音脉冲/打击） | github.com/sfzinstruments | 74 MB | CC0 |
| 2 | 法拉第肖像等史料图（公有领域） | Wikimedia Commons | 每张 1–5 MB | PD/CC0，入账 `SOURCES.jsonl` |
| 2 | 开放获取论文原文（若选 C9-a） | 期刊官网 | < 5 MB | CC BY |
| 3 | CC0 HDRI 1k × 2 | polyhaven.com | 每个 1–3 MB | CC0 |

下载前我会再报一次实际文件名和大小。字体子集化只用本机已装的 OFL 字体（Noto Sans SC / 思源宋体），不需要下载。

---

## 3. Phase 1：阻断级修复与音频 / QA 闭环

> **状态（2026-12-03）：除 ASR 回听外已全部完成并验证，ASR 待模型下载。** 实测结果见 `PHASE2_3_REPORT.md` §9。
> - 3.1 ✓　3.2 ✓　3.3 ✓（VSCO 2 CE 子集 109 个文件、160.6 MB；Salamander 未下载，VSCO 里已有立式钢琴）　3.4 ✓　3.6 ✓　3.7 ✓　3.8 ✓　3.9 ✓　3.10 ✓（新增 22 个测试，全套 46 个通过）
> - 3.5：代码与离线测试已完成；Whisper `small` 的 `model.bin`（483.55 MB）等你确认后再下载。目前门禁如实报告“无法检查”（退出码 7）。
> - 与原计划的偏差：
>   - 预限幅改用快速释放（5/50 ms），避免和最终限幅器一起“泵”。
>   - 闪避和纯配乐段压低都按 K 加权、左右声道功率相加来计算。
>   - blackdetect 像素阈值从默认 0.10 收紧到 0.04：本片是低调夜景，0.10 会把夜空误判为黑帧。

### 3.1 词锚严格 Lint（模块 6.1）
- **[改] `kepu/timeexpr.py`**
  - 删除回退到行首的逻辑，找不到时抛出 `WordAnchorError(line, substr)`。
  - 匹配方式改为**按字符偏移**：在行文本里找到子串的位置，再映射到覆盖该位置的 TTS 词。这样解决“千分之三”被切成“千分”+“之三”的问题。
  - 需要在 `tts.py` 的 word 记录里保存字符偏移。
- **[改] `kepu/episode.py::lint_script`**
  - 静态解析故事板里所有时间表达式：动作 t0/t1、运镜 move、叠层 at/until、音效 at、post.blackout。
  - 检查：行存在；子串存在于该行（Phase 2 起改为检查 `say`）；跨镜头引用给警告。
- **[改] 事实绑定**
  - `Line` 新增 `claim: bool | None`。含数字或标记为 `claim` 的行，`fact_refs` 必须非空且全部存在。
  - 事实表新增 `kind: fact | calculation | estimate | inference`；原有的 `kind` 改名为 `basis`（literature/history/…），做一次迁移。
  - 引用了 `estimate` / `inference` 的行，同镜头画面上必须出现“≈”或“估算”（字幕或叠层任一处）。
- **[改] `kepu/cli.py`**：lint 失败退出码 2（退出码约定见 §6）。

### 3.2 SFX 去重与质感（模块 2.2）
- **[改] `compose.plan_compose`**：汇总事件后，±0.08 s 内已有手写 `sfx` 时抑制 `AUTO_SFX`。抑制记录写入 `sfx_events_*.json`，标记 `suppressed`。
- **[改] `audio.sfx()`**：所有合成拟音统一加短房间混响（size 0.3，mix 0.12），并对 4 kHz 以上做 −6 dB 的高架衰减。
- **[新增] QA `no_double_sfx`**：0.08 s 内同名音效出现两次即失败。

### 3.3 真实采样配乐引擎（模块 2.1）
- **[新增] `kepu/music/`**
  - `sampler.py`：乐器注册表 + 许可表；移调用 `soxr` 重采样，限制在 ±4 半音内。
  - round-robin 随机轮换，并带“不连续命中同一采样”的约束（参考实现里没有这条）。
  - 长音延展：从稳态段随机取 0.4–1.0 s 的颗粒，按基频周期互相关对齐，用 100 ms 升余弦交叉淡化拼接。
  - `credits()` 输出所用采样库的署名。
- **[新增] `kepu/music/pluck.py`**：Karplus-Strong 物理建模拨弦，不需要下载。
- **[新增] `kepu/music/arrange.py`**
  - 生成事件表 `(t, inst, pitch, dur, vel, pan, gain)`，按章节 `role` 切换织体：hook 用悬疑低音脉冲；body 用好奇拨弦；历史段用室内乐；机制段用澄澈泛音；ending 用温暖归位和弦。
  - 低频规则：pad ≥ MIDI 48；低音层加 2、3 次谐波；渲染后检查 20–120 Hz 能量比中高频低约 3 dB。
- **[新增] `kepu/music/room.py`**：合成 IR 的卷积混响，predelay 15 ms，mix 0.18–0.25。
- **[改] `audio.pad()`**：由 `arrange` + `sampler` 替代；旧 pad 保留为离线回退（采样库缺失时警告）。
- **[新增]** `library/samples/` 只放索引和许可文件，采样本体放仓库外的缓存目录。

### 3.4 母带封装链（模块 2.3）
- **[改] `audio.mix()`**
  - 人声总线：80 Hz 高通 + 轻压缩（3:1，约 4 dB GR）。
  - 闪避：attack 0.12 s、release 0.45 s，深度在 −10 ~ −13 dB 间按 RMS 自适应，保证人声高于配乐约 10 dB。
  - 音乐总线：慢压缩（见 C3）。
- **[改] `audio.read_wav()`**：校验 RIFF 头里 `data` 块长度与实际字节一致，截断文件直接报错。
- **[新增] `kepu/master.py`**
  - Pass 1：`loudnorm=I=-14:TP=-1.2:LRA=11:print_format=json`；若实测高于 0 LUFS，先预衰减再重测。
  - Pass 2：`loudnorm` 线性模式（带 measured_* 参数），然后 `aresample=192000,alimiter=limit=0.8318:attack=10:release=200:level=disabled:latency=1,aresample=48000`。
  - 封装后用 `ebur128=peak=true` 复测成片；TP > −1.5 时（见 C2）天花板下调 `peak + 1.3` dB，只重编音频（`-c:v copy`），最多 3 次。
  - 输出先写 `.part.mp4`，成功后原子替换。
- **[改] 颗粒**（见 C4）：`segment.PostLook` 去掉烘焙颗粒，`segment.encoder_args` 加 `noise=c0s=<style.grain>:allf=t`（矢量/像素风格为 0）。
- **[新增] QA 门禁**：I = −14.0 ± 0.4 LUFS；TP ≤ −1.5 dBTP；LRA ≤ 3.0 LU。

### 3.5 TTS 回听门禁 `asr_check`（模块 6.2）
- **[新增] `kepu/asr_check.py`**
  - faster-whisper `small`，CPU int8；每句两端补 0.6 s 静音，重采样到 16 kHz，用简体 `initial_prompt` 引导输出简体。
  - 比对：去标点、NFKC 归一化后，用 difflib 字符相似度，阈值 ≥ 0.92。
  - 数字按数值等价比对：一个数字读错或漏读，即使相似度够也判失败。
  - 结果按 TTS key 缓存，作为一级 ledger。
- **[新增] `kepu/cnnum.py`**：自写的中文数字解析，支持 十九、两千零二十六、百分之三十、千分之三、零下十五、1850年、小数。参考实现也是自写，不引入 cn2an。
- **[改] `cli.py`**：tts 之后跑 asr；失败的句子自动用 rate ±4% 重配 1 次，仍失败则退出码 3，列出差异。

### 3.6 阅读时长门禁 `readcheck`（模块 6.3）
- **[改] `overlays.py`**：每个模板声明“可读文本字段”（如 keycard 的 kicker/text/src），`OverlayRenderer.screen()` 返回 `text` 与包围框。
- **[改] `schemas.OverlayCue`**：新增 `pass_: bool`（YAML 写作 `pass: true`），用于装饰文字。
- **[新增] `kepu/readcheck.py`**
  - 按帧采样（每帧一次）计算每条文本“完整在屏且 alpha ≥ 0.9”的**连续**时长；被画面边缘裁切视为从未完整显示。
  - 规则：`CJK/4.5 + 其他非空白/15 + 1.5 s`，下限 1.8 s。字幕豁免；来源角标按 C1 的决定处理。
  - 输出 `qa/readcheck.json` 和 OK/BAD 列表；失败退出码 4。
- **[改] `05_storyboard.yaml`**：按检查结果延长 s04 读数、s07 要点卡等的停留（读数可跨镜头保留到 s05，与 s05 的“−15 ℃”左右对照）。

### 3.7 keepout 全覆盖（模块 6.4）
- **[改] `schemas.Shot.keepout`**：默认值 `"auto"`，即本镜头全部道具（排除 empty、灯光）。
- **[改] `schemas.OverlayCue`**：新增 `allow_over: [物体]`，用于有意压在物体上的标签（例如 s08 晶格标签）。
- **[改] `render3d` / `kit`**：投影导出从渲染任务里拆出，变成独立的**探针任务**（只摆位、不出图，几秒钟）。
  - 渲染 key 不再包含 anchors/keepout 名单（顺带解决 P1-11）。
  - 探针结果另行缓存。
- **[改] `qa.overlay_keepout`**：遵守 `allow_over`；引线截断沿用 `segment.leader_end`。

### 3.8 关键动作条 + 接触表（模块 6.5）
- **[新增] `kepu/strips.py`**
  - 镜头字段 `strips: [{at, dur}]`，另外自动收录位移或旋转幅度大的动作和运镜窗口。
  - 从成片按 0.2 s 抽帧拼条，输出 `qa/strips/<shot>_<n>.jpg`；全片接触表沿用现有实现。
  - 每次构建后我都会逐张看。

### 3.9 交付物终审（模块 6.6）
- **[改] `compose.py`**：外挂字幕改名为 `10_out/subtitles_zh.srt`，不再和视频同名。
- **[新增] QA `blackdetect`**：白名单是时间轴里计划的黑场/淡黑窗口和片尾，白名单外出现 ≥ 0.1 s 的黑帧即失败。
- 现有 `ebur128` 复测并入母带门禁。

### 3.10 Phase 1 回归测试清单（`tests/`）
| 测试 | 内容 |
|---|---|
| `test_word_anchor_missing_raises` | 不存在的子串抛错，不回退到行首 |
| `test_lint_reports_bad_storyboard_anchor` | 静态 lint 能找出故事板里的坏词锚 |
| `test_word_anchor_spanning_tts_words` | “千分之三”跨两个 TTS 词时按字符偏移正确定位 |
| `test_claim_lines_need_fact_refs` / `test_estimate_needs_marker` | 事实绑定与“≈/估算”标注 |
| `test_auto_sfx_suppressed_near_explicit` | 用 s07/s08 实际数据，双响被抑制 |
| `test_sampler_pitch_limit` / `test_round_robin_no_repeat` / `test_long_note_seamless` | 移调范围；不连续重复；拼接处无爆音（样点跳变阈值） |
| `test_lowfreq_balance` | 20–120 Hz 比中高频低 ≥ 3 dB |
| `test_wav_truncation_detected` | 截断的 WAV 被拒收 |
| `test_master_gates` | 合成测试信号经母带链后：I ±0.4、TP ≤ −1.5、LRA ≤ 3 |
| `test_cn_number_parse` | 十九 / 两千零二十六 / 百分之三十 / 千分之三 / 零下十五 / 1850年 |
| `test_asr_compare` | 模拟转写：相似度通过但数字读错 → 判失败（不需要模型） |
| `test_readcheck_rules` | 公式、字幕豁免、`pass` 豁免、被裁切判失败 |
| `test_keepout_auto_and_allow_over` | 默认全道具；`allow_over` 生效 |
| `test_render_key_excludes_probe_lists` | 只改 keepout 名单不触发重渲 |
| `test_blackdetect_whitelist` / `test_srt_name` | 黑场白名单；字幕文件名 |
| 现有 14 项 | 全部保持通过（含“改一句只影响 s04”的渲染/合成 key 测试） |

**Phase 1 端到端验收**：用 final 质量重建本片，要求：
- 新旧门禁全部通过；18 句 ASR 全部通过；readcheck 通过；无双响；
- I/TP/LRA 达标；动作条已生成并逐张查看；改一句演示仍然只重渲 s04。

**代价**：探针拆分会改变渲染 key，需要全量 3D 重渲一次（约 45 min）+ 全量合成（约 3 min）。

---

## 4. Phase 2：导演层、文案与真实素材闭环

### 4.1 Treatment First（模块 1.1）
- **[新增] `library/templates/TREATMENT.md`**：固定章节，即 3 套候选结构及选型理由、6 步开场、量级具象换算表、反常识因果桥、逐镜构图理由、节拍表、三层声效表。
- **[新增] `kepu/treatment.py`**
  - 检查各章节存在且表格非空。
  - 交叉检查：每条含数字的事实都在换算表里有类比；故事板每个镜头 id 都在“逐镜构图理由”表里；每章都有声效行。
- **[改] `cli.py` / `00_approvals.yaml`**：新增门禁 **G1.5**。treatment 未批准时，不进入口播定稿与 TTS（`--allow-draft` 可绕过并在报告里标注）。
- **本片**：我写 `01.5_treatment.md`，按它重做开场钩子（课本误区 + 百年争论）和换算类比。脚本改动需要你重新审 G2。

### 4.2 口播 Schema（模块 1.2）
- **[改] `schemas.Line`**
  - `text`（屏显）与 `say`（朗读，可选）分离；新增 `rate` / `pitch` / `volume` / `style_prompt` / `claim`。
  - `text` 规则：数字用阿拉伯数字；> 20 字报错；< 12 字警告（见 C7）。
- **[改] `tts.py`**：朗读 `say or text`，按行设置 rate/pitch；缓存 key 包含这些参数。
- **[改] 词锚与 asr**：词锚和 asr 比对都基于 `say`；字幕与 readcheck 基于 `text`。

### 4.3 自适应节奏（模块 1.3）
- **[改] `timeline.py`**
  - 行间 0.12 s、意群 0.32 s。
  - 章节呼吸按预估成片总长缩放：短于 120 s 用 0.55–0.80 s，否则 1.0–1.8 s。
- **[新增] 行字段 `hush_before: 0.3`**：音乐总线在该行前断开 0.25–0.35 s。
- **[新增] 镜头字段 `audio_lead`**：大于 0 为 J-cut（声音先于画面），小于 0 为 L-cut。
- **[新增] QA**：字幕覆盖率 ≥ 85%（标题卡计入，见 C6）；静音/近静音 ≥ 2 处；J/L-cut ≥ 2 处。

### 4.4 真实双栏文献 + 动态荧光笔（模块 3.1）
- **[改] `overlays.x_doc_page`**
  - 双栏期刊版面：真实页眉、卷期、标题、作者、正文摘录。
  - 摘录必须来自事实表 `source.excerpt`（逐字），并带 url 和许可（见 C9）。
  - Playwright 回传关键句每一行的包围框（UV 坐标）。
- **[改] `kit.py`**：新增 `highlighter` 子道具，即贴在纸面上的黄色面片（multiply 混合，α≈0.6），x 方向逐行生长，由 `value` 动作按词级时间戳驱动。
- **[新增] 叠层模板 `translation_card`**：金色竖条 + 中文译文 + 规范出处。

### 4.5 `ARCHIVE_FRAME` 与素材账本（模块 3.2）
- **[新增] `kit.picture_frame`**：木纹/镀金斜切边框 + 低反光玻璃 + 图片贴图。
- **[新增] `kepu/assets.py` + `assets/SOURCES.jsonl`**
  - 记录 url、作者、年份、许可。只接受 PD / CC0 / CC BY；“no known restrictions”或来源不明一律拒收。
  - 预处理：去黑边、对比度和色调归一化；不做去水印（见 C8）。
- **本片**：新增一个 ARCHIVE_FRAME 镜头（法拉第肖像，公有领域），替换或补充 s06 的部分时长。

### 4.6 CREDITS 与字体子集化（模块 3.3）
- **[新增] `kepu/credits.py`**：汇总图片、采样库（Salamander 为 CC BY）、字体（OFL）、TTS 引擎与音色、文献摘录，生成 `10_out/CREDITS.md` 并填入片尾卡。
- **[新增] `kepu/fonts.py`**
  - 用 fontTools 按全片实际字符子集化，输出到 `episodes/<slug>/fonts/*.woff2`，并附 OFL 许可。
  - 叠层以 base64 data URI 内嵌字体：之前 Chromium 拦截过 `file://` 字体，这样完全离线、零依赖。

### 4.7 Phase 2 回归测试
- treatment lint：缺章节失败；换算表缺数字失败。
- `say/text`：TTS key 用 `say`，字幕用 `text`，词锚按 `say` 解析。
- 文献：版面无灰条；高亮框数量与关键句行数一致；高亮时间跟随词锚。
- 素材：`SOURCES` 许可校验（拒收 no-known-restrictions）；`CREDITS` 汇总完整。
- 字体：子集覆盖全部已用字符；断网渲染无缺字。
- 节奏：覆盖率计算、静音数、J/L-cut 数。
- Phase 1 全部测试保持通过。

**验收**：本片 v3 成片，全部门禁通过；G1.5 / G2 需要你审。

---

## 5. Phase 3：风格包抽象与 3D 质感统一

### 5.1 风格包（模块 4）
- **[新增] `styles/dark-tabletop/`**
  - `style.json`：画幅、帧率、引擎。
  - `STYLE.md`：11 节规范。
  - `style.yaml`：灯光、色温、暗角、亮度带、字体令牌、语速、配器色板。
  - `styleframe.jpg`。
  - 由 `library/style_presets/dark_tabletop_v1.yaml` 和 `overlays.TOK` 迁移而来。
- **[新增] `kepu/style.py`**
  - 统一加载，替代 `render3d.load_style` 和 `overlays.TOK`。
  - 每个令牌标注层级：safe / temperament / red-line。
- **[新增] `python -m kepu style diff <slug> --base <slug>`**
  - 同一帧左右对比，输出 `styleframe-vs-base.jpg` 和按层级分组的 `CHANGES.md`。
  - 涉及红线令牌时拒绝执行，除非显式 `--force`。

### 5.2 角色与吉祥物（模块 5.1）
- **[改] `kit.peg_doll`**：头径默认 0.165 × 身高；肩部球关节；立体领口/马甲替代胸前白条。
- **[改] `kit.mascot_icecube`**：圆润倒角 + SSS + 轮廓背光；眉毛与 `expression: happy | curious | surprised`；眨眼改成平滑曲线，不再用 `if` 硬切。
- **[新增] 缓动**：`anticipate` / `overshoot`；动作字段 `aaf: {anticipate, overshoot}` 自动展开为“预备-动作-跟随”三段。大位移动作没写 aaf 时 lint 给警告。

### 5.3 布光与语义数据道具（模块 5.2）
- **[改]** 场景默认低强度 CC0 HDRI + 暖色实用光 + 冷轮廓光（需要下载，见 §2）。
- **[改] 数据道具**：`gauge` / `thermometer` 新增 `bands: [{from, to, color, label}]`，色带必须编码对比（见 C10）。
- **[新增] 镜头字段 `subtitle_safe: dark`**：合成时在 y 920–1080 加深色渐变，保护白字幕（微观、高密度镜头默认开启）。

### 5.4 统一投影与 CoC 剔除（模块 5.3）
- **[改] `kit.py`**：唯一的 `project(points)`（numpy）驱动锚点、keepout、对焦和聚光跟踪；现有的 `world_to_camera_view` 调用全部替换。
- **[改] 粒子剔除**：按焦距、fstop、对焦距离、传感器宽度计算每个粒子的弥散圆直径（像素），超过阈值（1080p 下 24 px）就隐藏，替代现在的 `MOTE_CULL`。会改动 kit 全局代码，因此全量重渲。

### 5.5 跨镜曝光归一化（模块 5.4）
- **[改] `segment.py`**
  - 从 3D 帧采样测出镜头平均 L* 和 b*，按镜头类型的目标带计算增益/伽马（叙事镜头 28–42；夜景和片尾 ≥ 14），限幅 ±0.6 EV；桌面去橙。
  - 校正量写入合成段 key。
- **[新增] QA**：每镜 L* 落在目标带内；相邻镜头 ΔL* ≤ 12（计划内的淡黑转场除外）。

### 5.6 Phase 3 验收
- 测试：风格加载与令牌分层；diff 产物；aaf 展开；CoC 计算（合成数值）；投影函数与旧实现一致；曝光归一化收敛；Phase 1–2 全部测试保持通过。
- 端到端：重建本片，出全指标对比表（第一轮 → 第二轮 → 本轮 → 参考 A/B），附动作条和并排图。是否加做新题目见 C11。

---

## 6. 工具契约与退出码（全 Phase 通用）

| 退出码 | 含义 |
|---|---|
| 0 | 通过 |
| 1 | 构建异常（渲染器、编码器、IO） |
| 2 | lint 失败（词锚、事实绑定、文案规则、treatment） |
| 3 | ASR 回听失败 |
| 4 | readcheck 失败 |
| 5 | 母带门禁失败（I/TP/LRA） |
| 6 | 其他 QA 门禁失败（keepout、blackdetect、覆盖率等） |
| 7 | 无法检查（模型缺失、无文本等）——**不算通过** |

每个门禁都把结构化结果写入 `qa/<gate>.json`，`qa_report_final.json` 汇总。

---

## 7. 节奏与时间预估
- **每个 Phase**：先改代码和测试 → 出 G3 风格帧（我看图）→ final 全量构建（3D 约 45 min，合成约 3 min）→ 门禁 → 看动作条和并排图 → 更新报告 → 停下等你确认下一 Phase。
- **规模预估**：Phase 1 最大（音频引擎 + 4 个新门禁）；Phase 2 需要你审 treatment、脚本和素材许可；Phase 3 以 3D 和风格为主。
