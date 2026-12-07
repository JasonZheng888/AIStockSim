# AIStockSim

AIStockSim 是一款 Windows 桌面 **A 股、港股模拟交易与透明盯盘工具**。可以在桌面一角看行情，用模拟资金练习交易，并用历史数据验证策略。行情、模拟交易和回测无需注册量化平台账号。

[**下载 Windows 版**](https://github.com/JasonZheng888/AIStockSim/releases/latest/download/StockTradingSim.exe) · [版本记录](CHANGELOG.md) · [GitHub Releases](https://github.com/JasonZheng888/AIStockSim/releases)

## 主要功能

- **透明盯盘**。浮窗支持置顶、拖动和热键，可自行选择显示指标。默认显示现价和涨跌幅，个股达到急拉条件时在该行亮起小圆点，右键可以查看当天的提醒记录。
- **模拟交易**。支持 A 股和港股的限价委托、撤单、持仓成本、成交记录和账户曲线。软件按各市场的交易规则校验模拟订单，账户数据保存在本机。
- **策略观察**。按日线或 5、30、60 分钟周期观察缠论结构，查看买卖点的确认时间和失效位置。缠论和 CAN SLIM 可以独立配置。
- **历史回测**。可分别设置测试区间、初始资金、费用和委托规则。结果包含月度收益、回撤及信号到成交的记录，便于检查策略在不同市场阶段的表现。
- **数据与 AI**。行情支持本地缓存和 CSV 导入导出。可选的 AI 工作台支持 OpenAI 兼容接口，用于分析、对话和模拟指令预审。

## 快速上手

1. 下载并运行 `StockTradingSim.exe`。
2. 新账户有 **50 万元模拟资金**。上证指数（000001）可用于观察大盘，小米集团（01810）可用于体验港股行情和模拟交易。
3. 点击主窗口的 **盯盘模式** 打开浮窗，右键调整显示项目。进入 **策略** 页面可以查看信号或启动回测。

## 详细文档

- [使用指南](docs/usage.md)，含盯盘设置、本地数据位置、源码构建和文件桥。
- [缠论模型说明](docs/chan-model.md)与[回测验证说明](docs/backtest-validation.md)，含确认时序、撮合和数据口径。
- [架构说明](docs/architecture-v4.md)，含行情、撮合和后台任务设计。

透明浮窗基于 [StockWidget](https://github.com/sbr0574/StockWidget) 扩展。事件分发复用了 [vn.py EventEngine](https://github.com/vnpy/vnpy)，固定版本见[来源记录](third_party/vnpy_event/SOURCE.json)和[许可](third_party/vnpy_event/LICENSE)。
