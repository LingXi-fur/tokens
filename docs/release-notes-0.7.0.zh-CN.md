# 0.7.0 候选说明（尚未发布）

用量记录散落在不同时区与日期，很难看清本地高频时段，也难判断今日截至此刻是否偏高。Pulse 将记录统一到报告时区后按星期与小时汇总，并提供同时点对比。

## 在源码目录试用

第一条命令生成合成演示，在浏览器打开 `pulse.html` 即可切换指标。后两条使用本机数据。

```sh
./run pulse --lang zh --demo --format html --output pulse.html
./run pulse --days 28 --source codex
./run pulse --format svg --output pulse.svg
```

## 哪些信息可见

终端、HTML 和 JSON 含具体时间和用量。SVG 隐藏绝对用量、日期和标识，仍能看出活跃天数和时段规律。分享前请检查。

## 如何比较

按报告时区统计带有效时间的记录。对过去 7 天中有记录的日期，分别算出截至当前时分的用量，再取中位数。仅有更晚记录的日期计 0，全天无记录则跳过。少于 3 天不比较。

## 已在 main 的变动

- tokens setup status/list（只读）
- tokens card / wrapped SVG 皮肤：classic|glass|titanium|ink
- budget 来源贡献与触顶预测
- compare --sort/--top
- dashboard 命令面板 Model Replay 跳转与币种切换
- 定价刷新锁
