# AIStockSim 使用指南

## 下载与账户

从 [GitHub Releases](https://github.com/JasonZheng888/AIStockSim/releases/latest) 下载 `StockTradingSim.exe` 并运行。首次启动时，账户从 50 万元模拟资金开始，自选包含上证指数（000001）和小米集团（01810）。软件用于行情观察、策略研究和模拟成交。

账户、行情缓存和设置保存在 `%APPDATA%\StockTradingSim`。升级时替换 EXE，程序会读取该目录中的已有账户。备份时可以复制整个数据目录。

## 盯盘和窗口

从主窗口进入**盯盘模式**。默认显示自选列表前四项的现价和涨跌幅，可通过右键设置显示范围、名称、颜色、字体、指标及 K 线，也可以返回主窗口。浮窗支持置顶、拖动和热键，与主窗口共用自选和行情。主窗口采用浅色主题，并记忆窗口大小、位置、最大化和全屏状态。

某只股票的一分钟 K 线收盘后，若该分钟涨幅至少 2%，且成交额至少达到前五个交易分钟中位数的三倍，浮窗会在该行显示急拉亮点。同一股票 30 分钟内的重复提醒合并。将鼠标移到亮点可查看时间、涨幅、放量倍数及同期指数变化。右键可以开关提示或查看当天记录。

## 模拟交易和本地策略

行情、持仓与委托在同一交易入口查看。可按股票设置每笔买入股数，默认使用最低申报数量。同股最多有三笔活动委托。A 股模拟遵循 T+1 可卖规则，港股支持当天买卖。港股每手数量可在设置中核实，两市场目前共用模拟资金池。

缠论结构策略默认开启，CAN SLIM 等参考策略可分别启用。本地自动提交默认关闭，AI 自动执行与本地策略自动提交各自设置。对日线或 5、30、60 分钟已收盘 K 线，策略记录结构依据、确认时间及失效位置。可选模式包括三买、二三买和一二三买。交易信号采用笔级模型，递归完成走势是可选的研究模型。[缠论模型说明](chan-model.md)

策略委托采用单独的有效期与失效规则。日线买单按最终确认收盘价委托，在确认后的第二个市场交易日收盘后五分钟到期。分钟策略买单用有成交量的完整 5 分钟 K 计时。保护价失守会撤销未成交的策略买单。暂因 T+1 无法执行的卖出意图会保留到可卖时，各持仓批次按各自的保护条件处理。[策略执行与回测验证](backtest-validation.md)

## 回测和行情数据

在**策略**页选择周期、起止日期、独立初始资金和成本，按需要调整确认方式、买单有效期和卖单重新报价间隔。回测参数独立于模拟账户。每次运行保存输入行情、参数、委托、结果和月度统计，月度收益按连续账户计算。

分钟回测使用已收盘 K 线确认信号，最早在下一根 5 分钟 K 模拟撮合。报告披露可用行情区间、复权口径与成本假设。公司行动校正覆盖已核实的记录，较短的数据覆盖区间单独标明。[回测验证说明](backtest-validation.md)

**数据与任务**可管理 SQLite 缓存、导入或导出 CSV，并查看后台任务。系统为行情保留来源和复权口径。

## AI 工作台和本地文件桥

AI 工作台支持 OpenAI 兼容接口。可按需填写接口地址、模型和 API 密钥，使用角色分析、对话和候选指令预审。AI 模拟买卖须通过与手动委托相同的校验。

文件桥从 `codex_orders.json` 读取模拟指令，支持 `buy`、`sell`、`hold`、`cancel` 和 `amend`。买卖需提供 `limit_price`，撤单与改单可通过 `order_id` 定位。

```json
[
  {"action": "buy", "code": "sh600000", "qty": 100, "limit_price": 12.5, "reason": "本地模拟委托"},
  {"action": "cancel", "order_id": "指定的委托ID", "reason": "撤销未成交委托"}
]
```

通过 `codex_snapshot.json` 中的 `strategy_context.strategy_pack.families` 和 `enabled_definitions` 查看当前策略配置，通过 `strategy_context.local_structure.overview` 读取各股的模型、周期和确认状态。这些字段可以用于迁移之前读取 `chanlun_structures` 的集成。

`portfolio.json`、文件桥导出、AI 日志和报告可能包含账户或个人配置，适合保存在本地。

## 源码运行和 Windows 打包

在仓库目录运行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe StockTradingSim.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\build_windows.ps1
```

默认打包输出为 `dist\StockTradingSim.exe`。构建脚本使用独立的临时目录和 DLL 搜索路径。[架构说明](architecture-v4.md)

### 研究命令

```powershell
.\.venv\Scripts\python.exe scripts\fetch_backtest_data.py --as-of 2026-10-03 sh600000 hk01810
.\.venv\Scripts\python.exe scripts\run_strategy_backtest.py --symbols sh600000 hk01810 --start 2024-10-01 --end 2026-09-30 --initial-cash 500000
.\.venv\Scripts\python.exe scripts\run_yearly_strategy_study.py --symbols sh600000 hk01810 --intervals 1d --output reports\backtest\yearly-strategy-study
.\.venv\Scripts\python.exe scripts\refresh_yearly_report.py --output reports\backtest\yearly-strategy-study
```

研究脚本读取本地保存的输入行情。按分钟运行组合研究前，需准备对应周期的数据文件。通过 `--cohort-symbols` 可指定汇总为人民币权益的样本。要复现递归研究的旧趋势延续分解，可在回测命令加 `--completion-policy preserve_trend`。
