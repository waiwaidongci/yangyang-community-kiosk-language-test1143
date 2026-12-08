# 公用自助终端的语言菜单布局的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`assign-language-menu` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-kiosk-language-layouts` | `edition`、`accepted` |
| 2 | `launch-language-layout` | `edition`、`epoch` |
| 3 | `bind-kiosk-renderer` | `generation` |
| 4 | `ingest-locale-smoke-result` | `recorded` |
| 5 | `bind-kiosk-renderer` | `generation` |
| 6 | `ingest-locale-smoke-result` | `recorded` |
| 7 | `assign-language-menu` | `selected`、`epoch` |
| 8 | `record-kiosk-outcome` | `recorded`、`item` |
| 9 | `read-feedback-summary` | 业务成功 |
| 10 | `assign-language-menu` | `selected`、`epoch` |
| 11 | `ingest-locale-smoke-result` | `recorded` |
| 12 | `assign-language-menu` | `selected` |
| 13 | `bind-kiosk-renderer` | HTTP 409 |
| 14 | `read-decision-receipt` | 业务成功 |
| 15 | `sample-outcomes` | 业务成功 |
