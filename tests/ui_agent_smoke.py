"""Headless-проверка очереди на отдельном сервере и временных профилях."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest.mock import patch

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server

from server.app import create_app


out = Path('data/agent-audit')
out.mkdir(parents=True, exist_ok=True)
with TemporaryDirectory() as tmp, patch('server.app.WeatherService.get_weather', return_value={}):
    app, registry = create_app(port=8092, data_dir=Path(tmp), start_bg=False)
    server = make_server('127.0.0.1', 8092, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page(viewport={'width': 1440, 'height': 1000})
            page.set_default_timeout(15000)
            response = page.request.post('http://127.0.0.1:8092/api/profiles/create', data={'name': 'Проверка очереди'})
            assert response.ok
            page.goto('http://127.0.0.1:8092', wait_until='networkidle')
            expect(page.locator('.btn-mode[data-mode="agent"]')).to_have_text('5 Агент')
            page.locator('.tab[data-tab="agent"]').click()
            page.locator('.agent-compose summary').click()

            def send(title, priority='normal'):
                page.locator('#agentMessageTitle').fill(title)
                page.locator('#agentMessageText').fill('Результат сохранён. <img src=x onerror="window.injected=true">')
                page.locator('#agentMessagePriority').select_option(priority)
                page.get_by_role('button', name='Добавить в очередь', exact=True).click()
                expect(page.locator('#agentMessageStatus')).to_have_text('Сообщение добавлено в очередь.')

            send('Сборка завершена')
            send('Обычный результат')
            send('Нужен ответ', 'urgent')
            send('Проверить тесты', 'high')
            expect(page.locator('#agentCurrent summary')).to_have_text('Сборка завершена')
            expect(page.locator('#agentQueue summary')).to_have_text(['Нужен ответ', 'Проверить тесты', 'Обычный результат'])
            page.locator('#agentCurrent').get_by_role('button', name='Прочитано', exact=True).click()
            expect(page.locator('#agentCurrent summary')).to_have_text('Нужен ответ')
            expect(page.locator('#agentHistory summary')).to_have_text('Сборка завершена')
            page.locator('#agentHistory summary').click()
            expect(page.locator('#agentHistory .agent-message-content')).to_contain_text('<img src=x')
            assert page.evaluate('window.injected === undefined')
            page.locator('#agentHistory').get_by_role('button', name='Показать снова').click()
            expect(page.locator('#agentCurrent summary')).to_have_text('Сборка завершена')
            expect(page.locator('#agentHistory summary')).to_have_text('Сборка завершена')
            expect(page.locator('#agentQueue summary')).to_have_text(['Нужен ответ', 'Проверить тесты', 'Обычный результат'])
            page.reload(wait_until='networkidle')
            page.locator('.tab[data-tab="agent"]').click()
            expect(page.locator('#agentCurrent summary')).to_have_text('Сборка завершена')
            page.screenshot(path=str(out / 'agent-desktop.png'), full_page=True)
            page.set_viewport_size({'width': 390, 'height': 844})
            page.screenshot(path=str(out / 'agent-mobile.png'), full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.route('**/api/agent/messages?*', lambda route: route.fulfill(status=503, json={'ok': False, 'error': 'Тест ошибки связи'}))
            page.get_by_role('button', name='Обновить', exact=True).click()
            expect(page.locator('#agentMessageStatus')).to_have_text('Тест ошибки связи')
            assert not errors, errors
            browser.close()
            result = {'priority_order': True, 'active_preserved': True, 'history': True, 'replay_keeps_history': True,
                      'reload_preserves_queue': True, 'text_is_not_html': True, 'mobile_no_overflow': True, 'network_error_visible': True}
            (out / 'ui-verification.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
            print(json.dumps(result))
    finally:
        server.shutdown()
