"""Local historical-data workspace, usable without a service account."""
from pathlib import Path

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QTableWidget, QTableWidgetItem, QHeaderView, QPushButton, QFileDialog,
    QMessageBox, QLineEdit, QComboBox)

from trading_core.models import DailyKLine
from trading_core.securities import normalize_code
from trading_core.task_worker import TaskRunner


class DataManagerPanel(QWidget):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.tasks = TaskRunner(self)
        self.tasks.result.connect(self._completed)
        self.tasks.failed.connect(lambda failure: self.status.setText('数据任务失败：' + failure.message))
        layout = QVBoxLayout(self)
        hint = QLabel('行情在后台刷新，历史日 K 保存到本地数据库。可以导入或导出 CSV，直接用于本地策略和回测，无需量化平台账号。')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        controls = QHBoxLayout()
        self.code = QLineEdit()
        self.code.setPlaceholderText('导入的股票代码，例如 688820 或 hk01810')
        controls.addWidget(self.code, 1)
        self.adjustment = QComboBox()
        self.adjustment.addItem('前复权', 'qfq')
        self.adjustment.addItem('不复权', 'none')
        self.adjustment.addItem('后复权', 'hfq')
        controls.addWidget(self.adjustment)
        for label, callback in [('导入 CSV', self.import_csv), ('导出选中 CSV', self.export_csv),
                                ('刷新自选历史', self.refresh_history), ('刷新目录', self.refresh_rows)]:
            button = QPushButton(label)
            button.clicked.connect(callback)
            controls.addWidget(button)
        layout.addLayout(controls)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(['代码', '周期', 'K 线数', '开始', '结束', '复权 / 来源', '更新时间'])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        self.status = QLabel('')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.events = QTableWidget(0, 3)
        self.events.setHorizontalHeaderLabels(['时间', '事件', '摘要'])
        self.events.setEditTriggers(QTableWidget.NoEditTriggers)
        self.events.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.events.horizontalHeader().setStretchLastSection(True)
        self.events.setMaximumHeight(210)
        layout.addWidget(QLabel('最近运行事件'))
        layout.addWidget(self.events)

    def refresh_rows(self):
        rows = self.host.market_database.overview()
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = [row.get('code'), row.get('interval'), row.get('count'),
                      row.get('first_date') or row.get('first'), row.get('last_date') or row.get('last'),
                      f"{row.get('adjustment', '')} / {row.get('source', '')}",
                      row.get('updated_at') or row.get('update')]
            for column, value in enumerate(values):
                self.table.setItem(index, column, QTableWidgetItem(str(value or '')))
        events = self.host.market_database.recent_events(30)
        self.events.setRowCount(len(events))
        for index, row in enumerate(events):
            data = row.get('data', {})
            summary = data.get('message') or data.get('reason') or data.get('wait_reason') or data.get('code') or ''
            kind = row.get('event_type') or row.get('type')
            label = {'order.changed': '委托更新', 'order.removed': '委托移除', 'trade.filled': '成交',
                     'account.changed': '账户更新', 'market.quote': '报价更新', 'market.history': '历史更新',
                     'system.error': '运行异常', 'data.imported': '数据导入'}.get(kind, kind)
            if kind in ('order.changed', 'trade.filled'):
                side = {'BUY': '买入', 'SELL': '卖出'}.get(data.get('action'), '')
                state = {'ACTIVE': '等待', 'FILLED': '成交', 'CANCELLED': '已撤', 'FAILED': '失败'}.get(data.get('status'), '')
                summary = f"{data.get('code', '')} {side} {data.get('qty', '')} 股 {state} {data.get('wait_reason', '')}".strip()
            elif kind == 'account.changed':
                summary = f"可用资金 {float(data.get('available_cash') or 0):,.2f}，冻结资金 {float(data.get('reserved_cash') or 0):,.2f}"
            values = [row.get('created_at') or row.get('time'), label, summary]
            for column, value in enumerate(values):
                self.events.setItem(index, column, QTableWidgetItem(str(value or '')))
        worker = self.host.market_worker
        pending = '后台刷新中' if worker.busy else '后台空闲'
        errors = self.host.trading_engine.errors
        self.status.setText(f'数据集 {len(rows)} 个 · {pending}' + (f' · 日志写入异常：{errors[-1]}' if errors else ''))

    def refresh_history(self):
        self.host.refresh_quotes(auto=False)
        self.status.setText('已提交后台刷新；报价先更新，历史按股票依次补齐。')

    def import_csv(self):
        code = normalize_code(self.code.text())
        if not code:
            QMessageBox.information(self, '导入历史', '先填写 A 股或港股代码。')
            return
        path, _ = QFileDialog.getOpenFileName(self, '导入日 K CSV', '', 'CSV (*.csv)')
        if not path:
            return
        database, adjustment = self.host.market_database, self.adjustment.currentData()
        def operation(context):
            context.check_cancelled()
            database.import_csv(path, code, adjustment=adjustment)
            return {'kind': 'import', 'code': code, 'adjustment': adjustment,
                    'rows': database.load_bars(code)}
        if self.tasks.start(operation):
            self.status.setText(f'正在后台导入 {code}…')
        else:
            self.status.setText('已有数据任务进行中，请等待完成。')

    def _completed(self, result):
        if self.host._closing:
            return
        if result['kind'] == 'import':
            code, count = result['code'], len(result['rows'])
            if result['adjustment'] == 'qfq':
                self.host.daily_kline_cache[code] = [DailyKLine(**row) for row in result['rows']]
                self.host.write_codex_kline_history()
                self.host.local_strategy_panel.refresh_rows()
            else:
                self.host.daily_kline_cache.pop(code, None)
                self.host.write_codex_kline_history()
                self.host.local_strategy_panel.refresh_rows()
            self.host.trading_engine.publish('data.imported', {'code': code, 'message': f'导入 {count} 根日K'})
            self.refresh_rows()
            self.status.setText(f'{code} 导入完成，共 {count} 根。' + ('当前策略使用前复权日K，此数据只用于导出研究。' if result['adjustment'] != 'qfq' else ''))
        else:
            self.status.setText(f"已导出 {Path(result['path']).name}")

    def export_csv(self):
        index = self.table.currentRow()
        if index < 0:
            self.status.setText('请先选择要导出的股票。')
            return
        code = self.table.item(index, 0).text()
        interval = self.table.item(index, 1).text()
        path, _ = QFileDialog.getSaveFileName(self, '导出历史 CSV', f'{code}-{interval}.csv', 'CSV (*.csv)')
        if path:
            database = self.host.market_database
            def operation(context):
                context.check_cancelled()
                database.export_csv(path, code, interval=interval)
                return {'kind': 'export', 'path': path}
            if self.tasks.start(operation):
                self.status.setText('正在后台导出 CSV…')
            else:
                self.status.setText('已有数据任务进行中，请等待完成。')
