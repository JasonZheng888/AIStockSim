<h1 align="center">AIStockSim</h1>

<p align="center"><strong>Windows 桌面的 A 股与港股模拟交易工具，内置透明盯盘、缠论策略和 AI 工作台</strong></p>

<p align="center">
  <a href="https://github.com/JasonZheng888/AIStockSim/releases/latest/download/StockTradingSim.exe"><strong>下载 Windows 版</strong></a> ·
  <a href="docs/usage.md">使用指南</a> ·
  <a href="CHANGELOG.md">版本记录</a>
</p>

## 透明盯盘

![AIStockSim 原生透明盯盘浮窗，展示上证指数和小米集团的行情](docs/images/transparent-watch.png)

<sub>4.1.0 透明盯盘实拍。示例开启名称列并调高字号和不透明度，浮窗放大置于演示背景。</sub>

上班时把透明浮窗放在桌面一角，手头的工作照常做，摸鱼盯盘时瞄一眼就能看到自选股的现价和涨跌幅。浮窗支持置顶、拖动和快捷键显隐，还能调整透明度、字体和显示项目。

个股满足急拉条件时，行情行内会亮起小圆点。鼠标悬停可查看涨速与放量，右键可以回看当天的提醒。

## 模拟交易工作台

在同一界面看行情、下模拟委托、查看持仓和成交记录。新账户内置 **50 万元模拟资金**，自选示例是上证指数（000001）和小米集团（01810）。

![AIStockSim 4.1.0 行情交易主界面，显示上证指数、小米集团和空白模拟账本](docs/images/main-window.png)

<sub>4.1.0 新账户实拍，使用两只默认示例的公开行情。</sub>

支持 A 股和港股的限价模拟委托，可查看委托状态和持仓成本。模拟交易按 A 股 T+1、港股 T+0 分别计算可卖股份。

## 内置缠论策略

缠论的长处是把复杂的价格波动拆成有层次的走势结构。用分型、笔和中枢梳理趋势与盘整，再通过背驰和回试寻找买卖点。一次判断从哪里开始、怎样确认、什么情况下失效，都可以回到具体的 K 线去复盘。

AIStockSim 将这套方法整合进策略观察和历史回测。策略参考《缠中说禅：教你炒股票》。软件使用已收盘的日线或 5、30、60 分钟 K 线跟踪笔和中枢，支持三买、二三买和一二三买模式。

- **观察信号**。查看每只股票的结构依据、确认时点和失效价，知道信号已经成立还是仍在等待。
- **回测验证**。选择历史区间，设置资金、费用和委托规则，对照月度收益与回撤，并逐笔检查信号何时确认、委托何时成交。

[缠论模型说明](docs/chan-model.md) · [回测验证说明](docs/backtest-validation.md)

缠论模块仍在完善。欢迎在 [GitHub Issues](https://github.com/JasonZheng888/AIStockSim/issues) 分享你遇到的走势和改进建议。附上标的、周期和时间点，方便我们复现讨论。

## AI 工作台与接入

在软件里按需配置 **OpenAI 兼容接口**和模型，用于行情分析、策略对话与模拟交易复盘。

- **分析和预审**。从多个角色视角生成报告与风险提示，在执行前查看 AI 提出的模拟指令。AI 工作台默认关闭自动执行。
- **接入外部助手**。Codex 等工具可通过本地 JSON 文件桥读取行情、模拟账户和策略上下文，并提交模拟指令。

[查看 AI 配置与本地文件桥](docs/usage.md#ai-工作台和本地文件桥)

## 交易复盘与本地数据

- **复盘模拟交易**。沿着账户曲线看累计收益和最大回撤，用逐笔成交和交易质量记录回查操作。也可以按操作者查看已实现盈亏和胜率。
- **管理行情和账户**。模拟账户保存在本机。行情缓存支持 CSV 导入导出，保留数据来源与复权口径，方便用相同数据重做回测。

## 快速开始

1. 下载 `StockTradingSim.exe`，双击运行。
2. 点击 **盯盘模式** 打开浮窗，右键设置名称、价格、涨跌幅和提醒。
3. 在 **行情交易** 体验模拟委托，或到 **策略** 查看信号并运行回测。

基本行情、模拟交易与回测无需注册量化平台账号。

[项目架构](docs/architecture-v4.md) · [GitHub Releases](https://github.com/JasonZheng888/AIStockSim/releases)

透明浮窗基于 [StockWidget](https://github.com/sbr0574/StockWidget) 扩展。事件分发复用了 [vn.py EventEngine](https://github.com/vnpy/vnpy)，详见[来源记录](third_party/vnpy_event/SOURCE.json)和[许可](third_party/vnpy_event/LICENSE)。
