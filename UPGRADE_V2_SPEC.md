# 任务指令：kepu 视频制作 Pipeline 全面架构升级（V2 全模块方案）

> 用户于 2026-12-03 下达的原文，原样存档。实施状态见 `UPGRADE_V2_STATUS.md`。

你是 `kepu` 仓库（`https://github.com/Tchenzhuo/kepu`）的主控工程架构师，负责对整条视频制作管线进行系统性重构与升级。

## 0. 全局不可违背红线（执行前必读）

1. **文案与导演案专责隔离（不可破坏）**：
   - 凡涉及 `01_facts.yaml`、`01.5_treatment.md`、`02_script.yaml` 的事实检索、初次撰写与任何文案修改，**一律必须通过 `agy` 子代理（固定 `--model gemini-4-carbon-high --effort high`）执行**，严禁主控 AI 直接手写或静默修改口播文案。
2. **保留 `kepu` 已有核心工程优势**：
   - 必须保留并延续现有的：整数帧时间轴（`kepu/timeline.py`）、3 级内容哈希增量缓存（TTS / AST 依赖闭包 3D 渲染 / 逐镜 H.264 无损拼接）、`01_facts.yaml` 外键绑定校验、Blender 独立 `probe` 缓存、以及 `kepu/master.py` 的 RIFF 截断校验 + 2-pass 线性 `loudnorm` + 4× 过采样 `192 kHz` 限幅器 + AAC 复测重试机制。
3. **直接按本指令给出的技术方案落地**：
   - 文中引用的开源参考链接（主要来自 `https://github.com/lemomo-ai/lemo-opuscar`）仅作设计溯源记录，具体数据结构、算法规则、参数阈值均已内联在下方模块中，请直接按方案编码实现，无需再盲目爬取参考仓库。
4. **分阶段提交与回归验证**：
   - 严格按下方 **Phase A → B → C → D → E** 顺序推进；每完成一个 Phase 必须补齐自动化单测并在 `episodes/ice-slippery` 上执行回归构建验证，确保全量测试绿灯后再进入下一 Phase。

---

## 模块一：紧急止血 —— 修复隐蔽 Bug、节奏塌方与硬编码阻塞（Phase A）

### 1.1 修复 `Line.say` 静默丢失 Bug & 合并 `agy` 进主 CLI
- **现状问题**：`tools/agy_scriptwriter.py`、`kepu/tts.py:110`、`kepu/asr_check.py:81` 都读写 `Line.say`，但 `kepu/schemas.py` 的 `Line` 模型未声明 `say` 字段，Pydantic v2 静默丢弃所有 `say` 读音。
- **修改方案**：
  1. 在 `kepu/schemas.py` 的 `Line` 模型中新增：
     - `say: Optional[str] = None`（TTS 汉字读法，解决数字/符号/英文误读）
     - `rate: Optional[str] = None`、`pitch: Optional[str] = None`（单句级语速/音高情绪覆盖）
     - `hush_before: float = 0.0`（该句前的戏剧静音抽空时长，秒）
  2. 在 `kepu/cli.py` 中新增子命令 `draft` 与 `polish`，直接封装调用 `tools/agy_scriptwriter.py`；默认开启 `--sandbox` 安全隔离标志（仅在用户显式传 `--no-sandbox` 时关闭，降低联网检索时的间接 Prompt Injection 风险）。
  3. 在 `kepu build` 启动时校验 `.cache/writer_provenance.json`：若检测到 `01_facts.yaml` / `02_script.yaml` 存在未经 `agy` 签名的漂移改动且未传 `--allow-manual-copy`，输出告警并记录至 QA 报告。

### 1.2 修复 `readcheck` 机械执法引发的节奏塌方（字幕覆盖率从 56.2% 救回 ≥ 85%）
- **设计参考**：`https://github.com/lemomo-ai/lemo-opuscar/blob/main/core/render/readcheck.mjs`（装饰/小字角标标 `pass: true` 豁免）与 `https://github.com/lemomo-ai/lemo-opuscar/blob/main/DIRECTOR.md` §7（读不完时优先精简屏显文字，严禁拉长无声空镜）。
- **修改方案**：
  1. 修改 `kepu/readcheck.py`：
     - 将 `credit`、`logo` 加入默认豁免或改为“仅检查不裁切出界，不强检全读时长”；
     - 对 `endcard` 的 `refs` / `credits` 细字列豁免时长计算（只检主标题 `brand`/`title`），避免片尾被迫死撑 8.8 秒。
  2. 在 `kepu/qa.py` 中：
     - 把 `subtitle_coverage_ge_85pct`（计算范围：首句口播至片尾前有效叙事区间，剔除片尾卡与刻意静音区）**正式纳入 `checks` 强门禁**；
     - 移除写死的 `duration_30_75s` 和 `shots_6_10` 限制，改为在 `00_brief.yaml` 新增 `target_duration: [min_s, max_s]`（默认按 `Script` 预估时长自动浮动 ±25%），彻底解除 1 分钟短片枷锁以支持 5–15 分钟长片。
  3. 清理 `episodes/ice-slippery/05_storyboard.yaml` 中为强过旧 `readcheck` 而硬塞的无声死等 `min_dur`（如 `s04`、`s07`、`s10`），让口播节奏恢复紧凑（片尾压回 `3.5–4.5s`）。

### 1.3 彻底消除本机绝对路径硬编码（跨平台可移植）
- 替换 `kepu/render3d.py:16`（`D:\blender.exe`）、`tools/agy_scriptwriter.py:47`（`C:\Users\Lenovo\...`）、`kepu/overlays.py:19` / `kepu/qa.py:101` / `kepu/cli.py:98`（`C:/Windows/Fonts/`）：
  - 改为 `环境变量（KEPU_BLENDER / KEPU_AGY） > shutil.which() > 常见安装目录探测`；
  - 新增随仓字体目录 `library/fonts/`（打包开源中文字体如思源黑体/思源宋体子集，参考 `https://github.com/lemomo-ai/lemo-opuscar/tree/main/core/fonts`），`overlays.py` 与 `qa.py` 优先加载随仓字体并自动回退系统字体。

---

## 模块二：3D 防穿模与物理接触引擎（Anti-Clipping & Contact Gate，Phase B）

### 2.1 先彻底修复 `kepu/blender/kit.py` 现有父子脱节与自穿模 Bug
1. 修复 `peg_doll()`（`kit.py:456-517`）：将 `shirt`、`scarf` 全部挂载到 `parent(o, root)`（确保角色平移/倒地时服饰不悬空脱节），并将手臂旋转枢轴对齐肩关节外侧防穿胸；
2. 修复 `rink_disk()`（`kit.py:669-674`）：将 `.rim` torus 挂载到主冰盘节点；
3. 修复 `lattice()`（`kit.py:677-731`）：限制 `free_layers` 瞬时振幅上限（总位移半径 + 分子半径严格小于晶格半间距 `0.48 * a`），并在每帧 updater 中增加近邻球体斥力夹逼，杜绝水分子球互相穿透。

### 2.2 构建期物理接地与接触约束 API（从源头消除手工算坐标导致的穿模）
在 `kepu/schemas.py` 的 `Prop` 与 `kepu/blender/kit.py` 中新增声明式摆放与防穿地机制：
1. **自动接地 / 表面吸附（`place_on` & `ground_snap`）**：
   - `Prop` 新增可选字段 `place_on: Optional[str] = None`（如 `desk`、`table`、`rink`、`block`、`gstand`）与 `clearance: float = 0.001`（接触微间隙，单位米）。
   - 在 `kit.py` 构建完对象并应用初始 `rot` / `scale` 后，自动计算其世界坐标真实网格最低点 `min_z`（基于 `depsgraph` 评估后的修改器网格顶点，而非未应用 `bevel`/`scale` 的原始原点），自动平移 `obj.location.z += (support_max_z + clearance) - obj_min_z`。
2. **动态旋转防扎地（`floor_clamp`）**：
   - `Prop` 与 `Action` 支持 `floor_z: Optional[float]`（或继承 `place_on` 支撑面顶高）：在逐帧 `apply_actions(t)` 之后，若刚体发生倾倒旋转（如 `s05` 滑冰小人摔倒 `[0, 82, 20]`），自动将 `min_z < floor_z` 的负穿透量抬升回 `floor_z`，彻底消灭“倒地半截扎进冰面/桌面”的穿模！

### 2.3 渲染前 3D 几何穿模硬门禁（`probe` 阶段逐帧 `BVHTree` 精确碰撞检测）
- **核心原理**：把穿模检查并入已经存在的超快零渲染 `probe` 阶段（`kepu/render3d.py` + `kit.py`），**在真正花时间渲染任何一帧之前直接阻断穿模**！
- **实现细节**：
  1. 在 `kit.py` 的 `PROBE` 循环中（按每 3 帧或全帧抽样，动作区间内全帧）：
     - 对所有标记为刚体的道具网格及场景支撑面（如 `desk`、`table`、`ground`、`rink`）使用 `mathutils.bvhtree.BVHTree.FromObject(obj, depsgraph)` 构建世界空间 BVH；
     - 两两做 AABB 粗筛后执行 `bvh_a.overlap(bvh_b)` 精确三角面求交；
     - 跳过同一 `root` 层级下的子组件、显式在 `Shot.allow_intersect` 中豁免的合法嵌套（如 `ice_block` 内部 `glow`、液体表面薄膜 `film`、附着于脚踝的 `limb` 裤腿）；
     - 忽略小于 `2 mm` 的表面贴合容差（先将网格沿法线内缩 `shrink = 0.002 m` 再求交，避免合法贴地接触误报！）。
  2. 将穿模报告写入 `probe.json`（含 `clips: [{frame, t, obj_a, obj_b, overlap_faces, min_z_penetration_mm}]`）。
  3. 在 `kepu/cli.py` 的 `probe` 阶段新增强制门禁 **`collision`（穿模门禁）**：存在未豁免穿模时直接阻断构建（写入 `qa/collision.json`，非零退出码），并打印具体物体对、帧号、时间点与建议修复坐标。
  4. 用此门禁扫描并修复 `episodes/ice-slippery` 中所有现存穿模（`s04` 表盘与底座、`s05` 小人与冰盘/围巾、`s06` 法拉第手臂与桌/冰块、`s08` 晶格分子互穿、`s01/s09` 鞋底与冰面）。

---

## 模块三：宏观大场景体系与四级景别尺度（Macro Establishing Scenes，Phase B–C）

### 3.1 建立“宏 → 中 → 近 → 微”四级空间景别语法
- **现状问题**：当前只有微缩桌面/单面墙/黑幕布 5 个狭小布景，缺乏确立世界观与空间纵深感的大景镜头。
- **修改方案**：
  1. 在 `kepu/schemas.py` 的 `SHOT_TYPES` 中新增宏观景别类型：`ESTAB_WIDE`（全景建立镜头）、`ENV_AERIAL`（航拍/高空俯瞰大景）、`ARCH_HALL`（大型室内建筑空间），并给 `Shot` 新增语义字段 `scale_tier: Literal["macro", "medium", "close", "micro"]`。
  2. 在 `kepu/blender/kit.py`（拆分为 `kepu/blender/sets/` 子包，保持 `kit_signature` AST 依赖哈希兼容！）新增至少 **4 套可参数化复用的大场景布景器**，每套必须严格具备 **前景遮挡框（Foreground Framing）+ 中景主体区（Midground Stage）+ 远景地平线/天际线（Background Horizon）+ 大气纵深（Depth Fog / Volumetric Haze）**：
     - `set_winter_city_wide`（冬夜城市大道大景）：多车道沥青反光冰面 + 两侧人行道护栏 + 纵深阵列路灯（带柔和体积光锥）+ 两排多高度程序化建筑剪影与暖色随机窗格发光矩阵 + 远处高楼天际线 + 飘雪前景与深度雾；
     - `set_grand_library_lab`（19 世纪皇家学会/百年科学殿堂大景）：高挑拱窗（倾斜丁达尔体积光束）+ 多层环绕木质书架与梯子 + 远景柱廊 + 前景实验器械散景剪影 + 中央木质演示讲台（供法拉第等历史实验从大景推至中景无缝衔接）；
     - `set_nordic_ice_landscape`（户外冰湖与远山自然大景）：程序化置换雪岸地形 + 广阔裂纹反光冰湖 + 远景连绵雪山轮廓 + 物理大气渐变天空（`ShaderNodeTexSky` Nishita / 暮色渐变）+ 低空寒雾；
     - `set_museum_diorama_hall`（现代科学展厅/建筑沙盘大景）：超大尺度展台网格地坪 + 顶部线性轨道射灯阵列 + 远景展墙层次 + 适合宏观数据/城市/工程类科普的航拍推拉镜头。
  3. **世界环境光照与空气透视升级**：
     - 升级 `setup_render()`：支持加载 `library/hdri/` 下的 CC0 HDRI 环境贴图（或程序化 Nishita Sky / 垂直梯度地平线着色器），提供真实金属/冰面环境反射，取代单色纯黑 `Background`；
     - 为大场景提供可控的 **景深大气雾**（EEVEE `Volume Scatter` 限制范围或 Mist 深度混合），确保远景自然退入氛围色，突出中景主体。
  4. **景别节奏 QA 规则**：在 `kepu/qa.py` 中新增非阻塞/可配置检查：成片 ≥ 6 个镜头时，必须至少包含 1 个 `macro`（大场景建立镜头），避免全片憋在桌面特写里；并要求 `episodes/ice-slippery` 增加至少 1 个开场或历史段落的大场景建立镜头（如冬夜城市街道大景切入 `s01` 脚步，或皇家学会演讲厅大景推进至 `s06` 法拉第实验台）。

---

## 模块四：建模风格模块（Modeling Style Module，Phase C）

### 4.1 架构设计：3D 造型 + 材质着色 + 大场景氛围 + 光学 + 2D 排版 五位一体
- **设计参考**：`https://github.com/lemomo-ai/lemo-opuscar/blob/main/MY-STYLES.md`（三层分离：不可改风格 DNA / 可调二级参数 / 单集微调）与 `https://github.com/lemomo-ai/lemo-opuscar/blob/main/styles/visual-investigation/STYLE.md`（11 节结构化视觉规范）。
- **目录与模块结构**：
  - 新增核心解析与注入模块：`kepu/modeling_style.py`
  - 新增风格资产目录：`library/modeling_styles/<style_id>/`
    - `style.yaml`：机器可读的完整风格规格（供 Blender `kit.py`、Playwright `overlays.py`、`compose.py`、`qa.py` 消费）
    - `STYLE.md`：人类与分镜/导演 Agent 可读的美术圣经（造型原则、景别比例、禁忌清单、材质触感）
- **`style.yaml` 强制 Schema（5 大维度 + 锁死红线 `dna_locked`）**：
  1. **`geometry`（建模几何语言）**：
     - `shading_mode`: `smooth | flat | weighted_normal`（光滑圆润 vs 低多边形硬边切面）
     - `bevel_multiplier`: 倒角系数（如 `1.4` 黏土圆润 / `0.3` 工业精工 / `0.0` 折纸锐边）
     - `bevel_segments`: 倒角段数（`1` 倒斜角 / `4–6` 圆角）
     - `subdiv_level`: 曲面细分级别（`0 | 1 | 2`）
     - `character_archetype`: 角色造型范式（`wooden_peg | clay_figurine | architectural_scale_figure | stylized_lowpoly`）
     - `micro_deform`: 手工微形变/纸艺折痕强度（如黏土手捏感 `0.003` vs 工业零形变 `0.0`）
  2. **`material`（PBR 材质与表面着色配方）**：
     - `roughness_bias` / `roughness_range`: 整体粗糙度基调（哑光纸艺 / 温润微缩 / 高光精密仪器）
     - `surface_imperfection`: 程序化微噪点凹凸强度、边缘磨损 AO 混合系数（`ShaderNodeAmbientOcclusion` 驱动棱角高光/做旧）、SSS 次表面散射倍率
     - `palette`: `bg_deep / surface_primary / surface_secondary / accent_warm / accent_cool / ink_light / ink_muted`
  3. **`lighting_atmosphere`（光照、HDRI 与大场景氛围）**：
     - `world_mode`: `solid | gradient_horizon | nishita_sky | hdri`
     - `key_fill_rim_ratio`、色温（Kelvin/RGB）、`exposure`、`volumetric_fog_density`、`fog_color`、`fog_start_end`
  4. **`camera_post`（镜头光学与后期质感）**：
     - 推荐焦段带（大景 `20–28mm` / 中景 `35–50mm` / 特写 `75–105mm`）、默认 `fstop`、暗角 `vignette`、辉光 `bloom`、胶片颗粒 `film_grain`、色调曲线
  5. **`typography_2d`（彻底解耦 `overlays.py` 的硬编码 `TOK`）**：
     - 字体家族（标题/正文/数字等宽）、字幕底栏样式（含柔和暗化渐变托底防白底撞字）、卡片边框/圆角/毛玻璃或纸面质感、强调色与红章色。
  6. **`qa_targets`（风格级画质验收基线）**：
     - `luma_mean_range`、`per_shot_luma_min_max`（跨镜曝光一致性区间）、`clip_frac_max`、`min_subtitle_contrast_ratio`（WCAG 对比度底线）。

### 4.2 在 `kit.py` & `overlays.py` 中实现 `StyleContext` 无缝注入
- `kit.py` 中 `prim()`、`bevel()`、`mat()`、`peg_doll()`、`set_*()` 全部通过 `StyleContext` 应用当前风格的几何修饰器、材质程序化节点后处理（自动接入微噪点粗糙度变化与 AO 边缘层次）及环境大气；
- `render3d.py` 将完整解析后的 `modeling_style` 哈希纳入 `shot_job` 缓存键，确保切换风格自动失效旧帧、未变镜头继续命中缓存；
- `overlays.py` 彻底移除顶部硬编码 `TOK`，从 `modeling_style.typography_2d` 动态生成 CSS 变量。

### 4.3 首批内置 4 套高辨识度、可一键切换的建模风格包
1. `tabletop_miniature_v2`（精雕桌面微缩纪录片风 — 升级现有 `dark_tabletop_v1`：柔和倒角 + 核桃木/黄铜/微瑕黏土质感 + 暖实光冷轮廓 + 书房/冬夜大景）；
2. `architectural_diorama`（博物馆建筑沙盘/白模椴木剖面风 — 极简精准体块、柔和天光漫射、细微卡纸与椴木肌理、适合大尺度城市/工程/空间机制讲解）；
3. `stylized_lowpoly_craft`（硬边低多边形/纸艺折纸风 — `shade_flat` + 锐利折痕 + 哑光纸纹 + 氛围渐变天空，**兼具高美学辨识度与极快渲染速度**）；
4. `technical_cutaway_lab`（精密科学仪器/工程剖视风 — 拉丝金属 + 亚克力半透外壳 + 荧光剖面高亮 + 深蓝实验台，适合微观/机械/物理原理）。
- CLI 支持 `python -m kepu build episodes/<slug> --style <style_id>` 一键覆写试片，并输出多风格对比图板（Style Board）。

---

## 模块五：双引擎混合渲染路由与并发加速（突破长片算力瓶颈，Phase D）

### 5.1 镜头级双渲染引擎路由（`engine: blender | web`）
- **设计参考**：`https://github.com/lemomo-ai/lemo-opuscar/blob/main/core/render/video.mjs`（Playwright 多 worker 并发逐帧 `window.render(t)` → JPEG `image2pipe` 直喂 FFmpeg 无损拼接 + `<out>.lock` 防踩踏锁）。
- **修改方案**：
  1. 在 `kepu/schemas.py` 的 `Shot` 新增 `engine: Literal["auto", "blender", "web"] = "auto"`：
     - `auto` 默认策略：纯 2D/信息图/文献页/数据图表/标题卡/片尾卡（`TITLE_CARD`, `END_CARD`, `DOC_ON_DESK` 纯文献版, `DATA_PROP` 2D 图表版, `ARCHIVE_FRAME`, `MAP_PLATE`, `SOCIAL_CARD`）自动路由至轻量级 **`web` 渲染引擎（`kepu/render_web.py`）**；需要真实 3D 光影/物理微缩/角色表演/大场景推拉的镜头路由至 **`blender` 引擎**。
  2. 新增 `kepu/render_web.py`：
     - 驱动 Playwright/Chromium 渲染支持 HTML5 Canvas 2D / SVG / Three.js 的确定性逐帧动画模板（暴露 `window.render(t)`，共享同一份 `modeling_style.typography_2d` 样式与 `04_timeline.json` 整数帧时间轴）；
     - 支持 `--workers 3..6` 并发分段抓帧并接入现有 `.cache/render/` 内容哈希缓存体系（输出与 `render3d.py` 相同格式的帧目录或直接生成 `segment.py` 可消费的段视频），单镜头渲染速度提升 **5×–20×**。
  3. **Blender 多进程并发 + 进程锁**：
     - 修改 `kepu/cli.py`：Blender 镜头渲染不再单进程串行，支持 `--render-workers N`（默认 `2`，按显存/CPU 自适应）并行渲染不同镜头，并加入 `<out>.lock` PID 锁防止同一剧集多任务踩踏写入。

---

## 模块六：视听高级感升级 —— 真实素材、曝光统一、字幕可读、音乐动态与多后端 TTS/ASR（Phase D–E）

### 6.1 视觉真实感与画质硬门禁补全
1. **淘汰 46 行灰色方块假论文，建立真实素材与版权台账**：
   - 升级 `overlays.py` 的 `x_doc_page` / 新增真实档案模板：支持直接嵌入真实开源/公版 PDF 渲染页或真实论文排版截图（含真实摘要段、公式、图表与高亮荧光笔扫描动画），禁止使用随机灰条占位符；
   - 新增剧集级版权台账 `SOURCES.jsonl`（每条记录 `{id, type, title, author, year, url, license, credit_line}`），渲染结束后**自动汇总 `SOURCES.jsonl` + `audio_report.json` 中的真实 CC0 采样器署名（如 VSCO 2 CE）动态生成片尾 `endcard.credits`**，彻底消除片尾写死旧文案的问题。
2. **跨镜曝光一致性 & 字幕可读性门禁（解决 `s10` 黑死 `L*=5.1`、`s07` 过曝 `52.5`、`s08` 白字撞白球）**：
   - 在 `kepu/overlays.py` 字幕模板下方增加自适应柔和底部渐变暗化托底（gradient scrim，仅在字幕出现时随字幕淡入淡出，不影响无字幕画面）；
   - 在 `kepu/qa.py` 新增两项强制检查：
     - `per_shot_luma_consistent`：除显式 `BLACKOUT` 镜头外，单镜 `luma_mean` 不得低于 `16`（消灭黑死）且相邻镜头 `luma_mean` 跳变不得超过 `22 L*`（可在 `segment.py` 中提供可选的温和跨镜曝光微调补偿）；
     - `subtitle_bg_contrast_ok`：在字幕实际出现帧上采样字幕边界盒背景亮度，确保白字与底层背景对比度 ≥ `4.5:1`。

### 6.2 导演剪辑语法 & 释放音乐动态呼吸感
- **设计参考**：`https://github.com/lemomo-ai/lemo-opuscar/blob/main/DIRECTOR.md` §4, §8–9（J/L-cut 交叠、刻意静音、三层声效）与 `https://github.com/lemomo-ai/lemo-opuscar/blob/main/core/render/mux.sh`（自然响度与音乐层次）。
- **修改方案**：
  1. `kepu/timeline.py` & `schemas.py`：
     - `Shot` 新增 `audio_lead: float = 0.0`（正值 = 声先画后 J-cut，负值 = 画先声后 L-cut），取代单一死板的全局 `VISUAL_LEAD = 0.20s`；
     - 支持 `Line.hush_before`：在该句开讲前将 BGM 平滑淡出至 `-36 dB` 保持 `0.5–1.0s` 戏剧静音，再由重磅句或音效打破沉默。
  2. `kepu/audio.py` & `kepu/qa.py`（解除过度压缩，恢复纪录片动态呼吸）：
     - 撤销 `audio.py:445` 对整条总混的二次 `leveler(±2.5 dB)`（它把音乐与人声的层次压扁了）；
     - 将 `BREATH_SWELL_DB` 从 `0.5 dB` 提升至 `2.5–3.5 dB`，让章节转换呼吸感真正可听；
     - 将 `qa.py:233` 的 `lra_le_3` 调整为更符合优质纪录片听感的 `lra_in_2_to_6.5`（同时保持 `-14.0 ± 0.4 LUFS` 与 `TP ≤ -1.5 dBTP` 严格不放松）；
     - 给 `kepu/music/arrange.py` 增加**章节级事件/音频缓存**（长片改单个 SFX 不必重渲全片乐器），并支持从 `04_timeline.json` 读取高潮反转点/章节起止点安排真实乐句收尾与重音落点（不再机械截断循环）。

### 6.3 多后端 TTS 抽象 + 真正跑通增强版 ASR 回听门禁
- **设计参考**：`https://github.com/lemomo-ai/lemo-opuscar/blob/main/core/tts/asr_check.py`（中英日韩自动识别、尾部幻觉过滤、多义中文数字对齐、离线/镜像下载指引）与 `https://github.com/lemomo-ai/lemo-opuscar/blob/main/core/tts/tts_zh.py`（离线 TTS 支持）。
- **修改方案**：
  1. 在 `kepu/tts.py` 抽象 `TTSProvider` 接口，解除 `Voice.provider: Literal["edge"]` 单点锁死：
     - 保留 `edge`（默认零成本）；
     - 新增可插拔适配器框架支持 `kokoro_local`（离线确定性）、`gemini_tts` / `openai_compatible`（高情感商用配音），统一输出 `48 kHz mono WAV + 词级时间戳`，并应用 `Line.rate` / `Line.pitch` 覆盖。
  2. 升级 `kepu/asr_check.py` 并**彻底跑通真实校验（严禁长期靠 `--soft-gates` 跳过）**：
     - 补全初始化引导工具 `python -m kepu setup-asr`（支持 `HF_ENDPOINT=https://hf-mirror.com` 镜像或 `--model-dir` 本地路径拉取 `faster-whisper small`）；
     - 移植尾部幻觉过滤：丢弃 `s.no_speech_prob > 0.5 and s.start > tail` 的尾部静音复读段；
     - 用完整简繁归一化（`zhconv` 或扩展映射表，取代当前 110 字手写 `T2S`），并补齐中文多义数字（时间 `3:50 / 三点五十`、量级 `1.9万 / 一万九千`、百分比 `30% / 百分之三十`）的等价比对；
     - 在无自带词时间戳的 TTS 后端上，复用 Whisper 输出的 `word_timestamps` 反写给 `04_timeline.json` 驱动词级卡点。

---

## 模块七：导演前置与分镜草拟工作流闭环（Phase E）

1. **强制导演前置校验**：`kepu build` 检查 `01.5_treatment.md` 是否存在且通过必备章节校验（3 套叙事候选 + 选型理由 + 6 步开场 + 量级换算表 + 反常识因果桥 + 逐镜尺度/构图理由 + 三层声效表 + 至少 2 处刻意静音/J-L-cut 规划）。
2. **新增分镜自动草拟工具（`python -m kepu storyboard-draft episodes/<slug>`）**：
   - 读取 `00_brief.yaml`（含选定的 `modeling_style`）、`01.5_treatment.md`、`02_script.yaml`、`04_timeline.json` 以及当前 `library/modeling_styles/<style_id>/STYLE.md` + 可用 `SETS`/`PROPS` 目录，自动生成符合 `schemas.py`（自带 `place_on` 物理接地、`scale_tier` 宏中近微配比、`engine` 双引擎路由建议、合理 `camera` 焦段与 `overlays` 安全坐标）的 `05_storyboard.yaml` 初稿，将人工 287 行手工算三维坐标变为“审阅与微调”。

---

## 验收与交付标准（必须全部达成后方可汇报完成）

请按 Phase A → E 顺序实施，最终以 `episodes/ice-slippery` 为基线验证集，**不加 `--soft-gates`** 完整跑通 `python -m kepu build episodes/ice-slippery --quality final --allow-draft`，并交付以下实证：
1. **自动化测试全绿**：覆盖 `Line.say` 保留、`readcheck` 豁免与覆盖率、`BVHTree` 穿模检测（含构造正反例测试）、`place_on` / `floor_clamp` 接地、4 套 `modeling_style` 解析与切换、`render_web` 渲染管道、增强版 `asr_check` 边界用例、`audio_lead` J/L-cut 与 `hush_before`。
2. **基线成片硬指标全部达标**：
   - `asr` 门禁真实跑通（`nocheck` 消失，所有台词相似度 ≥ 0.92 且数字 100% 精准）；
   - `collision` 3D 穿模门禁 **0 穿模**（`qa/collision.json` 为空）；
   - `keepout` 2D 防遮挡 **0 碰撞**；
   - `subtitle_coverage` 从 `56.2%` 恢复至 **≥ 85%**，且字幕背景对比度达标（`s08` 清晰可读）；
   - 包含至少 **1 个宏观大场景建立镜头**（前景-中景-远景 + 大气纵深）；
   - 跨镜亮度无断崖（无黑死 `L* < 16` 镜头）；
   - `s07` 假灰条论文替换为真实文献版面，片尾自动汇聚真实 `SOURCES.jsonl` 与 VSCO 2 CE 署名；
   - 响度 `-14.0 ± 0.4 LUFS`，`TP ≤ -1.5 dBTP`，`LRA` 处于自然纪录片动态范围 `2.5–6.5 LU`；
   - 额外输出一张使用 `--style` 切换生成的 **4 套建模风格对比图板**（`qa/modeling_style_board.jpg`），直观证明建模风格模块生效。
3. **最终输出一份简明升级报告**：列出改动文件清单、新旧关键指标对比表（渲染耗时、字幕覆盖率、穿模数、ASR 状态、LRA、跨镜 L* 范围）及遗留事项。
