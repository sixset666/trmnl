"""Очередь без потери сообщений, сроки показа, история и границы профиля."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from server.app import create_app, TRMNLService
from server.mcp_server import execute_tool
from server.storage import Storage, default_state


NOW = 1800000000.0


class AgentQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'state.json'
        self.clock = patch('server.storage.time.time', return_value=NOW).start()
        self.addCleanup(patch.stopall)
        patch('server.app.WeatherService.get_weather', return_value={}).start()
        self.storage = Storage(self.path)

    def send(self, title, priority='normal', ttl=0):
        return self.storage.set_agent_screen({'title': title, 'priority': priority, 'ttl_sec': ttl,
                                             'blocks': [{'type': 'text', 'text': title + ' — полный результат'}]})

    def tick(self, service):
        service._bg_stop = Mock()
        service._bg_stop.wait.side_effect = [False, True]
        service._background_tick()

    def test_active_survives_arrivals_priority_then_fifo_and_restart(self):
        first = self.send('Текущая')
        self.storage.set_mode('agent')
        normal = self.send('Обычная')
        high1 = self.send('Важная 1', 'high')
        urgent = self.send('Срочная', 'urgent')
        high2 = self.send('Важная 2', 'high')
        self.assertEqual(self.storage.get_agent_screen()['id'], first['id'])
        restored = Storage(self.path)
        self.assertEqual([m['id'] for m in restored.get_agent_messages()['queued']],
                         [urgent['id'], high1['id'], high2['id'], normal['id']])
        restored.act_on_agent_message(first['id'], 'acknowledge')
        self.assertEqual(restored.get_agent_screen()['id'], urgent['id'])
        restored.act_on_agent_message(first['id'], 'acknowledge')
        self.assertEqual(restored.get_agent_messages()['history_total'], 1)
        self.assertEqual(restored.get_agent_screen()['id'], urgent['id'])

    def test_queued_ttl_starts_when_opened_and_last_expiry_returns_once(self):
        service = TRMNLService(storage=self.storage)
        first = self.send('Первая', ttl=10)
        second = self.send('Вторая', ttl=20)
        self.clock.return_value = NOW + 1000
        self.assertFalse(self.storage.advance_agent_messages(NOW + 1000))
        service.switch_mode('agent')
        self.assertEqual(self.storage.get_agent_screen()['expires_at'], NOW + 1010)
        self.clock.return_value = NOW + 1010
        self.tick(service)
        self.assertEqual(self.storage.get_active_mode(), 'agent')
        self.assertEqual(self.storage.get_agent_screen()['id'], second['id'])
        self.assertEqual(self.storage.get_agent_screen()['expires_at'], NOW + 1030)
        self.clock.return_value = NOW + 1030
        self.tick(service)
        self.assertEqual(self.storage.get_active_mode(), 'todo')
        service.switch_mode('agent')
        self.tick(service)
        self.assertEqual(self.storage.get_active_mode(), 'agent')
        self.assertEqual(self.storage.get_agent_messages()['history_total'], 2)
        self.assertIsNone(self.storage.get_agent_screen().get('expires_at'))

    def test_legacy_expired_card_is_preserved_and_manual_entry_stays_open(self):
        raw = default_state()
        raw.pop('agent_messages')
        raw['agent_screen'] = {'title': 'Прежний результат', 'source': 'CI',
                               'blocks': [{'type': 'text', 'text': 'Не потерять'}], 'expires_at': NOW - 432000}
        self.path.write_text(json.dumps(raw), encoding='utf-8')
        restored = Storage(self.path)
        service = TRMNLService(storage=restored)
        service.switch_mode('agent')
        self.tick(service)
        self.assertEqual(restored.get_active_mode(), 'agent')
        history = restored.get_agent_messages()['history']
        self.assertEqual(history[0]['blocks'][0]['text'], 'Не потерять')
        self.assertEqual(history[0]['archive_reason'], 'expired')

    def test_show_another_and_replay_preserve_originals(self):
        first = self.send('Первая')
        second = self.send('Вторая')
        self.storage.set_mode('agent')
        self.storage.act_on_agent_message(second['id'], 'show')
        self.assertEqual(self.storage.get_agent_messages()['queued'][0]['id'], first['id'])
        self.storage.act_on_agent_message(second['id'], 'acknowledge')
        replay = self.storage.act_on_agent_message(second['id'], 'show')
        self.assertNotEqual(replay['id'], second['id'])
        self.assertEqual(self.storage.get_agent_messages()['history'][0]['id'], second['id'])
        self.assertEqual(self.storage.get_agent_messages()['queued'][0]['id'], first['id'])

    def test_parallel_arrivals_and_paginated_history_do_not_drop_messages(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            messages = list(pool.map(lambda i: self.send(f'Результат {i}'), range(25)))
        self.assertEqual(len({m['id'] for m in messages}), 25)
        self.assertEqual(len(Storage(self.path).get_agent_messages()['queued']), 25)
        for message in messages:
            self.storage.act_on_agent_message(message['id'], 'acknowledge')
        a = self.storage.get_agent_messages(0, 20)
        b = self.storage.get_agent_messages(20, 20)
        self.assertEqual(a['history_total'], 25)
        self.assertEqual(len({m['id'] for m in a['history'] + b['history']}), 25)

    def test_mcp_queues_instead_of_replacing_and_reads_history(self):
        service = TRMNLService(storage=self.storage)
        payload = {'title': 'Через MCP', 'blocks': [{'type': 'text', 'text': 'Результат'}]}
        execute_tool(service, 'push_agent_screen', payload)
        first = self.storage.get_agent_screen()['id']
        execute_tool(service, 'push_agent_screen', {**payload, 'priority': 'urgent'})
        self.assertEqual(self.storage.get_agent_screen()['id'], first)
        self.assertEqual(service.current_frame().refresh_mode, 'partial')
        execute_tool(service, 'acknowledge_agent_message', {'message_id': first})
        result = execute_tool(service, 'list_agent_messages', {})
        self.assertEqual(json.loads(result['content'][0]['text'])['history_total'], 1)

    def test_manual_show_renews_expired_active_card_before_background_tick(self):
        first = self.send('Открыть снова', ttl=10)
        self.storage.set_mode('agent')
        self.clock.return_value = NOW + 11
        self.storage.act_on_agent_message(first['id'], 'show')
        self.storage.set_mode('agent')
        self.assertEqual(self.storage.get_agent_screen()['id'], first['id'])
        self.assertEqual(self.storage.get_agent_screen()['expires_at'], NOW + 21)


class AgentProfileTests(unittest.TestCase):
    def test_queue_api_is_scoped_and_rejects_invalid_input(self):
        with TemporaryDirectory() as tmp, patch('server.app.WeatherService.get_weather', return_value={}):
            app, registry = create_app(data_dir=Path(tmp), start_bg=False)
            client = app.test_client(use_cookies=False)
            def profile(name):
                result = client.post('/api/profiles/create', json={'name': name}).json
                return {'Authorization': 'Bearer ' + result['token'], 'X-Profile-ID': result['user']['id']}
            a, b = profile('А'), profile('Б')
            self.assertEqual(client.get('/api/agent/messages').status_code, 401)
            sent = client.post('/api/agent/screen', headers=a, json={'title': 'Только А', 'priority': 'high', 'blocks': []})
            self.assertEqual(sent.status_code, 200)
            self.assertEqual(sent.json['screen']['status'], 'active')
            message_id = sent.json['screen']['id']
            self.assertIsNone(client.get('/api/agent/messages', headers=b).json['active'])
            for action in ('show', 'acknowledge'):
                self.assertEqual(client.post(f'/api/agent/messages/{message_id}/{action}', headers=b, json={}).status_code, 404)
            for bad in ({'priority': 'critical'}, {'priority': []}, {'ttl_sec': -1}, {'ttl_sec': True}, {'ttl_sec': 86401}):
                self.assertEqual(client.post('/api/agent/screen', headers=a, json=bad).status_code, 400)
            device_key = client.get('/api/account/device', headers=a).json['device_token']
            self.assertEqual(client.get('/api/agent/messages', headers={'Authorization': 'Bearer ' + device_key}).status_code, 401)
            self.assertEqual(client.get('/api/agent/messages', headers=a).json['active']['id'], message_id)
            stale = {**a, 'X-Profile-ID': b['X-Profile-ID']}
            self.assertEqual(client.post('/api/agent/screen', headers=stale, json={'title': 'Нельзя'}).status_code, 409)


if __name__ == '__main__':
    unittest.main()
