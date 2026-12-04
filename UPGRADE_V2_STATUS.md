# V2 升级实施状态

方案原文：[UPGRADE_V2_SPEC.md](UPGRADE_V2_SPEC.md)。按 Phase A → E 顺序推进；每个阶段补齐单测，并在 `episodes/ice-slippery` 上不加 `--soft-gates` 跑通 `python -m kepu build episodes/ice-slippery --quality final --allow-draft` 后才进入下一阶段。

| 阶段 | 状态 |
|---|---|
| A 紧急止血（模块一） | ✅ 2026-12-03 完成 |
| B 防穿模与接触、宏观大景（模块二、三） | ✅ 2026-12-04 完成 |
| C 建模风格模块（模块四） | ✅ 2026-12-04 完成 |
| D 双引擎渲染、画质/音频门禁（模块五、六.1–6.2） | ✅ 2026-12-04 完成 |
| E 多后端 TTS、ASR 增强、导演前置与分镜草拟（模块六.3、七） | ✅ 2026-12-04 完成 |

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

## Phase B（模块二、三）
- kit：支撑面登记（desk/floor/ground/table）、`place_on` 按修改器生效后的网格最低点自动接地、`floor_clamp` 逐帧防扎地、`Action.floor_z`；探针阶段碰撞门禁（BVH，网格内缩 2 mm，晶格按球体精确判定）→ `qa/collision.json`，退出码 8，`--until probe` 只跑到门禁。
- 修复：钉偶衬衫/围巾挂到根节点、手臂枢轴移到身体外侧；冰盘边圈挂到冰盘；晶格振幅上限 0.26 a + 近邻斥力。
- ice-slippery 现存穿模 16 对全部清零：温度计刻度板插入桌面 21.6 mm、滑冰小人摔倒插入冰盘 20 mm/桌面 10 mm、法拉第手臂插入桌面、吉祥物陷入舞台、鞋底/冰片陷入冰面；裤腿入鞋口与冰块接缝光条用 `allow_intersect` 豁免。
- 宏观：新镜头类型 ESTAB_WIDE / ENV_AERIAL / ARCH_HALL + `scale_tier`；`kepu/blender/sets/` 4 套大景（城市大道、讲堂书库、冰湖远山、展厅沙盘），世界环境 solid / gradient_horizon / nishita_sky / hdri + 景深雾；`tools/set_board.py` → `qa/macro_set_board.jpg`；QA 建议项 `macro_establishing_shot`（不阻塞）。
- ice-slippery 新增 s06h（ARCH_HALL，讲堂大景推向讲台，配 l09「1850年 伦敦」），s06 改为 l10–l12。
- 已知限制：EEVEE 5.0.1 下冰湖布景开世界体积雾会整帧全黑（其他布景正常），该布景改用两个按高度递减的体积雾盒子。
### 回归构建（不加 `--soft-gates`，exit 0，`episodes/ice-slippery/qa/phaseB_build.log`）
| 指标 | Phase A | Phase B |
|---|---|---|
| 片长 | 53.27 s | 53.27 s（新增 s06h，s06 相应缩短） |
| 穿模（探针碰撞门禁） | 未检测（实测 16 对） | **0**（773 帧、15 个道具自动接地） |
| keepout | 0 | 0 |
| 宏观大景 | 0 | 1（s06h ARCH_HALL，`macro_establishing_shot` 建议项通过） |
| 字幕覆盖率（叙事区间） | 91.5% | 91.5% |
| ASR / readcheck | 18/18 · 15/15 | 18/18 · 15/15 |
| 响度 I / TP / LRA | −14.0 / −1.6 / 2.2 | −14.0 / −1.6 / 2.2 |
| QA | 19/19 | 19/19 |
| 渲染 | — | 11 镜全部重渲（kit 签名变化），整体 2377 s |
| 跨镜 L* | 5.3 – 52.6 | 5.3 – 52.6（s02 12.0、s09 14.8、s10 5.3 偏黑，Phase D 6.1 处理） |

测试：`tests/test_phaseB.py` 9 项（含真实 Blender 探针），共 75 项通过。

- 调试时误在 `C:\.cache\set_board\` 写了一张调试帧（相对路径），可手动删除，不影响项目。

## Phase C（模块四）
- `kepu/modeling_style.py`：三层（风格 DNA `dna_locked` / 可调二级参数 / 单集 `style_overrides`），改 DNA 直接报错；`resolve()` 输出六段 + V1 兼容键 + 内容哈希。`00_brief.yaml` 新增 `modeling_style`、`style_overrides`；旧 `style_preset: dark_tabletop_v1` 自动映射到 `tabletop_miniature_v2`。ice-slippery 已改为 `modeling_style: tabletop_miniature_v2`。
- Blender kit `StyleContext`：场景和道具照常搭好后整体过一遍风格——倒角倍率/段数（0 即去倒角）、平直/加权法线着色、细分、只向内的手工微凹痕（不制造新接触，摆放与穿模门禁照常有效）；材质节点后处理（粗糙度偏移与区间、饱和度/明度、调色板单色映射、染色、金属/次表面/自发光增益、微噪点凹凸、AO 缝隙做旧、纸艺/拉丝金属/白模质感）；主/辅/轮廓光比例；AgX 色调与默认光圈。建造时只有两处读风格：`prim()` 的低多边形段数、`peg_doll()` 的角色范式（木偶 / 黏土 / 无五官比例人 / 低多边形），动作挂点名称不变。贴图面板（论文页、表盘）与纯发光体不改。
- 3D 缓存 key 只含会改变像素的风格段（`render3d.style_for_kit`）：只改后期或验收参数不重渲 3D；换风格自动失效旧帧。
- `overlays.py` 去掉写死的 `TOK`：模板只引用 CSS 变量，`css_root(typography_2d)` 生成 `:root{...}`（字体角色、强调色、印章色、卡片底色/圆角/质感、字幕字号与位置），并进入叠层/贴图缓存 key。
- QA 亮度带与过曝上限取自风格 `qa_targets`（`luma_mean_in_style_band`、`clip_frac_in_style_limit`）；焦段带作为建议项（`lens_outside_band`）。
- CLI：`--style <id>` 换整套风格试片（本集微调不带过去，报告与视频写到 `variants/<id>/`，不覆盖正片）；`python -m kepu styles`；`python -m kepu style-board` → `episodes/ice-slippery/qa/modeling_style_board.jpg`（4 风格 × 4 镜头：s04 数据道具 / s05 人物 / s06h 宏观讲堂 / s08 微观晶格，叠层按各风格排版）。
- 默认风格调整：微噪点凹凸 0.12 → 0.07，且不加在玻璃/冰和强烈非等比缩放的物体上（否则温度计液柱出现点状条纹）。单帧对比：s05 默认风格 L* 53.1，Phase B 为 53.0。

### 回归构建（不加 `--soft-gates`，exit 0，`episodes/ice-slippery/qa/phaseC_build.log`）
| 指标 | Phase B | Phase C |
|---|---|---|
| QA | 19/19 | 19/19（亮度带改由风格给出） |
| 穿模 / keepout | 0 / 0 | 0 / 0（773 帧，15 个道具接地） |
| 字幕覆盖率 / 片长 | 91.5% / 53.27 s | 91.5% / 53.27 s |
| 响度 I / TP / LRA | −14.0 / −1.6 / 2.2 | −14.0 / −1.6 / 2.2 |
| 渲染 | 11 镜 2377 s | 11 镜全部重渲（kit 改动），整体 2572 s（串行，期间同时在跑风格图板与测试） |
| 跨镜 L* | 5.3 – 52.6 | 5.3 – 52.6（s02 12.0、s09 14.8、s10 5.3 留给 Phase D） |

测试：`tests/test_phaseC.py` 10 项（含真实 Blender 渲染：低多边形去倒角/平直着色/凹痕、白模无五官人偶、灯光比例、默认风格曝光不变），共 85 项通过。

## Phase D（模块五、六.1–6.2）
- **双引擎**：`Shot.engine: auto|blender|web`（auto：标题/片尾/档案/地图/社交卡等纯 2D 镜头走 web），`kepu/render_web.py` 用 Chromium 逐帧调用 `window.render(t)`，帧目录格式与 Blender 相同；`--web-workers`（默认 3）把一个 web 镜头的帧分给多个浏览器进程；内置 `backdrop`、`doc_scan` 两个模板，颜色字体跟随建模风格。`--render-workers`（默认 2）并行渲染 Blender 镜头；`kepu/locks.py` 给每期构建（`.build.lock`）和每个渲染目录加 PID 锁，死锁自动接管。
- **跨镜亮度**：QA `per_shot_luma_consistent`（除 BLACKOUT 外 L* ≥ 风格下限 16，相邻跳变 ≤ 22，统计时去掉黑场转场与 blackout）。ice-slippery：s02 标题卡 `set_params.exposure: 1.5`、s09 夜路 `+0.6`、s03 合成时 `post.exposure: -0.6`（线性光里轻调，不重渲 3D）、s10 片尾卡改走 web 引擎（风格色背景 + 漂浮光点）并把片尾卡整屏压暗从 0.72 降为柔和径向。
- **字幕可读**：QA `subtitle_bg_contrast_ok`（成片上每条字幕两个时刻，字形与描边之外的背景 p90 亮度，对比度 ≥ 4.5:1）。字幕托底：合成前在渲染帧上**模拟**“暗带 + 字幕”叠加，按 0.05 一档选出刚好达到 5:1 的最弱暗带（上限 0.7），每个镜头内相邻字幕共用一条，随字幕淡入淡出。首版用线性光模型高估了需要（几乎全部 0.7），也曾跨镜头分组、径向渐变让长字幕两端只有一半浓度，已改正。
- **真实文献页与版权台账**：文献页文字移入 `02b_onscreen.yaml`（`s07.doc_page`，分镜只留 `copy:` 引用），模板按真实首页排版，没有灰条。agy（gemini-4-carbon-high，沙箱）首次运行 15 分钟超时、已自动回滚；放宽到 35 分钟后完成（2070 s）：选了开放许可的 Nagata et al., *Acc. Chem. Res.* 52(4):1006–1015 (2019, CC BY 4.0) 作文献页，逐字摘录摘要并高亮“准液态层是冰面润滑的关键”一句，改写 s07 角标与片尾 refs，写出 `SOURCES.jsonl`（5 篇文献 + 配音、VSCO 2 CE 采样、程序音效、3D 画面、字体）。**G1、G2 已重置为待审，变更见 `episodes/ice-slippery/qa/agy_phaseD.log`。** 片尾 credits 在构建时由台账生成（只列本片配乐实际用到的采样库），QA `sources_credited` 核对 `audio_report` 的采样库与文献页 `source_id`。
- **剪辑语法与声音**：`Shot.audio_lead`（J/L-cut，只挪画面切点）；s06h `audio_lead: 0.3`——“1850年 伦敦”在黑场里先响起。`Line.hush_before`：l18 前 0.7 s 刻意静音（时间轴插入、配乐 0.25 s 内降到 −36 dB，下一句带一个和弦落点回来）。删去总混二次电平拉平；章节呼吸抬升 0.5 → 3 dB；LRA 门禁改为 2.5–6.5 LU；配乐每章以解决和弦收尾并延音、节奏声部提前一拍停、`turn` 章与静音后那句有重音落点；配乐按章节缓存（`.cache/music/`，重跑全部命中）。
- 构建用 Phase D 代码快照运行（不含 Phase E 的导演阐述门禁与 TTS/ASR 改动）。

### 回归构建（不加 `--soft-gates`，exit 0，`episodes/ice-slippery/qa/phaseD_build.log`）
| 指标 | Phase C | Phase D |
|---|---|---|
| QA | 19/19 | **22/22**（新增跨镜亮度、字幕对比度、版权台账三项） |
| 跨镜 L* | 5.3 – 52.6（3 镜 < 16） | **16.6 – 50.9**，无断崖（最大相邻跳变 19.4） |
| 字幕对比度（最弱一条） | 未检测 | **5.7 : 1**（门槛 4.5），托底 0.15–0.55 |
| 响度 I / TP / LRA | −14.0 / −1.6 / 2.2 | −13.9 / −1.6 / **3.2** |
| 字幕覆盖率 / 片长 | 91.5% / 53.27 s | 91.0% / 53.97 s（+0.7 s 刻意静音，覆盖率已扣除） |
| 穿模 / keepout | 0 / 0 | 0 / 0（730 帧，14 个道具；s10 改走 web 不再探针） |
| 渲染 | 11 镜串行 2572 s | 改动的 6 镜：Blender 5 镜双进程并行 1244 s 渲染量、墙钟 851 s（整次构建）；s10 web **3.8 s**（Phase C 的 Blender 片尾 168.8 s，约 44 倍） |

测试：`tests/test_phaseD.py` 14 项（web 引擎真实渲染与缓存、PID 锁、J/L-cut 与刻意静音的时间轴、混音闪避、乐句收尾与章节缓存、LRA 门禁、亮度一致性、托底与对比度、台账署名、文献页模板）；`test_core` 的“台词必须在本镜头内开始”放宽为允许 J-cut 提前量。

## Phase E（模块六.3、七）
- **TTS 后端接口**（`kepu/tts.py`）：`TTSProvider` + 注册表，`edge`（默认）/ `kokoro_local` / `gemini_tts` / `openai_compatible`；`Voice` 新增 `model`、`endpoint`、`api_key_env`（只写环境变量名，不写密钥）、`instructions`。统一输出 48 kHz 单声道 WAV；非 edge 后端用 ffmpeg 实现 `rate`/`pitch`；没有词边界的后端用 Whisper 词时间戳逐字对齐回填（实测 l07/l12 与 Edge 自带词边界的中位误差 0.04 s）。edge 的缓存 key 固定为 V1 的版本号，18 句已有配音全部命中、无需重合成。商用后端缺密钥或地址时明确报错，不会静默换后端。
- **ASR 增强**（`kepu/asr_check.py`、`kepu/cnnum.py`、`kepu/t2s_table.py`）：繁→简优先 `zhconv`，未安装时用内置约 1,600 字对照表；数字等价覆盖时刻（3:50 = 三点五十 = 3点50分，三点半 = 3:30）、量级（1.9万 = 一万九千）、百分数（30% = 百分之三十），“零点零零三”仍按小数；装了 `pypinyin` 时同音字可按无声调拼音相似度通过（方法记为 `pinyin`）；`word_times()` 提供逐字时间；`python -m kepu setup-asr` 检查模型，`--download` 才下载（`--mirror` 走 hf-mirror.com，`--model-dir`、`KEPU_ASR_MODEL_DIR`、`kepu.local.yaml asr_model_dir` 指定已有模型）。本机检查结果：模型就绪，没有下载任何东西。
- **导演前置**（`kepu/treatment.py`）：构建开始即检查 `01.5_treatment.md` 的 8 项必备内容，缺项退出码 9（`qa/treatment.json`）；agy 的文案 Lint 用同一套规则。ice-slippery 原本没有导演阐述，已交 agy（gemini-4-carbon-high，沙箱，583 s）按现有口播与分镜补写（`01.5_treatment.md`，9 节），如实记录了 s06h 的 0.3 s J-cut 与 l18 前 0.7 s 刻意静音。**需要用户过目。**
- **分镜草拟**（`kepu/storyboard_draft.py`，`python -m kepu storyboard-draft`）：读简报/风格、导演阐述、口播、事实表、时间轴与 kit 现有场景道具，规则化生成 `05_storyboard.draft.yaml`（不覆盖正式分镜）+ `qa/storyboard_draft.md`。在 ice-slippery 上自动得到的 14 镜结构与人工分镜基本一致：第一人称开场 → 标题卡（web）→ 数据道具 → 1850 讲堂宏观建立镜头（J-cut 进入）→ 法拉第人物 → 桌面文献 → 微观晶格 → 第一人称结尾 → 片尾卡（web）；道具全部 `place_on`，焦段取风格焦段带中值，叠层只写 `copy:` key 并列出需要 agy 写的 9 个 key。

### 最终构建（完整代码，不加 `--soft-gates`，exit 0，`episodes/ice-slippery/qa/phaseE_final_build.log`）
- 导演阐述门禁通过；ASR 用新代码对 18 句全部重听：18/18 通过、数字全部一致（10 句文字一致，8 句同音字经强制比对）；渲染全部命中缓存，整次构建 93 s；QA 22/22，指标与 Phase D 相同（见升级报告）。

测试：`tests/test_phaseE.py` 21 项（edge key 不变、无词边界后端的回填与语速、商用后端报错、繁简、11 组数字等价、逐字对齐插值、真实 Whisper 词时间、setup-asr、导演阐述检查与构建门禁、分镜草拟）；全量 **120 项通过**。补充（2026-12-04，装 pypinyin 后）：多音字按任一读音匹配、回听缓存含 pypinyin 版本，新增 5 项，全量 **125 项通过**；18 句相似度全部 ≥ 0.92。

## 收尾
全部五个阶段已完成并本地提交，升级报告见 [UPGRADE_V2_REPORT.md](UPGRADE_V2_REPORT.md)。
