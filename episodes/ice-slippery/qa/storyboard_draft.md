# 分镜草稿说明

风格：`tabletop_miniature_v2`（library/modeling_styles/tabletop_miniature_v2/STYLE.md）

导演阐述检查：通过

| 镜头 | 类型 | 景别 | 台词 | 理由 |
|---|---|---|---|---|
| s01 | POV_CLOSE | close | l01, l02 | 开场/结尾的第一人称近景（感官代入） |
| s02 | TITLE_CARD | medium | l03 | 片名句 → 标题卡（web 引擎） |
| s03 | PROP_METAPHOR | close | l04 | 道具隐喻（桌面微缩） |
| s04 | PROP_METAPHOR | close | l05 | 道具隐喻（桌面微缩） |
| s05 | DATA_PROP | close | l06, l07 | 数字/估算 → 表盘道具 + 读数 |
| s06 | PROP_METAPHOR | close | l08 | 道具隐喻（桌面微缩） |
| s07 | ARCH_HALL | macro | l09 | 宏观建立镜头（grand_library_lab，雾气纵深），J-cut：台词先于画面 0.3 s |
| s08 | CHAR_STAGE | medium | l10, l11 | 史实人物 → 舞台人偶 + 人物标签 |
| s09 | CHAR_STAGE | medium | l12 | 史实人物 → 舞台人偶 + 人物标签 |
| s10 | DOC_ON_DESK | close | l13 | 文献依据 → 桌面真实论文首页（SOURCES.jsonl） |
| s11 | MICRO_VIEW | micro | l14, l15 | 分子尺度 → 微观晶格 + 要点卡 |
| s12 | PROP_METAPHOR | close | l16 | 道具隐喻（桌面微缩） |
| s13 | POV_CLOSE | close | l17, l18 | 开场/结尾的第一人称近景（感官代入） |
| s14 | END_CARD | medium | — | 片尾卡（web 引擎；credits 由 SOURCES.jsonl 生成） |

需要 agy 写入 02b_onscreen.yaml 的屏显文字 key：

- `s02.title`
- `s05.dial_face`
- `s05.readout`
- `s08.person_label`
- `s09.person_label`
- `s10.doc_page`
- `s10.credit`
- `s11.keycard`
- `s14.endcard`
