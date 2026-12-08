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

## 按语言复核候选布局

新库按上表走到第 10 步后，可对某一语言复核候选布局：

| 字段 | 含义 |
| --- | --- |
| `scope`、`locale`、`at` | 复核的终端集合、语言与证据截止时间 |
| `epoch` | 复核的发布代际，默认当前代际 |
| `candidate` | 要复核的候选布局，默认该语言下曝光最多的非基线布局 |
| `min_sample` | 单站判定回跳所需的最少已标注样本，默认沿用发布设置 |
| `review` | 复核标识，默认由终端集合、语言与代际推导 |

`review-language-layout` 的结果是**一次确认的结论**，写入后不可改写：

- `stations` / `station_evidence`：逐站的开机菜单 `boot_menu`、菜单分布 `menus`、
  曝光数、待回报数、各标签计数与逐条回报证据。
- `loopback_evidence`：逐条回跳证据，含站点、回执、回报与接收时间。
- `boot_menus`：各站点复核时最后一次开机菜单。
- `conclusion`：`stop_locale`（停整个语言）、`stop_station`（只停个别站点）、
  `continue`（维持候选）、`insufficient_evidence`（样本不足，先按常规菜单）。
- `conclusion_detail` / `final_conclusion`：停投站点、保留站点、可用站点、
  总样本与阈值。

结论规则：同一语言只有一个站点在达到 `min_sample` 后回跳占三分之一以上时，
`stop_station`，只让该站点回常规菜单，其余站点继续候选；两个及以上站点如此时
`stop_locale`；没有站点达到回跳阈值时 `continue`；证据不足时
`insufficient_evidence`。任一站点出现不可读回报，结论为 `stop_locale`，且在该回报
入账时立即按常规菜单投递，不需要等待复核。

复核结论按终端集合、语言与发布代际唯一。相同标识或同语言的新标识重试都读取同一份
结论，`reused` 为 `true`，不会新增第二份结论；结论生成之后才补录的普通反馈不回写
结论，也不改变已生效的判定。切到新代际后复核重新开始。`read-locale-review` 按复核
标识读取同一份结论。

以「阿语菜单换版后，kiosk-04 九十次开机只有三次回报，三次都回跳」为例：
`review-language-layout` 在同一语言、同一代际下给出 `conclusion=stop_station`、
`stop_stations=["kiosk-04"]`、`kept_stations` 含其余正常站点，`boot_menus` 让运营
看到各站仍开的是候选菜单。随后 `assign-language-menu` 只让 kiosk-04 回旧菜单，
其余站点继续候选；若复核发现两个及以上站点回跳，则改为 `stop_locale`。
