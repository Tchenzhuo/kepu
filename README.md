# kepu — 可迁移的 3D 科普短片管线（阶段二 MVP）

设计依据：`../phase1_analysis/PHASE1_REPORT.md`（两部参考片的实测拆解）。

## 一条命令
```powershell
cd "E:\claude code\video\kepu"
python -m kepu build episodes/ice-slippery --quality preview --allow-draft   # 540p 动态分镜 (G4)
python -m kepu build episodes/ice-slippery --quality final   --allow-draft   # 1080p 成片
python -m kepu build episodes/ice-slippery --until style     --allow-draft   # 只出每镜头 1 张风格帧 (G3)
python -m kepu build episodes/ice-slippery --until style --allow-draft --only s01 --style-at 0.3,0.6,0.9   # 指定镜头内多个时刻
```
阶段：`lint → tts → asr → timeline → readcheck → style | probe → keepout → render → compose(→master) → qa`，
每步按内容哈希缓存；改了什么只重算什么，构建记录在 `qa/last_build_ledger.json`（每个产物 HIT/MISS）。

**文案规则：** 中文口播、事实表、导演阐述和屏显文案只由本机 agy 子代理撰写，见 [WRITER_POLICY.md](WRITER_POLICY.md)。
```powershell
python -m kepu draft  episodes/<slug>                              # agy 初稿：事实表 + 导演阐述 + 口播
python -m kepu polish episodes/<slug> --feedback "用户意见原文"     # agy 改稿：口播 + 屏显文字（默认 --sandbox）
```
构建开始时检查文案出处签名（`qa/provenance.json`）：不是 agy 写的或被改过字的文案文件会告警并记入 QA 报告，`--allow-manual-copy` 表示知情确认。

**V2 升级：** 方案原文 [UPGRADE_V2_SPEC.md](UPGRADE_V2_SPEC.md)，逐阶段实施状态 [UPGRADE_V2_STATUS.md](UPGRADE_V2_STATUS.md)。

**本机路径（V2）：** 代码里不写本机绝对路径。Blender 与 agy 按「环境变量 `KEPU_BLENDER` / `KEPU_AGY` > 仓库根目录的 `kepu.local.yaml`（不进 git）> PATH > 常见安装目录」查找，例如：
```yaml
# kepu.local.yaml
blender: 'D:\blender.exe'
```
叠层与 QA 图片用随仓字体 `library/fonts/`（Noto Sans SC / Noto Serif SC 的 OFL 子集，`tools/build_fonts.py` 生成），缺失时回退系统字体。

**门禁与退出码（Phase 1）：** 任一门禁失败即中止构建。`--soft-gates` 只用于开发：失败仅记录、不中止。
| 退出码 | 门禁 | 时机 |
|---|---|---|
| 2 | lint：词锚子串必须在所指台词里（不再静默回退到行首）；含数字的行必须有 `fact_refs`；估算/推断类事实，同镜头画面必须出现 ≈ 或“估算” | 渲染前 |
| 3 | asr：faster-whisper 回听每句配音，字符相似度 ≥ 0.92，数字按数值比对；文字不一致时做**强制比对**（同一段音频下“听到的”比“原稿”的对数概率高出不超过 9 即判为同音字差异，通过）；失败的句子自动放慢 4% 重配一次 | 渲染前 |
| 4 | readcheck：设计叠层的文字必须完整在屏 ≥ 中文字数/4.5 + 其他字符数/15 + 1.5 s（且 ≥ 1.8 s）；字幕、与正在念的台词同句的文字、`pass: true` 豁免；角标 credit、台标 logo、标题卡系列名只查不出界；片尾卡只查主标题。读不完时精简屏显文字（交 agy），不加无声停留 | 渲染前 |
| 5 | master：I = −14 ± 0.4 LUFS、TP ≤ −1.5 dBTP、LRA 2.5–6.5 LU（在 AAC 封装后的成片上测） | 合成后 |
| 6 | keepout（渲染前）+ 其余 QA：**字幕覆盖率 ≥ 85%**（首句口播到片尾卡，扣除章节呼吸与刻意静音，像素实测）、片长在目标区间（`00_brief.yaml` 的 `target_duration`，缺省为脚本估算 ±25%）、意外黑帧、同一音效 0.08 s 内重复、动作条、外挂字幕命名等 | 渲染前 / 合成后 |
| 7 | 无法检查（例如本机没有 Whisper 模型）——**不算通过** | — |
| 8 | collision（V2）：探针阶段逐帧 BVH 精确求交（网格先内缩 2 mm，贴合不算），道具两两之间、道具与支撑面（桌面/地面/舞台/桌子）之间；晶格分子按球体精确判定；`Shot.allow_intersect` 豁免设计上的嵌套；报告 `qa/collision.json`（物体对、帧、时间、穿入深度、修复建议） | 渲染前 |
| 9 | treatment（V2）：`01.5_treatment.md` 缺少必备部分（见“导演前置与分镜草拟”），报告 `qa/treatment.json` | 构建开始 |

## 做一期新题目 = 写 5 个文件
| 文件 | 内容 | 门禁 |
|---|---|---|
| `00_brief.yaml` | 标题、配音（Edge-TTS 声音/语速）、建模风格 `modeling_style`（+ 本集微调 `style_overrides`）、品牌 | — |
| `01_facts.yaml` | 每条论断 + 来源 + 类型（文献/计算/史实） | **G1** |
| `02_script.yaml` | 章节 → 行；一行 = 一条字幕 = 一段 TTS；空格代替逗号句号，`fact_refs` 绑定事实 | **G2** |
| `02b_onscreen.yaml` | 屏显文字（读数、要点卡、标签、印章、片尾卡），按 `<镜头>.<模板>` 编 key；agy 撰写，分镜用 `copy:` 引用；某条设为 `{}` 即删除该叠层 | **G2** |
| `05_storyboard.yaml` | 镜头：类型、场景、道具、运镜、动作、叠层（版式坐标 + `copy:` 引用）、音效；**时间全部锚定到台词**（`line:l07`、`word:l07:千分之三`） | **G3/G4** |

`00_approvals.yaml` 记录门禁状态；`--quality final` 在 G1–G4 未批准时拒绝运行（除非 `--allow-draft`）。

## 模块
| 模块 | 作用 |
|---|---|
| `schemas.py` | pydantic 数据契约（Brief/Facts/Script/Storyboard/Shot/Action/OverlayCue…）+ 镜头类型库枚举 |
| `tts.py` | Edge-TTS 逐行合成；裁掉首尾静音、压缩内部停顿、重映射词级时间戳 |
| `timeline.py` | 声音驱动排时：行时长 + 停顿规则（行 0.14 s / 意群 0.45 s / 章节呼吸）→ 镜头区间 |
| `timeexpr.py` | 把 `line:` / `word:` / `+0.6` 等符号时间解析成镜头内秒数 |
| `render3d.py` + `blender/kit.py` | 镜头 → Blender 5 无头渲染（EEVEE）；场景/道具/角色全部程序化、参数化；逐帧 Python 摆位（无关键帧，可断点续渲）；导出 3D 锚点的屏幕坐标 |
| `overlays.py` | HTML/CSS 排版模板（字幕、铭牌、人物标签、来源角标、要点卡、读数、标题、印章、片尾卡）+ 道具贴图（论文页、表盘、温度计刻度），Playwright 渲染 |
| `audio.py` | 人声总线（逐句响度对齐、80 Hz 高通、轻压缩、峰值控制）+ 采样配乐总线 + 自适应闪避（K 加权，深度 −10 ~ −13 dB，人声高于配乐约 10 dB）+ 纯配乐段压低 + 合成音效（短房间混响、4 kHz 以上 −6 dB）+ 整体慢速响度控制 |
| `music/` | `sampler.py`：CC0 采样播放，soxr 移调 ±4 半音、轮换不连播同一采样、长音颗粒拼接；建索引时用 YIN 实测音高，校正各库不一致的八度命名。`pluck.py`：Karplus-Strong 拨弦。`arrange.py`：按章节织体（suspense/curious/chamber/clear/warm）生成事件表，pad 不低于 MIDI 48，20–120 Hz 至少比中高频低 3 dB。`room.py`：卷积房间混响。乐器表在 `library/instruments.yaml`；采样放在代码目录外（`$KEPU_SAMPLES`，默认 `../kepu_assets/samples`） |
| `master.py` | 两遍线性 loudnorm（必要时先 4× 过采样预限幅，保证不退回动态模式）→ 192 kHz 限幅 → AAC → 在成片上用 ebur128 复测，TP > −1.5 时只重编音频，最多重试 3 次；先写 `.part.mp4` 再原子替换；拒收截断的 WAV |
| `readcheck.py` / `asr_check.py` + `cnnum.py` / `strips.py` | 阅读时长门禁 / TTS 回听与中文数字按值比对 / 0.2 s 关键动作条（`qa/strips/`）+ 意外黑帧检测 |
| `compose.py` | 合成编排：叠层/字幕/黑场全部换算成“整数帧锚点 + 秒偏移”，为每个镜头生成一个只含相对时间的合成任务和缓存 key；只渲染缺失的段（多进程并行），无损拼接，重新混音，输出 SRT |
| `segment.py` | 单镜头合成段：后期质感（bloom/暗角/POV 边缘虚化）、转场（黑场/叠化）、叠层与追踪引线、H.264 编码（胶片颗粒在编码时用 ffmpeg `noise` 加，种子固定）；缓存在 `episodes/<slug>/.cache/segments/`。外挂字幕命名为 `10_out/subtitles_zh.srt`，不与视频同名 |
| `qa.py` | 自动验收：规格、响度、静音、**从像素实测**字幕起点 vs 台词时间、叠层碰撞/安全区、亮度统计、视觉节拍、接触表 |

## 物理摆放与防穿模（V2）
- 道具字段 `place_on: desk|floor|ground|table|<别的道具>`：按修改器生效后的真实网格最低点贴到支撑面上（+`clearance`，默认 1 mm），并且每帧防扎地（`floor_clamp`：倾倒、下落后不会半截插进冰面/桌面）。`floor_z` 指定固定地面高度；`Action.floor_z` 从该动作开始生效。
- 构建到探针阶段即可检查：`python -m kepu build episodes/<slug> --until probe --allow-draft`（不渲染任何帧，约 30 s）。

## 宏观大景与四级景别（V2）
- 新镜头类型 `ESTAB_WIDE`（全景建立）/ `ENV_AERIAL`（航拍俯瞰）/ `ARCH_HALL`（大型室内）；`Shot.scale_tier: macro|medium|close|micro`（缺省按镜头类型推断）。镜头数 ≥ 6 时 QA 建议至少 1 个 macro 镜头（不阻塞，记在 `advisories`）。
- `blender/sets/` 子包 4 套大景，每套都有前景遮挡、中景主体、远景天际线和大气纵深：`winter_city_wide`（冬夜城市大道）、`grand_library_lab`（19 世纪讲堂/书库）、`nordic_ice_landscape`（冰湖远山）、`museum_diorama_hall`（展厅城市沙盘）。标准机位在原点附近朝 +y 看，主体在 y≈4–12。`python tools/set_board.py` 出 4 套对比图（`qa/macro_set_board.jpg`）。
- 世界环境 `set_params.world_mode: solid|gradient_horizon|nishita_sky|hdri`（HDRI 放 `library/hdri/`），景深雾 `fog_density / fog_color / fog_start / fog_end / fog_anisotropy`，远裁剪 `clip_end`。

## 建模风格（V2）
`library/modeling_styles/<id>/style.yaml`（机器读）+ `STYLE.md`（美术圣经）。一套风格同时决定 3D 造型、材质、灯光与大气、镜头后期、2D 排版和画质验收基线：
| 段 | 内容 | 谁来用 |
|---|---|---|
| `geometry` | 光滑/平直/加权法线着色、倒角倍率与段数、细分、角色范式（`wooden_peg` / `clay_figurine` / `architectural_scale_figure` / `stylized_lowpoly`）、低多边形、手工微凹痕 | Blender kit `StyleContext` |
| `material` | 粗糙度偏移与区间、饱和度/明度、调色板单色映射与染色、金属/次表面/自发光增益、微噪点凹凸、AO 缝隙做旧、整体质感（自然 / 白模 / 哑光纸 / 拉丝金属） | kit 材质后处理 |
| `lighting_atmosphere` | 世界环境模式、主/辅/轮廓光比例、主光/轮廓光颜色、曝光、体积雾 | kit |
| `camera_post` | 各景别推荐焦段（QA 建议项）、默认光圈、暗角/辉光/颗粒/色温、AgX 色调 | kit + compose |
| `typography_2d` | 标题/正文/强调/数字字体、强调色与印章色、卡片底色/圆角/质感、字幕字号 | overlays（CSS 变量，不再有写死的 `TOK`） |
| `qa_targets` | 全片亮度区间、单镜亮度上下限、相邻镜头亮度跳变、过曝比例、字幕对比度 | qa |

`dna_locked` 列出的键是风格 DNA，单集 `style_overrides` 改它会直接报错；其余是可调二级参数。kit 的做法是先照常搭场景和道具，再整体过一遍风格（几何修饰器、材质节点后处理、灯光比例），所以场景/道具 builder 不需要知道风格；微凹痕只向内收，不会制造新的接触，摆放和穿模门禁照常有效。3D 缓存 key 只含会改变像素的风格段：只改后期或验收参数不会重渲 3D。
```powershell
python -m kepu styles                                                            # 列出风格
python -m kepu build episodes/ice-slippery --style stylized_lowpoly_craft --until style --allow-draft   # 换风格试片
python -m kepu style-board episodes/ice-slippery                                 # 4 套风格对比图 qa/modeling_style_board.jpg
```
`--style` 换的是整套风格（本集微调只属于本集自己的风格，不带过去），试片的报告和视频写到 `episodes/<slug>/variants/<风格>/`，不会覆盖正片。

## 双引擎渲染与并发（V2）
- 镜头字段 `engine: auto|blender|web`。`auto`：标题卡、片尾卡、档案画面、地图、社交卡（以及带 `web:` 模板、没有 3D 道具的文献/数据镜头）走 **web 引擎**（`kepu/render_web.py`），其余走 Blender。web 模板是确定性的 HTML/Canvas 页面，暴露 `window.render(t)`，逐帧截图成与 Blender 相同格式的帧目录（`07_render/<质量>/<镜头>_<key>/f_00001.jpg`），合成环节两种引擎一视同仁；颜色与字体跟随建模风格。内置模板：`backdrop`（风格色渐变 + 漂浮光点，片尾/标题背景）、`doc_scan`（真实文献页推近 + 荧光笔扫过）。
- `--web-workers N`（默认 3，最多 6）：一个 web 镜头的帧分段交给 N 个浏览器进程并行；`--render-workers N`（默认 2）：Blender 镜头 N 个进程并行渲染。
- 锁：每期构建持有 `episodes/<slug>/.build.lock`（写入 PID），每个渲染目录持有 `<目录>.lock`；进程已退出的锁自动接管，正在运行的锁让第二个构建直接报错退出，不会互相覆盖。

## 画质与字幕可读（V2）
- QA 新增 `per_shot_luma_consistent`：除 `BLACKOUT` 外每个镜头平均 L* 在风格的单镜区间内（默认 ≥ 16，不许黑死），相邻镜头跳变 ≤ 22；统计时去掉黑场转场与 blackout 段。修正手段：Blender 侧 `set_params.exposure`（EV），合成侧 `post.exposure`（EV，线性光里轻微增减，不重渲 3D）。
- QA 新增 `subtitle_bg_contrast_ok`：在成片上取每条字幕的两个时刻，量字幕框内字形与描边之外的背景亮度（p90），字色对比度须 ≥ 风格的 `min_subtitle_contrast_ratio`（WCAG 4.5:1）。
- 字幕托底：合成时先在渲染帧上量每组字幕背后的亮度，只在不够对比度时加一条柔和的椭圆暗带（不透明度按需要算，0.05 一档，上限 0.7），随字幕淡入淡出；相邻字幕间隔 < 0.6 s 共用一条，避免一闪一闪。托底层不参与叠层碰撞、安全区与 keepout 检查。

## 真实文献页与版权台账（V2）
- 文献页（`panel` 道具的 `doc_page` 贴图）的文字同屏显文字一样由 agy 写在 `02b_onscreen.yaml`（如 `s07.doc_page`：journal / title / author / meta / abstract / highlight / source_id / license），分镜里只写 `image: {tex: doc_page, copy: s07.doc_page}`。模板按真实首页排版，摘要逐字来自开放许可的原文，引用句用荧光笔标出；没有任何灰条占位。
- `SOURCES.jsonl`（agy 维护）：每行 `{id, type, title, author, year, url, license, credit_line}`。片尾卡的 credits 一行在构建时由台账生成：配音 → 本片配乐实际用到的采样库 → 音效 → 画面 → 字体。QA `sources_credited`：`audio_report` 里每个采样库都要在台账里，文献页的 `source_id` 必须存在。
- 写台账与文献页：`python -m kepu draft episodes/<slug> --targets onscreen,sources`（检索量大时设 `KEPU_AGY_TIMEOUT_MIN=35`）。

## 剪辑语法与声音动态（V2）
- `Shot.audio_lead`（秒，±1.5）：默认切点在首句前 0.2 s（画先声后）；正值把切点往后挪，声音先进、画面后到（J-cut），负值往前挪。只移动画面切点，台词时间不变。
- `Line.hush_before`（秒，≤ 3）：该句前插入一段刻意静音，配乐在 0.25 s 内滑到 −36 dB 并保持，下一句（配一个和弦落点）把音乐带回来；字幕覆盖率统计扣除这段静音。
- 总混不再做二次慢速电平拉平；章节呼吸处配乐抬升 3 dB；QA 的 LRA 门禁改为 2.5–6.5 LU（响度 −14 ± 0.4 LUFS、TP ≤ −1.5 dBTP 不变）。
- 配乐：每章以本织体的解决和弦收尾并延音进入呼吸段（不再机械截断循环），节奏声部提前一拍停；`turn` 章节开头和静音后的那句各有一个重音落点。配乐按章节缓存（`.cache/music/`），改一章或改一个音效不会重渲其他章节的乐器。

## 配音后端与回听增强（V2）
- `00_brief.yaml` 的 `voice.provider`：`edge`（默认，免费，带词边界）/ `kokoro_local`（离线 Kokoro-82M，需 `pip install kokoro` 与模型）/ `gemini_tts` / `openai_compatible`（`voice.endpoint`、`voice.model`，密钥放在 `voice.api_key_env` 指定的环境变量里，不写进文件）。统一输出 48 kHz 单声道 WAV；没有词边界的后端用 Whisper 的词时间戳回填（逐字对齐到原稿，`words_from: whisper`），`word:` 锚点照常可用。edge 的缓存 key 与 V1 完全一致，已有配音不会重合成。
- ASR：繁→简先用 `zhconv`（若已安装），否则用内置约 1,600 字的对照表；数字按值比较，覆盖时刻（3:50 = 三点五十 = 3点50分，三点半 = 3:30）、量级（1.9万 = 一万九千）与百分数（30% = 百分之三十）；装了 `pypinyin`（可选，`requirements.txt` 里有，MIT）时，同音字可按无声调拼音相似度通过：两个字只要有一个读音相同就算一致（多音字如“露”lù/lòu 不会被冤枉），“少/多”“冻/分”这类真读错仍判失败；字符相似度不够、拼音够了的句子记为 `method: pinyin`。数字仍单独按值比较，同音字把数字听岔（如“零下”听成“淋下”）时由强制比对裁决。回听缓存的 key 含 pypinyin 版本，装上或卸载后会自动重听。
- `python -m kepu setup-asr`：检查回听模型是否可用；`--download` 才会下载（约 480 MB，`--mirror` 走 hf-mirror.com，`--model-dir` 指定目录；也可用 `KEPU_ASR_MODEL_DIR` 或 `kepu.local.yaml` 的 `asr_model_dir` 指向已有模型）。

## 导演前置与分镜草拟（V2）
- 构建前检查 `01.5_treatment.md`（导演阐述，agy 撰写）：3 套候选叙事结构、最终选型理由、6 步开场、量级换算表、反常识因果桥、逐镜尺度与构图理由、三层声效表、至少 2 处刻意静音 / J-L-cut 规划。缺任何一项构建以退出码 9 停止（`qa/treatment.json`）。
- `python -m kepu storyboard-draft episodes/<slug>`：按导演阐述、口播、事实表、时间轴、建模风格和 kit 现有的场景/道具，生成 `05_storyboard.draft.yaml`（不覆盖正式分镜）与说明 `qa/storyboard_draft.md`：台词分镜、镜头类型（标题/史实大景/人物/文献/数据/微观/第一人称/片尾）、至少 1 个宏观建立镜头并 J-cut 进入、道具一律 `place_on` 接地、焦段取风格焦段带中值、标题与片尾走 web 引擎、叠层只写 `copy:` key（文字仍交给 agy，说明里列出需要的 key）。

## 场景与道具词汇（`blender/kit.py`，可扩充）
场景 `dark_desk / night_street / stage / room / void_micro`；
道具 `peg_doll`（参数化木偶小人，可动手臂/头）`mascot_icecube`（吉祥物，眨眼/呼吸）`ice_block` `shoe` `panel`（任意贴图纸张/卡片）
`gauge`（表盘，`value` 驱动指针）`thermometer` `rink_disk` `lattice`（分子晶格，表层抖动）`glow_bar`（value≈0 时不渲染）`candle` `box` `empty`
`limb`（从某个动画物体上的点连到固定点的锥管，每帧跟随：POV 裤腿、伸向道具的手臂）`ice_patch`（带霜边的光滑冰面）。

动画规则：同一物体同一属性有多段动作时，**最晚开始的那段生效**；第一段开始前保持它的起始值（位置、旋转、缩放、数值、可见性一律如此）。

镜头字段 `keepout`：默认 `auto`，即本镜头的全部道具；也可以写 `none` 或物体名列表。渲染前，Blender 探针任务（只摆位、不出图，缓存在 `.cache/probe/`）每帧导出这些物体的屏幕包围框和锚点坐标，keepout 门禁检查读数、要点卡、标签、印章等设计叠层没有压到它们。有意压在物体上的叠层写 `allow_over: [物体名]`。名单不进渲染缓存 key，只改名单不会触发重渲。
叠层字段 `pass: true`：装饰或一闪而过的文字，不做阅读时长检查。镜头字段 `strips: [{at, dur}]`：额外指定要出动作条的时间窗。`05_storyboard.yaml` 顶层的 `music: {章节: 织体}` 为每章选择配乐织体。
新题材需要新物件时，在 `PROPS` 里加一个 builder 即可，故事板直接按名字调用。
