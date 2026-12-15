import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rems.app import init_db, create_app
from rems.adapters.shelly import reboot_device, ShellyError
from rems.device_identity import VerifiedTarget, IdentityError


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'db.sqlite3'
        init_db(self.db)
        self.device = {'id': 'lamp', 'label': 'Lamp', 'room': 'Living Room',
                       'type': 'shelly_plug_gen4', 'host': '192.168.1.145', 'enabled': True}
        self.config = {'commands_enabled': True, 'devices': [self.device],
                       'commands': {'manual_reboot_device_ids': ['lamp']}}
        self.client = create_app(self.config, self.db).test_client()
        self.identity = patch('rems.app.IdentityService.verify', return_value=VerifiedTarget('lamp','shelly:hardware-id','shelly-test','192.168.1.146'))
        self.verify = self.identity.start()
        self.headers = {'Origin': 'http://localhost', 'Content-Type': 'application/json'}

    def tearDown(self):
        self.identity.stop()
        self.tmp.cleanup()

    def post(self, **kwargs):
        return self.client.post('/api/devices/lamp/reboot', json={'confirm': 'lamp'},
                                headers=self.headers, **kwargs)

    def test_no_browser_token_required(self):
        with patch('rems.app.reboot_device') as reboot, patch('rems.app.threading.Thread'):
            response = self.post()
            self.assertEqual(response.status_code, 202)
            reboot.assert_called_once()
            self.assertEqual(reboot.call_args.args[0]['host'], '192.168.1.146')

    def test_missing_origin_denied(self):
        self.assertEqual(self.client.post('/api/devices/lamp/reboot',
                         json={'confirm': 'lamp'}).status_code, 403)

    def test_cross_origin_denied(self):
        self.assertEqual(self.client.post('/api/devices/lamp/reboot',
                         headers={'Origin': 'http://evil.example'},
                         json={'confirm': 'lamp'}).status_code, 403)

    def test_remote_client_denied_by_default(self):
        response = self.client.post('/api/devices/lamp/reboot',
                     environ_base={'REMOTE_ADDR': '192.168.1.90'},
                     headers=self.headers, json={'confirm': 'lamp'})
        self.assertEqual(response.status_code, 403)

    def test_remote_client_allowlisted(self):
        self.config['commands']['trusted_client_ips'] = ['192.168.1.90']
        with patch('rems.app.reboot_device') as reboot, patch('rems.app.threading.Thread'):
            response = self.client.post('/api/devices/lamp/reboot',
                         environ_base={'REMOTE_ADDR': '192.168.1.90'},
                         headers=self.headers, json={'confirm': 'lamp'})
            self.assertEqual(response.status_code, 202)
            reboot.assert_called_once()
            self.assertEqual(reboot.call_args.args[0]['host'], '192.168.1.146')

    def test_disabled_without_master_permission(self):
        for value in (False, None, 'true', 1):
            self.config['commands_enabled'] = value
            self.assertEqual(self.post().status_code, 403)
            self.assertFalse(self.client.get('/api/commands').json['enabled'])
        del self.config['commands_enabled']
        self.assertEqual(self.post().status_code, 403)
        self.verify.assert_not_called()

    def test_confirmation_required(self):
        response = self.client.post('/api/devices/lamp/reboot',
                        headers=self.headers, json={'confirm': 'other'})
        self.assertEqual(response.status_code, 400)

    def test_cooldown_and_audit(self):
        with patch('rems.app.reboot_device') as reboot, patch('rems.app.threading.Thread'):
            self.assertEqual(self.post().status_code, 202)
            self.assertEqual(self.post().status_code, 429)
            reboot.assert_called_once()
            self.assertEqual(reboot.call_args.args[0]['host'], '192.168.1.146')
        audit = self.client.get('/api/command-audit').json
        self.assertEqual(audit[0]['outcome'], 'verifying')

    def test_not_allowlisted(self):
        self.config['commands']['manual_reboot_device_ids'] = []
        self.assertEqual(self.post().status_code, 403)

    def test_rpc_only(self):
        class Response:
            status_code = 200
            def raise_for_status(self):
                pass
        with patch('rems.adapters.shelly.requests.get', return_value=Response()) as get:
            reboot_device(self.device)
            self.assertEqual(get.call_args.args[0],
                             'http://192.168.1.145/rpc/Shelly.Reboot')

    def test_identity_blocked(self):
        self.verify.side_effect = IdentityError('mismatch')
        with patch('rems.app.reboot_device') as reboot, patch('rems.app.threading.Thread') as worker:
            self.assertEqual(self.post().status_code, 409)
            reboot.assert_not_called()
            worker.assert_not_called()
        self.assertEqual(self.client.get('/api/command-audit').json[0]['outcome'], 'identity_blocked')

    def test_disabled_device(self):
        self.device['enabled'] = False
        self.assertEqual(self.post().status_code, 403)
        self.verify.assert_not_called()

    def test_redirect_rejected(self):
        from unittest.mock import Mock
        with patch('rems.adapters.shelly.requests.get', return_value=Mock(status_code=302)) as get:
            with self.assertRaises(ShellyError):
                reboot_device(self.device)
            self.assertFalse(get.call_args.kwargs['allow_redirects'])

    def test_schedule_requires_master_permission(self):
        from rems.operational_contract import Action, ActionRequest, Outcome
        from rems.operational_service import now
        device = {**self.device, 'id': 'shelly-vornado-lv'}
        config = {'devices': [device], 'authoritative_schedule': {'enabled': True, 'device_id': device['id']}}
        app = create_app(config, self.db)
        service = app.extensions['operational_service']
        action = ActionRequest('test', device['id'], Action.SET_RELAY, now(), 'rems-schedule', 'test', relay_on=True)
        assert service.execute(action).outcome is Outcome.BLOCKED
        self.verify.assert_not_called()
        config['commands_enabled'] = True
        assert service.authorize(action, device)
        config['authoritative_schedule']['enabled'] = False
        assert not service.authorize(action, device)
