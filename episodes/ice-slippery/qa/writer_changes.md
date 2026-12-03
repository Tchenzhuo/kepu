# 文案变更摘要（agy · gemini-4-carbon-high）
时间：2026-12-03T21:25:31
改动的文件：02b_onscreen.yaml

**02b_onscreen.yaml**：新增 0，删除 0，改动 2
- 改动 s07.keycard：要点（概述，非原文） / 冰表面有一层"准液态层" 是冰滑的重要原因 / ['准液态层'] / 据 Rosenberg 2005 · Physics Today 综述 → （删除）
- 改动 s08.keycard：名词 / 准液态层 quasi-liquid layer / ['准液态层'] / 厚度以纳米计 随温度变化 · Slater & Michaelides 2019 → 表面预融 / 准液态层 · 厚度纳米级 / ['准液态层'] / 据 Slater & Michaelides 2019

### 02b_onscreen.yaml
```diff
--- a/02b_onscreen.yaml
+++ b/02b_onscreen.yaml
@@ -25,12 +25,7 @@
     role: 英国科学家 · 1791–1867
   s06.credit:
     text: 示意重建画面 · 非史料影像
-  s07.keycard:
-    kicker: 要点（概述，非原文）
-    text: 冰表面有一层"准液态层" 是冰滑的重要原因
-    hl:
-    - 准液态层
-    src: 据 Rosenberg 2005 · Physics Today 综述
+  s07.keycard: {}
   s07.credit:
     text: 论文版面为示意重排 · Rosenberg R., Physics Today 58(12), 2005
   s08.person_label:
@@ -40,11 +35,11 @@
     name: 冰晶格
     role: 排列整齐 · 基本不动
   s08.keycard:
-    kicker: 名词
-    text: 准液态层 quasi-liquid layer
+    kicker: 表面预融
+    text: 准液态层 · 厚度纳米级
     hl:
     - 准液态层
-    src: 厚度以纳米计 随温度变化 · Slater & Michaelides 2019
+    src: 据 Slater & Michaelides 2019
   s10.endcard:
     brand: 小知识工坊
     title: 冰 为什么这么滑？
```
