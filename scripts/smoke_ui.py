"""Offline source and packaged UI acceptance, isolated from personal accounts.

Invoke StockTradingSim.py / StockTradingSim.exe with --smoke-test. No market
requests, file-bridge commands or global hotkeys are allowed in this mode.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMenu, QScrollArea, QTabWidget
from PySide6.QtGui import QFont, QFontDatabase


def run(app, sim) -> int:
    # Qt's offscreen platform does not enumerate the Windows system fonts.
    # Load the installed Chinese font for readable acceptance captures only.
    if app.platformName() == 'offscreen':
        font_path = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / 'msyh.ttc'
        if font_path.is_file():
            font_id = QFontDatabase.addApplicationFont(str(font_path))
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                app.setFont(QFont(families[0], 9))
    output = Path(os.environ.get('AISTOCKSIM_SMOKE_DIR', Path(sim.runtime_dir()) / 'build' / 'smoke-ui')).resolve()
    output.mkdir(parents=True, exist_ok=True)
    account = Path(mkdtemp(dir=output, prefix='isolated-account-'))
    os.environ['AISTOCKSIM_DATA_DIR'] = str(account)
    sim.CONFIG_DIR = str(account)
    for name, basename in {
        'CONFIG_FILE': 'portfolio.json', 'CODEX_ORDER_FILE': 'codex_orders.json',
        'CODEX_SNAPSHOT_FILE': 'codex_snapshot.json', 'CODEX_RESULT_FILE': 'codex_result.json',
        'CODEX_KLINE_FILE': 'codex_kline_history.json', 'TRADING_CALENDAR_FILE': 'trading_calendar.json',
        'COMPACT_CONFIG_FILE': 'compact_config.json',
    }.items():
        setattr(sim, name, str(account / basename))
    sim.LegacyStockWidget.CONFIG_DIR = str(account / 'StockWidget')
    sim.LegacyStockWidget.CONFIG_FILE = str(account / 'StockWidget' / 'SW_config.json')
    checks = []
    window = None
    try:
        # Single-shot startup network tasks and file bridge never run. The
        # repeating timers are stopped before events are processed below.
        with patch.object(sim.QTimer, 'singleShot'), \
             patch.object(sim.SurgeAlertCoordinator, 'request'), \
             patch.object(sim, 'watch_surge_now', return_value=datetime(2026, 11, 27, 13, 1, 8, tzinfo=sim.WATCH_SURGE_CLOCK)), \
             patch.object(sim.LegacyStockWidget.FloatLabel, '_register_hotkey'), \
             patch.object(sim.LegacyStockWidget.FloatLabel, '_refresh_from_function'), \
             patch.object(sim.QuoteService, 'fetch', return_value={}), \
             patch('trading_core.market_worker.fetch_watch_rows', return_value=([], [])), \
             patch.object(sim.requests.sessions.Session, 'request', side_effect=AssertionError('Network forbidden in smoke test')) as session_requests, \
             patch.object(sim.requests, 'get', side_effect=AssertionError('Network forbidden in smoke test')) as direct_requests:
            window = sim.MainWindow()
            import StockTradingSim as helper_module
            assert helper_module is sim
            assert helper_module.CONFIG_DIR == str(account)
            window.timer.stop()
            window.codex_timer.stop()
            examples = ['sh000001', 'hk01810']
            assert window.store.watchlist == examples
            assert window.store.data['cash'] == window.store.data['initial_cash'] == 500_000
            for field in ('lots', 'trades', 'pending_orders', 'agent_chat', 'agent_reports', 'ai_logs'):
                assert not window.store.data[field], field
            assert not window.store.data['ai']['api_key']
            assert not window.store.data['ai']['auto_execute']
            assert not window.store.data['strategy_settings'].get('local_auto_submit', False)
            assert not Path(sim.COMPACT_CONFIG_FILE).exists()
            window.ensure_compact_window()
            first_watch = window.compact_window
            first_config = first_watch.current_config()
            assert first_watch.codes == first_watch.checked_codes == examples
            assert [h for h in first_watch.ALL_HEADERS if first_watch.header_is_visible(h)] == ['现价', '涨跌幅']
            for key, default in sim.DEFAULT_COMPACT_APPEARANCE.items():
                if key != 'display_limit':
                    assert first_config[key] == default, (key, first_config[key])
            assert window.compact_display_limit() == 4
            checks.append('fresh_account_and_watch_appearance_use_public_defaults')
            window.store.data['watchlist'] = ['sh600000', 'hk01810']
            window.sync_compact_watchlist(show_all=True)
            window.store.data['strategy_settings']['local_auto_submit'] = False
            window.quote_cache = {
                'sh600000': sim.Quote('sh600000', '离线演示 A 股', 100.0, 1.0, 1.01,
                                     '15:00:00', 'offline smoke fixture', 'CNY', '2026-09-30'),
                'hk01810': sim.Quote('hk01810', '离线演示港股', 30.0, -0.3, -0.99,
                                     '16:00:00', 'offline smoke fixture', 'HKD', '2026-09-30'),
            }
            # Synthetic bars exercise an actual confirmed structure in the
            # strategy page. These fixtures never enter the user's cache.
            extrema = [12, 8, 11, 9, 14, 12]
            prices = [10, 11, 12]
            for left, right in zip(extrema, extrema[1:]):
                prices.extend(left + (right - left) * step / 4 for step in range(1, 5))
            prices.append(12.5)
            for code in window.store.watchlist:
                rows, day = [], date(2025, 1, 2)
                for price in prices:
                    while day.weekday() >= 5:
                        day += timedelta(days=1)
                    rows.append(sim.DailyKLine(code, day.isoformat(), price, price,
                        price + .2, price - .2, 1000, price * 1000, 0, 0, 0, 0,
                        'offline smoke fixture'))
                    day += timedelta(days=1)
                window.daily_kline_cache[code] = rows
            window.resize(1180, 800)
            window.show()
            window.render_all()
            app.processEvents()
            window.grab().save(str(output / 'main.png'))
            checks.append('main_window_constructed')

            window.enter_compact_mode()
            watch = window.compact_window
            watch.timer.stop()
            watch._keep_top_timer.stop()
            app.processEvents()
            assert watch.isVisible() and not window.isVisible()
            assert watch.codes == window.store.watchlist
            # The network is suppressed, so supply the shared service's exact
            # thirteen-column shape instead of accepting an empty floating bar.
            watch.kline_visible = True
            watch.default_color = True
            window._watch_rows = [
                ['sh600000', '离线演示 A 股', '100.00↑', '+1.00', '+1.01%', '99.90', '100.10', '0%', '10万', '1000万', '100.00', '15:00:00', {'k': (99., 100., 101., 98., 99.)}],
                ['hk01810', '离线演示港股', '30.00↓', '-0.30', '-0.99%', '29.90', '30.10', '0%', '10万', '300万', '30.00', '16:00:00', {'k': (30.3, 30., 30.5, 29.8, 30.3)}],
            ]
            window._watch_sign = [{'code': 'sh600000', 'delta': 1}, {'code': 'hk01810', 'delta': -1}]
            watch._project_columns(window._watch_rows, window._watch_sign)
            app.processEvents()
            assert watch.model.rowCount() == 2 and watch.height() > 40
            watch.grab().save(str(output / 'watch.png'))
            checks.append('transparent_watch_mode_and_watchlist')
            bounds = watch.geometry()
            stamp = sim.watch_surge_now().replace(second=0)
            signal = sim.SurgeAlert('sh600000', stamp, 2.56, 24.95, 100., '科创50')
            alert = sim.SurgeAlert('sh600000', stamp, 2.56, 24.95, 100., '科创50', -0.12)
            window.surge_worker.alert_ready.emit(signal)
            window.surge_worker.alert_ready.emit(signal)
            app.processEvents()
            assert watch.geometry() == bounds and QApplication.activePopupWidget() is None
            row = watch.model.index(0, 0)
            detail = row.data(Qt.ToolTipRole)
            assert '+2.56%' in detail and '24.95×' in detail and '同期暂无数据' in detail
            window.surge_worker.alert_updated.emit(alert)
            assert '-0.12%' in watch.model.index(0, 0).data(Qt.ToolTipRole)
            assert watch.model.index(1, 0).data(Qt.ToolTipRole) is None
            assert len(window.today_watch_surge_alerts()) == 1
            watch.grab().save(str(output / 'watch-surge.png'))
            checks.append('surge_alert_keeps_watch_geometry_and_never_opens_popup')

            assert window.trading_engine.flush()
            window._watch_surge_alerts.clear()
            window._restore_watch_surge_alerts()
            assert window.today_watch_surge_alerts() == [alert]
            menu = QMenu(watch)
            watch._add_surge_menu(menu)
            assert '600000' in menu.actions()[-1].menu().actions()[0].text()
            menu.actions()[0].setChecked(False)
            assert not watch._surge_poll_timer.isActive() and watch.model.index(0, 0).data(Qt.ToolTipRole) is None
            assert sim.load_compact_config()['surge_alerts_enabled'] is False
            menu.actions()[0].setChecked(True)
            assert watch._surge_poll_timer.isActive()
            checks.append('surge_toggle_and_today_history_round_trip')
            window.exit_compact_mode()
            app.processEvents()
            assert window.isVisible() and not watch.isVisible()
            checks.append('return_to_main_window')

            # Exercise every navigation renderer, including the live strategy
            # panel and AI pages, without touching the user's account/API key.
            for index in range(window.nav_list.count()):
                window.nav_list.setCurrentRow(index)
                window.render_current_page()
                app.processEvents()
                if window.nav_meta[index]['label'] == '策略':
                    window.local_strategy_panel.table.selectRow(0)
                    window.grab().save(str(output / 'strategy.png'))
                    panel = window.local_strategy_panel
                    context = window.strategy_context()
                    families = {f['id'] for f in context['strategy_pack']['families']}
                    assert {'chanlun', 'canslim'} <= families
                    assert {r['code'] for r in context['local_structure']['overview']} == set(window.store.watchlist)
                    checks.append('strategy_families_and_per_symbol_structure_export')
                    live_mode = panel.mode.currentData()
                    auto_submit = panel.automatic.isChecked()
                    live_settings = {key: window.store.strategy_config().get(key)
                                     for key in ('local_mode', 'local_auto_submit')}
                    controls = panel.backtest_settings
                    assert controls.model.currentData() == 'stroke_proxy'
                    controls.model.setCurrentIndex(controls.model.findData('recursive_completed_subset'))
                    assert not controls.confirmation.isEnabled()
                    assert controls.completion_policy.isEnabled()
                    assert controls.completion_policy.currentData() == 'first_completed_return'
                    controls.completion_policy.setCurrentIndex(controls.completion_policy.findData('preserve_trend'))
                    assert controls.settings()['completion_policy'] == 'preserve_trend'
                    controls.completion_policy.setCurrentIndex(controls.completion_policy.findData('first_completed_return'))
                    window.grab().save(str(output / 'recursive-policy.png'))
                    checks.append('recursive_partition_controls_and_legacy_roundtrip')
                    assert panel.mode.currentData() == live_mode and panel.automatic.isChecked() == auto_submit
                    controls.model.setCurrentIndex(controls.model.findData('stroke_proxy'))
                    assert not controls.completion_policy.isEnabled()
                    policy_keys = ('confirmation', 'entry_policy', 'buy_order_ttl_bars', 'exit_reprice_bars')
                    corrected_policy = dict(zip(policy_keys, ('retest', 'validated', 2, 1)))
                    assert {key: controls.settings()[key] for key in policy_keys} == corrected_policy
                    controls.confirmation.setCurrentIndex(controls.confirmation.findData('legacy'))
                    app.processEvents()
                    assert {key: controls.settings()[key] for key in policy_keys} == dict(zip(policy_keys, ('legacy', 'legacy', None, None)))
                    assert panel.mode.currentData() == live_mode and panel.automatic.isChecked() == auto_submit
                    assert {key: window.store.strategy_config().get(key) for key in live_settings} == live_settings
                    controls.confirmation.setCurrentIndex(controls.confirmation.findData('retest'))
                    app.processEvents()
                    assert {key: controls.settings()[key] for key in policy_keys} == corrected_policy
                    assert {key: window.store.data['backtest_settings'][key] for key in policy_keys} == corrected_policy
                    assert panel.mode.currentData() == live_mode and panel.automatic.isChecked() == auto_submit
                    assert {key: window.store.strategy_config().get(key) for key in live_settings} == live_settings
                    checks.append('research_policy_defaults_legacy_roundtrip_and_live_isolation')
                    panel.backtest_settings.period.setCurrentIndex(panel.backtest_settings.period.findData('30m'))
                    app.processEvents()
                    assert panel.backtest_settings.settings()['interval'] == '30m'
                    assert panel.mode.currentData() == live_mode and panel.automatic.isChecked() == auto_submit
                    assert panel.run_button.text().startswith('开始30 分钟')
                    for area in window.findChildren(QScrollArea):
                        if area.isAncestorOf(panel.backtest_settings):
                            area.ensureWidgetVisible(panel.backtest_settings)
                    app.processEvents()
                    window.grab().save(str(output / 'strategy-minute.png'))
                    checks.append('minute_research_controls_isolated_from_live_strategy')
            checks.append('all_workspace_pages_rendered')
            # Exercise the packaged minute path with a supplied offline feed;
            # this must create a research report without touching the account.
            import minute_history
            from strategy_backtest_ui import BacktestWorker
            assert callable(minute_history.fetch_minute_history)
            captured = []
            fixture = [dict(date=f'2026-09-28 {stamp}', open=10, high=11, low=9, close=10,
                            volume=1000, amount=None) for stamp in (f'{minute//60:02d}:{minute%60:02d}' for minute in range(575, 665, 5))]
            research = BacktestWorker({'sh600000': []}, 'first_second_third', output / 'minute-research',
                                      interval='30m', start='2026-09-28', end='2026-09-28', costs_bps=[15],
                                      minute_fetcher=lambda *_args, **_kwargs: (fixture, {'provider': 'offline smoke', 'adjustment': 'none'}))
            research.completed.connect(lambda path, error: captured.append((path, error)))
            research.run()
            assert captured and captured[0][0] and not captured[0][1]
            assert Path(captured[0][0]).exists()
            checks.append('minute_source_and_research_worker_packaged')
            manifest = json.loads((research.output_dir / 'manifest.json').read_text(encoding='utf-8'))
            result = json.loads((research.output_dir / manifest['result_files'][0]).read_text(encoding='utf-8'))
            assert {key: manifest['settings'][key] for key in policy_keys} == corrected_policy
            assert {key: result['assumptions'][key] for key in policy_keys} == corrected_policy
            performance = result['performance_period']
            assert performance['monthly_returns'] and performance['monthly_returns'][0]['month'] == '2026-09'
            assert performance['monthly_returns'][0]['bars'] == 18
            assert performance['month_chain_reconciles'] is True
            assert performance['annualized_return_pct'] is None
            assert performance['history_coverage']['provider'] == 'offline smoke'
            assert performance['history_coverage']['adjustment'] == 'none'
            checks.append('minute_research_policy_and_monthly_performance_serialized')
            recursive_result = []
            recursive = BacktestWorker({'sh600000': []}, 'first_second_third', output / 'recursive-research',
                model='recursive_completed_subset', interval='5m', start='2026-09-28', end='2026-09-28', costs_bps=[15],
                minute_fetcher=lambda *_args, **_kwargs: (fixture, {'provider': 'offline smoke', 'adjustment': 'none'}))
            recursive.completed.connect(lambda path, error: recursive_result.append((path, error)))
            recursive.run()
            assert recursive_result and not recursive_result[0][1]
            recursive_manifest = json.loads((recursive.output_dir / 'manifest.json').read_text(encoding='utf-8'))
            recursive_json = json.loads((recursive.output_dir / recursive_manifest['result_files'][0]).read_text(encoding='utf-8'))
            assert recursive_json['assumptions']['confirmation'] == 'completed_lower_type'
            assert recursive_json['strategy_diagnostics']['completion_scope'] == 'first_completed_return_partition_subset'
            assert recursive_json['assumptions']['completion_policy'] == 'first_completed_return'
            checks.append('recursive_model_packaged_and_opt_in')
            assert hasattr(window, 'market_database') and hasattr(window, 'market_worker')
            assert any(meta['label'] == '数据与任务' for meta in window.nav_meta)
            checks.append('database_and_background_market_service')

            window.open_main_settings()
            dialog = window._settings_dialog
            app.processEvents()
            for tabs in dialog.findChildren(QTabWidget):
                for index in range(tabs.count()):
                    tabs.setCurrentIndex(index)
                    app.processEvents()
                    if hasattr(dialog, 'ensure_on_screen'):
                        dialog.ensure_on_screen()
            dialog.grab().save(str(output / 'settings.png'))
            checks.append('settings_tabs_and_screen_bounds')
            dialog.hide()
            window.save_main_window_state()
            assert (account / 'portfolio.json').exists()
            checks.append('isolated_configuration_and_window_persistence')
            session_requests.assert_not_called()
            direct_requests.assert_not_called()

            summary = {'version': sim.APP_VERSION, 'ok': True, 'checks': checks,
                       'account_directory': str(account), 'network_requests': 0,
                       'submitted_orders': len(window.store.data.get('pending_orders', [])),
                       'trades': len(window.store.data.get('trades', []))}
            assert summary['submitted_orders'] == 0 and summary['trades'] == 0
            (output / 'result.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
            return 0
    except Exception as exc:
        (output / 'result.json').write_text(json.dumps({'version': sim.APP_VERSION, 'ok': False,
            'checks': checks, 'error': f'{type(exc).__name__}: {exc}'}, ensure_ascii=False, indent=2), encoding='utf-8')
        return 1
    finally:
        if window is not None:
            window._closing = True
            window.timer.stop()
            window.codex_timer.stop()
            window.shutdown_compact()
            window.market_worker.shutdown()
            window.surge_worker.shutdown(wait_ms=5500)
            # A queued worker stop must finish before Qt destroys its parent.
            from PySide6.QtCore import QEventLoop, QTimer
            if window.market_worker.is_running:
                loop = QEventLoop()
                window.market_worker.closed.connect(loop.quit)
                QTimer.singleShot(10000, loop.quit)
                loop.exec()
            window.trading_engine.close()
            window.tray.hide()
            window.hide()
