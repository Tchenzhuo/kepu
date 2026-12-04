# kepu V2 升级报告

方案：[UPGRADE_V2_SPEC.md](UPGRADE_V2_SPEC.md)（2026-12-03）。逐阶段记录：[UPGRADE_V2_STATUS.md](UPGRADE_V2_STATUS.md)。
基线验证集 `episodes/ice-slippery`，最终构建 `python -m kepu build episodes/ice-slippery --quality final --allow-draft`，**不加 `--soft-gates`，exit 0**（`episodes/ice-slippery/qa/phaseE_final_build.log`）。

## 1. 关键指标对比

| 指标 | V1 基线 | V2 最终 | 验收要求 |
|---|---|---|---|
| ASR 回听 | `nocheck`（无模型） | **18/18 真实通过**：10 句文字一致；6 句同音字按拼音一致（pypinyin）；2 句同音字把数字听岔（“零下”听成“淋下”、“牵绊”听成“千半”），经强制比对证明读的是原稿 | 真实跑通 ✅；每句相似度 ≥ 0.92（按字或按拼音取高者，最低 0.923）✅ |
| 3D 穿模 | 未检测（Phase B 实测 16 对） | **0**（730 帧，14 个道具自动接地；`qa/collision.json` 的 clips 为空） | 0 ✅ |
| keepout 2D 防遮挡 | 0 | **0**（40 个受保护物体） | 0 ✅ |
| 字幕覆盖率（叙事区间，像素实测） | 56.2%（全片像素） | **91.0%** | ≥ 85% ✅ |
| 字幕背景对比度（最弱一条） | 未检测（s08 白字撞白球） | **5.7 : 1**，自适应托底 0.15–0.55 | ≥ 4.5 : 1 ✅ |
| 宏观大场景建立镜头 | 0 | **1**（s06h 1850 讲堂，前景–中景–远景 + 景深雾，J-cut 进入） | ≥ 1 ✅ |
| 跨镜 L* 范围 | 5.1 – 52.5（s02 14.0、s09 14.7、s10 5.1 黑死） | **16.6 – 50.9**，最大相邻跳变 19.4 | 无 L* < 16、无断崖 ✅ |
| s07 文献页 | 46 行灰条假论文 | 真实首页：Nagata et al., *Acc. Chem. Res.* 52:1006 (2019, CC BY 4.0)，逐字摘要 + 荧光笔高亮 | 真实文献 ✅ |
| 片尾署名 | 写死的旧文案 | 由 `SOURCES.jsonl` 生成：配音 · VSCO 2 CE（CC0）· 音效 · 3D 画面 · 字体 | 台账 + VSCO 2 CE ✅ |
| 响度 I / TP / LRA | −14.0 / −1.6 / 2.5 | −13.9 / −1.6 / **3.2** | ±0.4 / ≤ −1.5 / 2.5–6.5 ✅ |
| 片长 | 68.43 s | 53.97 s（目标 39.8–66.3 s） | — |
| QA 自动检查 | 19/19 | **22/22**（新增跨镜亮度、字幕对比度、版权台账） | 全绿 ✅ |
| 自动化测试 | 46 | **125** 通过 | 全绿 ✅ |
| 建模风格对比图 | — | `episodes/ice-slippery/qa/modeling_style_board.jpg`（4 风格 × 4 镜头） | ✅ |

### 渲染耗时
| 场景 | 耗时 |
|---|---|
| 全片 11 镜 Blender 串行重渲（Phase B / C） | 2377 s / 2572 s |
| Phase D 改动的 5 个 Blender 镜头，`--render-workers 2` 并行 | 单进程渲染量合计 1244 s，整次构建墙钟 851 s（含 TTS/ASR/探针/合成/QA） |
| s10 片尾卡：Blender（Phase C）→ web 引擎 | 168.8 s → **3.8 s**（约 44 倍） |
| 无改动重跑（全部命中缓存，含 ASR 全量重听） | 93 s |
| 改一章配乐或一个音效 | 只重渲该章乐器（章节缓存；全部命中时 0 次重渲） |

## 2. 改动文件清单

**新增模块**：`kepu/paths.py`（本机路径）、`kepu/provenance.py`（文案出处签名）、`kepu/modeling_style.py`（建模风格）、`kepu/style_board.py`、`kepu/render_web.py`（web 引擎）、`kepu/locks.py`（PID 锁）、`kepu/sources.py`（版权台账）、`kepu/treatment.py`（导演阐述检查）、`kepu/storyboard_draft.py`（分镜草拟）、`kepu/t2s_table.py`（繁简对照）、`kepu/blender/sets/`（4 套宏观大景）。
**改动模块**：`kepu/schemas.py`、`cli.py`、`episode.py`、`tts.py`、`asr_check.py`、`cnnum.py`、`timeline.py`、`readcheck.py`、`overlays.py`、`compose.py`、`segment.py`、`audio.py`、`music/arrange.py`、`qa.py`、`strips.py`、`render3d.py`、`blender/kit.py`。
**风格与字体资产**：`library/modeling_styles/{tabletop_miniature_v2, architectural_diorama, stylized_lowpoly_craft, technical_cutaway_lab}/{style.yaml, STYLE.md}`、`library/fonts/`（OFL 子集）。
**工具**：`tools/agy_scriptwriter.py`（屏显文字、版权台账、导演阐述规则，超时可配）、`tools/migrate_onscreen_copy.py`、`tools/build_fonts.py`、`tools/set_board.py`。
**测试**：`tests/test_phaseA.py`–`test_phaseE.py`（新增 79 项），`test_core.py`、`test_phase1.py` 随新行为调整。
**文档**：`README.md`、`WRITER_POLICY.md`、`UPGRADE_V2_SPEC.md`、`UPGRADE_V2_STATUS.md`、本报告。
**ice-slippery**：`00_brief.yaml`（建模风格）、`02_script.yaml`（l18 刻意静音，时间字段）、`02b_onscreen.yaml`（新文件，agy）、`SOURCES.jsonl`（新文件，agy）、`01.5_treatment.md`（新文件，agy）、`05_storyboard.yaml`（版式坐标改为 copy 引用、去无声停留、接地与豁免、s06h 大景与 J-cut、曝光修正、s10 走 web）、`05_storyboard.draft.yaml`（草拟工具示例输出）。
统计：自 V1 导入以来代码、工具与测试 41 个文件，+5583 / −312 行。

## 3. 遗留事项

1. **待你审核的文案（G1/G2 已重置为待审）**：agy 本次写的 `SOURCES.jsonl`、`s07.doc_page`（Nagata 2019 首页与摘要）、`s07.credit`、片尾 `refs`（`qa/agy_phaseD.log`）以及新的 `01.5_treatment.md`（`qa/agy_phaseE.log`）。Phase A 的屏显文字改动（`qa/writer_changes.md` 早先版本）也仍待审。
2. **相似度 ≥ 0.92（2026-12-04 经你确认后补齐）**：装了 `pypinyin` 0.55.0（PyPI，840 KB，MIT），没装 `zhconv`（GPLv2+，而且对同音字没用）。按拼音比较时，两个字只要有一个读音相同就算一致：pypinyin 把“露面”读作 lòu miàn，而配音读的是 lù，不这样处理 l01 只有 0.90。8 句同音字的拼音相似度 0.923–1.0，“少/多”“冻成/分成”这类真读错仍判失败。按字算的相似度没有变（0.77–0.91）。l08、l14 的数字仍靠强制比对通过，因为同音字把数字听岔了：“零下”听成“淋下”丢了负号，“牵绊”听成“千半”多出个 1000。回听缓存的 key 加入了 pypinyin 版本。复跑构建（不加 `--soft-gates`）exit 0，QA 22/22，日志见 `episodes/ice-slippery/qa/pinyin_build.log`。
3. `01_facts.yaml`、`02_script.yaml` 仍是写作规则生效前的文件（出处签名 `unsigned`，构建时告警，不阻塞）。
4. 宏观大景在 4 种风格下差别较小（大景的世界与雾由布景自带参数决定，风格主要改材质）；EEVEE 5.0.1 下冰湖布景的世界体积雾会整帧全黑，已改用体积雾盒子规避。
5. `kokoro_local` / `gemini_tts` / `openai_compatible` 只做了接口与报错路径的测试，没有实际调用（需要安装包、模型或 API 密钥）。
6. 本机 `C:\.cache\set_board\` 里有一张 Phase B 调试时误写的帧，可手动删除。
