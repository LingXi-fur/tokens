# Tokens 看板苹果风视觉与交互规范

本文档定义 Tokens 离线 HTML 看板改版所遵循的全部视觉与交互数值标准。所有条款均以具体色值、像素值、对比度、时间常数或明确允许/禁止规则表述；实现阶段不得偏离表中数值。

---

## 目录

1. [起点参数与 Apple HIG 核对结论](#1-起点参数与-apple-hig-核对结论)
2. [颜色规范](#2-颜色规范)
3. [字体与数字排版规范](#3-字体与数字排版规范)
4. [间距、圆角与尺寸规范](#4-间距圆角与尺寸规范)
5. [材质规范（毛玻璃白名单与黑名单）](#5-材质规范毛玻璃白名单与黑名单)
6. [阴影规范](#6-阴影规范)
7. [动效与弹簧物理规范](#7-动效与弹簧物理规范)
8. ["不要"清单（含现状清点映射）](#8-不要清单含现状清点映射)

---

## 1. 起点参数与 Apple HIG 核对结论

对照 Apple Human Interface Guidelines（Color / Typography / Layout / Materials / Charts / Motion）及 `apple.com` 产品页参数，核对起点数字如下：

| 项目 | 起点值 | Apple HIG / apple.com 参考值 | 最终采用值 | 取舍依据（数值） |
| :--- | :--- | :--- | :--- | :--- |
| 浅色主色 | `#3291FF` | iOS `systemBlue`: `#007AFF`；macOS `systemBlue`: `#0088FF`；apple.com Web 蓝: `#0071E3` | `#0071E3` | `#3291FF` 在 `#FFFFFF` 上对比度 `3.17:1`，在 `#EFEFF4` 上 `2.76:1`，未达到 WCAG AA 正文 `4.5:1` 与控件 `3.0:1` 下限；`#007AFF` 在 `#FFFFFF` 上为 `4.02:1`，未达到 `4.5:1`；`#0071E3` 在 `#FFFFFF` 上为 `4.70:1`（满足 WCAG AA 正文及白字按钮标准），在 `#EFEFF4` 上为 `4.10:1`（满足控件 `3.0:1` 标准） |
| 深色主色 | 未指定 | iOS Dark `systemBlue`: `#0A84FF` | `#0A84FF` | 在 `#1C1C1E` 卡片上对比度 `4.66:1`，在 `#000000` 页面底色上 `5.76:1`，均满足 WCAG AA `≥ 4.5:1` |
| 浅色正文 | `#1D1D1F` | HIG `label`: `#000000`；apple.com 正文: `#1D1D1F` | `#1D1D1F` | 在 `#FFFFFF` 上对比度 `16.83:1`，在 `#EFEFF4` 上 `14.68:1`，同时避开纯黑 `#000000` 在高亮度 LCD 上的 `21:1` 极值反差 |
| 浅色背景交替 | `#FFFFFF` 与 `#EFEFF4` | iOS `systemGroupedBackground`: `#F2F2F7`（早期 iOS Grouped Gray: `#EFEFF4`）；`secondarySystemGroupedBackground`: `#FFFFFF` | 页面 `#EFEFF4`、卡片 `#FFFFFF` | `#EFEFF4` 与 `#FFFFFF` 相对亮度差为 `5.4%`（`#F2F2F7` 为 `4.2%`），在 sRGB 桌面显示器上无需 `1px` 边框即可区分卡片边界 |
| 控件高度三档 | `32 / 40 / 48 px` | macOS 标准控件 `28–32 px`；iOS 触控最小目标 `44 × 44 pt` | `32 / 40 / 48 px` | 桌面端紧凑/默认/强调三档分别为 `32 / 40 / 48 px`；窄屏（`< 640 px`）所有可点击控件最小触控高度提升至 `44 px` |
| 相邻玻璃控件间距 | `≥ 8 px` | HIG 8pt 基础网格（`8 / 16 / 24 / 32 pt`） | `≥ 8 px` | 与 `8 px` 栅格一致，防止相邻 `blur(20px)` 图层边缘光晕叠加 |
| 按压弹簧 | `ω = 16, ζ = 0.6` | HIG Spring 欠阻尼回弹 | `ω = 16, ζ = 0.60`（时长 `647 ms`，超调 `9.3%`） | 采用起点参数，转换为 21 点 CSS `linear()` 曲线 |
| 悬停弹簧 | X: `ω = 17, ζ = 0.42`；Y: `ω = 12, ζ = 0.34` | HIG 双轴非对称物理反馈 | X: `ω = 17, ζ = 0.42`（`870 ms`）；Y: `ω = 12, ζ = 0.34`（`1523 ms`） | 采用起点参数，仅用于独立浮层/玻璃控件悬停态；两轴频率比 `17:12`，超调分别为 `22.8%` 与 `30.6%` |

---

## 2. 颜色规范

### 2.1 页面与表面层级

浅色模式采用页面 `#EFEFF4` 与卡片 `#FFFFFF` 交替分层，不依赖外边框；深色模式对应 HIG Grouped 层级 `#000000` 与 `#1C1C1E` 交替。

| Token | 用途 | 浅色模式 | 深色模式 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--bg-page` | 页面最底层画布 | `#EFEFF4` | `#000000` | 仅使用纯色，禁止渐变与纹理 |
| `--bg-surface` | 一级卡片表面 | `#FFFFFF` | `#1C1C1E` | 与 `--bg-page` 交替形成边界 |
| `--bg-surface-alt` | 二级嵌套容器（分段底槽、进度条轨道） | `#EFEFF4` | `#2C2C2E` | 卡片内最多允许 1 层嵌套底槽 |
| `--bg-elevated` | 浮层/Popover/模态卡片 | `#FFFFFF` | `#2C2C2E` | 配合第 2 档阴影使用 |
| `--fill-control` | 分段控件选中滑块背景 | `#FFFFFF` | `#3A3A3C` | 配合第 1 档阴影使用 |

### 2.2 文字层级与对比度

所有正文与辅助文字在所在背景上必须满足对应 WCAG 2.1 对比度下限。

| Token | 用途 | 浅色模式 | 浅色对比度（白底 / 灰底） | 深色模式 | 深色对比度（`#1C1C1E` / `#000000`） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `--text-primary` | 标题、核心数值、正文 | `#1D1D1F` | `16.83:1` / `14.68:1` | `#F5F5F7` | `15.63:1` / `19.34:1` |
| `--text-secondary` | 副标题、说明文案、标签 | `#636366` | `5.99:1` / `5.22:1` | `#98989D` | `5.93:1` / `7.34:1` |
| `--text-tertiary` | 图表轴刻度、时间戳、占位符 | `#86868B` | `3.62:1` / `3.16:1` | `#6E6E73` | `3.36:1` / `4.14:1` |
| `--text-on-accent` | 主色按钮/标签上的文字 | `#FFFFFF` | `4.70:1`（基于 `#0071E3`） | `#FFFFFF` | `3.73:1`（大字/粗体 ≥ `14 px 600`） |

### 2.3 分隔线

| Token | 用途 | 浅色模式 | 深色模式 | 线宽 |
| :--- | :--- | :--- | :--- | :--- |
| `--separator` | 列表行内分隔线、表头底线 | `rgba(60, 60, 67, 0.16)` | `rgba(84, 84, 88, 0.60)` | `1px`（`@media (min-resolution: 2dppx)` 可取 `0.5px`） |
| `--separator-strong` | 输入框描边、聚焦态基线 | `rgba(60, 60, 67, 0.28)` | `rgba(84, 84, 88, 0.85)` | `1px` |

### 2.4 主色与语义状态色

全站仅定义 **1 个主色**，用于主操作、当前选中项与第一主力数据系列。

| Token | 语义 | 浅色模式 | 浅色白底对比度 | 深色模式 | 深色 `#1C1C1E` 对比度 | 使用场景限制 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `--accent` | 唯一主色 | `#0071E3` | `4.70:1` | `#0A84FF` | `4.66:1` | 链接、主按钮、首屏趋势线、Top 1 工具条 |
| `--accent-tint` | 主色 10%/16% 透明填充 | `rgba(0, 113, 227, 0.10)` | — | `rgba(10, 132, 255, 0.16)` | — | 仅用于键盘聚焦环或选中行底色 |
| `--status-success` | 达标 / 下降（费用节约） | `#1D7E36` | `5.05:1` | `#30D158` | `8.42:1` | 仅用于状态圆点与同比文字 |
| `--status-warning` | 接近预算阈值（`≥ 80%`） | `#B25000` | `5.20:1` | `#FF9F0A` | `8.28:1` | 仅用于预算/额度预警 |
| `--status-error` | 超支（`≥ 100%`）/ 错误 | `#D70015` | `5.38:1` | `#FF453A` | `4.99:1` | 仅用于错误提示与超支警示 |

### 2.5 图表配色与排序规则

1. **单卡单强调色规则（首屏及总览卡强制）**：同一张卡片内最多出现 **1 种有彩色**（`--accent`）。首屏“按工具用量条”仅第 1 名使用 `--accent`，第 2 名起依次使用中性灰阶：
   - 浅色：`#0071E3`（第 1）→ `#8E8E93`（第 2）→ `#AEAEB2`（第 3）→ `#C7C7CC`（第 4 及“其他”）
   - 深色：`#0A84FF`（第 1）→ `#8E8E93`（第 2）→ `#636366`（第 3）→ `#48484A`（第 4 及“其他”）
2. **多系列分析图上限**：当且仅当图表必须同时区分多个模型或渠道序列（如多模型堆叠柱状图）时，允许使用最多 **4 种有彩色 + 1 种“其他”中性灰（总系列上限 5 项）**，超过 4 个系列必须合并为“其他”。
3. **固定色序（强制按当期数值降序分配，禁止按名称哈希随机着色）**：

| 排序位次 | 浅色色值 | 深色色值 | 说明 |
| :--- | :--- | :--- | :--- |
| 第 1 名（最大） | `#0071E3` | `#0A84FF` | 主色蓝 |
| 第 2 名 | `#5856D6` | `#5E5CE6` | HIG `systemIndigo` |
| 第 3 名 | `#32ADE6` | `#64D2FF` | HIG `systemCyan` |
| 第 4 名 | `#AF52DE` | `#BF5AF2` | HIG `systemPurple` |
| 第 5 项（其他合并） | `#C7C7CC` | `#48484A` | HIG `systemGray3`（浅）/ `systemGray4`（深） |

---

## 3. 字体与数字排版规范

### 3.1 字体栈

```css
--font-sans: -apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", "PingFang SC", "Hiragino Sans GB", "Helvetica Neue", "Microsoft YaHei", sans-serif;
--font-display: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "PingFang SC", "Hiragino Sans GB", "Helvetica Neue", sans-serif;
```

- **强制规则**：全站所有页面文本与数值仅使用 `--font-sans` 与 `--font-display`。
- **禁止规则**：禁止在 CSS 中定义或引用 `monospace`、`ui-monospace`、`"SF Mono"`、`Menlo`、`Consolas`、`JetBrains Mono`。

### 3.2 字号、字重与行高阶梯

全站仅允许使用以下 **6 个字号档位** 和 **4 个字重**（`400 / 500 / 600 / 700`），最小字号不低于 `12px`。

| 档位 | 用途 | 字体族 | 字号（桌面 / 窄屏 `< 640px`） | 字重 | 行高 | 字距 (`letter-spacing`) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `Hero Number` | 首屏核心花费大数字 | `--font-display` | `44px` / `36px` | `700` | `1.08`（`48px` / `40px`） | `-0.03em` |
| `Page Title` | 页面顶栏标题 | `--font-display` | `28px` / `24px` | `700` | `1.15`（`32px` / `28px`） | `-0.02em` |
| `Section Title` | 卡片主标题 | `--font-sans` | `17px` / `17px` | `600` | `1.30`（`22px`） | `-0.01em` |
| `Body` | 常规列表项、工具名、控件文字 | `--font-sans` | `15px` / `15px` | `400` / `500` | `1.45`（`22px`） | `0` |
| `Footnote` | 副指标、分段控件文字、次要说明 | `--font-sans` | `13px` / `13px` | `400` / `500` | `1.40`（`18px`） | `0` |
| `Caption` | 图表 X/Y 轴刻度、时间标签 | `--font-sans` | `12px` / `12px` | `400` | `1.35`（`16px`） | `0` |

### 3.3 数字排版规则

所有金额、Token 数量、百分比、日期、表格数字单元格必须应用等宽比例数字特性，确保纵向小数点与位数严格对齐，同时保留无衬线字形：

```css
.num {
  font-family: var(--font-sans);
  font-variant-numeric: tabular-nums;
  font-feature-settings: "tnum" 1;
}
```

- 金额保留 `2` 位小数（如 `$18.42`、`$412.80`），货币符号字号为数字本体的 `0.62em` 并向上对齐基线或与数字同号；不得混用等宽字体。
- 百分比保留 `0` 或 `1` 位小数（如 `48%`、`+12.4%`）。

---

## 4. 间距、圆角与尺寸规范

### 4.1 4/8 栅格系统

- 所有元素内边距、图标与文字间距必须为 `4px` 的整数倍（`4 / 8 / 12 / 16 / 20 / 24 / 32 / 40 / 48 px`）。
- 所有卡片与区块级间距必须为 `8px` 的整数倍（`16 / 24 / 32 px`）。

### 4.2 页面布局与卡片尺寸

| 参数 | 桌面端（`≥ 640px`） | 窄屏（`< 640px`，含 `390px`） |
| :--- | :--- | :--- |
| 内容区最大宽度 (`max-width`) | `980px` | `100%` |
| 页面左右内边距 | `24px` | `16px` |
| 页面上下内边距 | 上 `24px`，下 `48px` | 上 `16px`，下 `32px` |
| 卡片内边距 (`padding`) | `24px` | `20px` |
| 相邻卡片间距 (`gap`) | `16px` | `16px` |
| 大区块垂直间距 | `24px` | `20px` |
| 首屏双列栅格 | `repeat(2, minmax(0, 1fr))`，`gap: 16px` | 单列 `1fr`，`gap: 16px` |
| 卡片内最大主元素数 | `1` 个主区块（标题 + 单一数据视图） | `1` 个主区块 |

### 4.3 圆角档位

全站仅允许以下 **5 个圆角数值**：

| 档位 | 圆角值 | 适用元素 |
| :--- | :--- | :--- |
| `--radius-card` | `20px` | 页面主卡片、模态窗容器 |
| `--radius-control` | `12px` | 分段控件外框、Popover 面板、输入框 |
| `--radius-thumb` | `10px` | 分段控件内部滑块、标准按钮（满足内圆角 = 外圆角 `12px` - 内边距 `2px`） |
| `--radius-bar` | `4px` | 水平用量条、柱状图顶部圆角 |
| `--radius-pill` | `9999px` | 开关轨道、圆形图标按钮、单个状态点 |

### 4.4 控件高度三档与间距

| 档位 | 高度 | 水平内边距 | 字号 | 适用控件 |
| :--- | :--- | :--- | :--- | :--- |
| 紧凑档 (`--ctrl-sm`) | `32px` | `12px` | `13px` (`500`) | 分段控件选项、表格内操作按钮、主题切换图标按钮（`32 × 32 px`） |
| 标准档 (`--ctrl-md`) | `40px` | `16px` | `15px` (`500`) | 分段控件外框（`40px` = 内部 `32px` 选项 + 上下各 `4px` 留白，或 `36px`/`40px` 外框配 `32px` 滑块）、次要操作按钮、输入框 |
| 强调档 (`--ctrl-lg`) | `48px` | `20px` | `15px` (`600`) | 模态框主提交按钮、页面级主 CTA |

- **相邻玻璃控件间距**：任意两个使用毛玻璃材质的独立按钮或胶囊之间，`gap ≥ 8px`。
- **窄屏触控下限**：`@media (max-width: 639px)` 下，交互按钮与分段选项可点击高度 `≥ 40px`（`min-height: 40px`，主操作 `48px`），横向不出现滚动条（`document.documentElement.scrollWidth <= window.innerWidth`）。

---

## 5. 材质规范（毛玻璃白名单与黑名单）

### 5.1 毛玻璃精确参数

```css
/* 浅色毛玻璃 */
.glass-surface {
  background: rgba(255, 255, 255, 0.72);
  backdrop-filter: blur(20px) saturate(180%);
  -webkit-backdrop-filter: blur(20px) saturate(180%);
  border: 1px solid rgba(255, 255, 255, 0.45);
}

/* 深色毛玻璃 */
:root[data-theme="dark"] .glass-surface {
  background: rgba(28, 28, 30, 0.72);
  backdrop-filter: blur(20px) saturate(180%);
  -webkit-backdrop-filter: blur(20px) saturate(180%);
  border: 1px solid rgba(255, 255, 255, 0.12);
}
```

- 模糊半径固定为 `20px`，饱和度增强固定为 `180%`，背景不透明度固定为 `0.72`。
- 若浏览器不支持 `backdrop-filter`，通过 `@supports not (backdrop-filter: blur(20px))` 回退为不透明 `--bg-elevated`。
- 相邻两个 `.glass-surface` 控件之间间距必须 `≥ 8px`。

### 5.2 允许使用位置（白名单，共 3 类）

1. 吸顶顶栏（`position: sticky; top: 0;`），高度 `56px`–`64px`，仅当下方内容可滚动穿过时启用。
2. 浮出菜单 / Popover（如设置菜单、图表悬浮提示框）。
3. 模态框顶部固定标题栏（当模态框内部列表滚动时）。

### 5.3 绝对禁止使用位置（黑名单）

1. 页面画布背景（`body`）——必须为不透明 `--bg-page`。
2. 所有常规数据卡片（花费卡、用量条卡、趋势图卡、表格卡）——必须为不透明 `--bg-surface`。
3. 卡片内嵌子区块（KPI 块、列表行、进度条轨道）——必须为不透明 `--bg-surface-alt` 或透明。
4. 表格表头与单元格——必须为不透明 `--bg-surface`。
5. 图表 SVG 绘图区——必须为透明直透所在纯色卡片，禁止叠加模糊层。

---

## 6. 阴影规范

全站上限 **2 档阴影**。常规内容卡片在浅色与深色模式下均固定为 `box-shadow: none`（仅靠 `--bg-page` 与 `--bg-surface` 色差区分）。

| 档位 | Token | 浅色模式 `box-shadow` | 深色模式 `box-shadow` | 唯一允许用途 |
| :--- | :--- | :--- | :--- | :--- |
| 第 0 档（默认） | `none` | `none` | `none` | 所有常规页面卡片、数据块、输入框 |
| 第 1 档（控件抬起） | `--shadow-1` | `0 1px 3px rgba(0, 0, 0, 0.08), 0 1px 1px rgba(0, 0, 0, 0.04)` | `0 1px 3px rgba(0, 0, 0, 0.36), 0 0 0 0.5px rgba(255, 255, 255, 0.08)` | 分段控件选中滑块、开关圆形拨钮、次级悬浮按钮 |
| 第 2 档（浮层） | `--shadow-2` | `0 12px 32px rgba(0, 0, 0, 0.12), 0 2px 6px rgba(0, 0, 0, 0.06)` | `0 16px 40px rgba(0, 0, 0, 0.56), 0 0 0 0.5px rgba(255, 255, 255, 0.10)` | Popover 菜单、模态框、图表 Tooltip |

---

## 7. 动效与弹簧物理规范

### 7.1 单组件单动作原则

每个组件只允许绑定 **1 种动作**，禁止同一组件叠加位移、放大、发光、边框变色等多重动效：

| 组件 | 唯一允许动作 | 变更属性 | 禁止动作 |
| :--- | :--- | :--- | :--- |
| 常规数据卡片 | **无** | 无 | 禁止 hover 抬起、禁止边框发光、禁止入场弹跳 |
| 标准按钮 / 图标按钮 | 按下缩放（`scale(0.97)`） | `transform` | 禁止位移上浮、禁止阴影扩散 |
| 独立毛玻璃浮层按钮 | 双轴悬停缩放（`scaleX(1.03) scaleY(1.02)`） | `--hx` / `--hy` 驱动 `transform`（X、Y 独立曲线） | 禁止旋转、禁止颜色渐变循环 |
| 分段控件 | 白色滑块水平滑动到目标项 | `transform: translateX(...)` | 禁止文字缩放、禁止背景闪烁 |
| 开关 (`Switch`) | 圆形拨钮水平滑向另一端 | `transform: translateX(...)` | 禁止轨道尺寸变化 |
| 趋势图切换数据 | 折线/柱形高度过渡 | `transform` / SVG path 插值（`240ms`） | 禁止逐柱延迟交错弹跳 |

### 7.2 弹簧物理参数与 CSS `linear()` 精确定义

以下 `linear()` 曲线由二阶阻尼谐振方程 $x(t) = 1 - e^{-\zeta\omega t}\left(\cos(\omega_d t) + \frac{\zeta\omega}{\omega_d}\sin(\omega_d t)\right)$ 在包络衰减至 $0.002$（$T = \ln(500)/(\zeta\omega)$）时等距采样生成：

```css
:root {
  /* 1. 按压弹簧：ω = 16, ζ = 0.60, 时长 647ms, 超调 9.3% */
  --spring-press-duration: 647ms;
  --spring-press-ease: linear(
    0, 0.1078, 0.34, 0.5937, 0.8093, 0.9624, 1.052, 1.09, 1.093,
    1.076, 1.052, 1.029, 1.011, 0.9993, 0.9931, 0.9911, 0.9917,
    0.9937, 0.996, 0.998, 1
  );

  /* 2. 悬停弹簧 X 轴：ω = 17, ζ = 0.42, 时长 870ms, 超调 22.8% */
  --spring-hover-x-duration: 870ms;
  --spring-hover-x-ease: linear(
    0, 0.1562, 0.4918, 0.8379, 1.091, 1.215, 1.228, 1.169, 1.086,
    1.012, 0.9641, 0.946, 0.9507, 0.9677, 0.9871, 1.002, 1.011,
    1.013, 1.01, 1.006, 1.002, 0.9985, 0.9971, 0.9972, 1
  );

  /* 3. 悬停弹簧 Y 轴：ω = 12, ζ = 0.34, 时长 1523ms, 超调 30.6% */
  --spring-hover-y-duration: 1523ms;
  --spring-hover-y-ease: linear(
    0, 0.2346, 0.7045, 1.112, 1.306, 1.29, 1.155, 1.008, 0.9168,
    0.8983, 0.9312, 0.9805, 1.018, 1.033, 1.027, 1.012, 0.998,
    0.9904, 0.9899, 0.994, 0.999, 1.002, 1.003, 1.002, 1
  );

  /* 4. 分段控件滑块弹簧：ω = 20, ζ = 0.82, 时长 379ms, 超调 1.1% */
  --spring-seg-duration: 379ms;
  --spring-seg-ease: linear(
    0, 0.0865, 0.2661, 0.4611, 0.6333, 0.7687, 0.8663, 0.9317,
    0.9722, 0.9951, 1.006, 1.011, 1.011, 1.009, 1.007, 1.005, 1
  );

  /* 5. 开关弹簧：ω = 22, ζ = 0.78, 时长 362ms, 超调 2.0% */
  --spring-switch-duration: 362ms;
  --spring-switch-ease: linear(
    0, 0.0954, 0.292, 0.5021, 0.6828, 0.8194, 0.9128, 0.9705,
    1.002, 1.016, 1.02, 1.018, 1.014, 1.01, 1.007, 1.004, 1
  );
}
```

### 7.3 双轴不同频悬停弹簧的 CSS 实现方式

由于单条 `transform` 属性无法对 `scaleX` 与 `scaleY` 分别指定不同持续时间与 `linear()` 曲线，必须使用 CSS Houdini `@property` 拆分为两个独立数值属性（Chromium 85+ / Safari 15.4+ 原生支持），或在嵌套两层容器上分别过渡 `transform: scaleX(...)` 与 `transform: scaleY(...)`：

```css
@property --hx { syntax: "<number>"; inherits: false; initial-value: 1; }
@property --hy { syntax: "<number>"; inherits: false; initial-value: 1; }

.glass-btn {
  transform: scale(var(--hx), var(--hy));
  transition:
    --hx var(--spring-hover-x-duration) var(--spring-hover-x-ease),
    --hy var(--spring-hover-y-duration) var(--spring-hover-y-ease);
}
.glass-btn:hover {
  --hx: 1.03;
  --hy: 1.02;
}
```

### 7.4 无障碍降级（`prefers-reduced-motion`）与合成层约束

```css
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}
```

- 仅允许对 `transform`、`opacity` 及注册的 `@property` 变换因子施加过渡；禁止对 `width`、`height`、`top`、`left`、`margin`、`padding`、`box-shadow`、`backdrop-filter` 做连续过渡。

---

## 8. "不要"清单（含现状清点映射）

以下 **15 条规则为硬性禁止项**，结合对现有看板（`src/tokens_cli/dashboard_assets/template.html`、`dashboard.css`）的逐项清点制定：

| 编号 | 禁止项 | 现有看板对应位置（现状清点） | 替代规则（明确数值/布尔） |
| :--- | :--- | :--- | :--- |
| 1 | **不要霓虹光晕与发光阴影** | `.signal-orb`（`0 0 14px`）、`.probe-orb`（`0 0 18px`）、`.status-pulse .led`（`box-shadow: 0 0 0 5px` 脉冲）、`.ring` 成就光环（`0 0 26px`）、`.signal-hot`（`drop-shadow`） | 全部移除；仅允许第 6 节定义的 2 档黑色半透明阴影 |
| 2 | **不要彩色渐变背景与极光雾** | `body::before` 极光三色 `radial-gradient`（`--aurora-a/b/c`）、`.logo` 蓝紫渐变、`--ring` 渐变描边、`dashboard.css` 中 38 处 `linear/radial/conic-gradient` | 页面底色固定纯色 `#EFEFF4`（深色 `#000000`），卡片固定纯色 `#FFFFFF`（深色 `#1C1C1E`） |
| 3 | **不要网格线、虚线参考线与准星装饰** | 趋势图水平虚线网格、蓝色虚线均值线（`μ 827万`）、柱底空心蓝圈 `○`、时间探针准星图标 | 趋势图最多保留 `0` 条垂直网格线与 `≤ 3` 条 `1px solid var(--separator)` 水平基线；移除所有均值虚线与装饰圆点 |
| 4 | **不要等宽字体的技术读数** | `dashboard.css` 中 42 处 `monospace` / `--font-mono`（如 `.signal-pop-head`、`.trail-k`、`.cal-day`、印章与编号读数） | 全站 `0` 处 `monospace`；数字统一使用 `--font-sans` + `font-variant-numeric: tabular-nums` |
| 5 | **不要装饰条纹与标题彩色竖条** | 卡片标题左侧 `::before` 彩虹渐变竖条、`repeating-linear-gradient` 纹理（6 处）、护照斜纹、收据锯齿底边 | 标题纯文本左对齐，无左侧装饰条，无任何斜纹/锯齿背景 |
| 6 | **不要在一张卡里放多个强调色** | 统计范围模型筛选区 8 种彩色圆点、每期 Token 堆叠柱 10 种高亮色、顶部工具栏 5 种彩色状态 LED | 首屏单卡最多 `1` 种有彩色（`--accent`）；专项多系列图上限 `4` 色 + `1` 灰 |
| 7 | **不要为装饰而加的边框** | `.card` 的 `1px solid var(--border)` + 内部 `.kpi` 边框 + 费用卡内嵌套双层边框 + 10 个模型图例边框胶囊 | 卡片 `border: none`，依靠 `#EFEFF4` / `#FFFFFF` 底色分层；图例纯文本 + `8px` 色点，无外框 |
| 8 | **不要解释性小字堆叠** | 费用账本卡片内连续 6 段灰色免责小字 + 6 枚口径状态胶囊、统计范围下方 2 行锚点说明、页头 3 行来源说明 | 卡片主视图说明文案上限 `1` 行（`13px`，`--text-secondary`）；口径与免责条款收进点击展开的二级弹窗或页脚 |
| 9 | **不要全大写加宽英文字眉与中英双语硬拼** | `BRIEF · 今日简报`、`DATE RANGE · 统计日期`、`THE TOKEN ALMANAC · LOCAL MEMORY`、`费用账本 · Cost Ledger`、`WORK MODE ATLAS` 等 20 处宽字距全大写标签 | 所有标题使用单一语言（随语言开关切换），禁用 `text-transform: uppercase` + `letter-spacing > 0.02em` 的装饰字眉 |
| 10 | **不要非数据功能的彩蛋与游戏化玩具** | 顶部可点击 `Tk` 彩蛋 Logo（`aria-label="点我有惊喜"`）、`#comet-canvas` 彗星粒子画布、`#rocket` 火箭返顶按钮、`#ach-confetti` 撒花按钮、Token 护照、Token 收据、3000+ 阶梯成就中心、Token 年鉴时间胶囊 | 首屏与核心工作流中全部移除；数据导出仅保留标准 CSV / JSON 按钮 |
| 11 | **不要脉冲闪烁与无交互触发的环境动画** | `@keyframes statusBeat`（2.4s 无限循环）、`aurora`、`hue`、`goldpulse`、`achCenterGlow`、`#motion-select` 环境动效强度下拉框 | 禁止 `animation-iteration-count: infinite`；移除“动效 · 自动”下拉菜单，直接遵守系统 `prefers-reduced-motion` |
| 12 | **不要悬浮遮挡正文的 HUD 浮窗与 Signal Dock** | 右下角 `#hud` 浮窗（实测遮挡费用卡“添加额度”按钮）、吸顶栏右侧 `#signal-dock` 信号坞及状态球 | 移除常驻悬浮 HUD 与 Signal Dock；今日用量直接呈现在首屏主卡片 |
| 13 | **不要超过 3 个控件的顶栏与超过 5 项的横向导航条** | 顶部 `head-tools` 塞入 9 个状态条/按钮、吸顶 `section-dock` 横排 15 个分区按钮（390px 窄屏被截断且圆点压扁） | 顶栏控件上限 `3` 个（时间分段控件、明暗切换、设置入口）；首屏无多行胶囊工具栏 |
| 14 | **不要非标准 Unicode 几何符号替代图标** | `◫ 按住对比`、`⇄ 比较两个时段`、`▲ 查看峰值剖面`、`◇ 导出 MD`、`⤓ 导出 CSV`、`✦ 生成 Token 护照`、`▤ 打印`、`🚀`、`🏆`、`📅` | 纯文字按钮优先；确需图标时仅用 `16px × 16px` 单色 `1.5px` 描边 SVG，禁止混用 Emoji 与杂项 Unicode 符号 |
| 15 | **不要卡片内多套无对齐的字号和按钮风格** | 混用 `8px / 8.5px / 9px / 9.5px / 10px / 10.5px / 11px / 11.5px / 12.5px` 等 15+ 个零碎字号 | 严格收敛至第 3.2 节的 6 档字号（`12 / 13 / 15 / 17 / 28 / 44 px`） |
