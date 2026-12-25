import json
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace
import pytest
from rems.sensor_provisioning import SensorProvisioning, ProvisioningError
from rems.dm_interfaces import ConfiguredInventory
from rems.app import create_app, init_db

IDENTITY='shellyhtg3-70af09e419ac'

class Sensor:
    def __init__(self):
        self.id=IDENTITY; self.calls=[]; self.connected=False; self.restart=True; self.fail=False; self.restart_pending=False
        self.current=dict(enable=False,server=None,client_id=IDENTITY,user=None,ssl_ca=None,
            topic_prefix=IDENTITY,rpc_ntf=True,status_ntf=False,use_client_cert=False,enable_rpc=True,enable_control=True)
    def __call__(self,host,method,params=None):
        self.calls.append((host,method))
        if method=='Shelly.GetDeviceInfo': return dict(id=self.id,mac=self.id.split('-')[1],gen=3,app='HTG3')
        if method=='MQTT.GetConfig': return {**self.current,'pass':'never-save-this'}
        if method=='MQTT.GetStatus': return {'connected':self.connected}
        if method=='Sys.GetStatus': return {'restart_required':self.restart_pending}
        if method=='MQTT.SetConfig':
            assert params['config']['pass']=='test-secret'
            self.current.update({k:v for k,v in params['config'].items() if k!='pass'})
            if self.fail: raise ProvisioningError('simulated lost ack')
            return {'restart_required':self.restart}
        if method=='Shelly.Reboot': return {}
        raise AssertionError(method)

@pytest.fixture
def fixture(tmp_path,monkeypatch):
    config={'commands_enabled':True,'devices':[dict(id='br',label='Bedroom HT',room='Bedroom',type='shelly_ht_gen3',host='192.168.1.122',hardware_identity=IDENTITY,mqtt_topic='ShellyTemp-BR')],
            'mqtt':dict(host='127.0.0.1',device_broker='192.168.1.157:1883',username='rems_sensor')}
    manager=SimpleNamespace(config=config,configured=ConfiguredInventory(config),path=tmp_path/'dm.db',raw_path=tmp_path/'raw.db')
    clock=[10000]; sensor=Sensor()
    monkeypatch.setenv('REMS_MQTT_PASSWORD','test-secret')
    return SensorProvisioning(manager,sensor,lambda:clock[0]),sensor,clock

def test_repair_verified_and_secret_free(fixture):
    service,sensor,clock=fixture
    plan=service.inspect('br','192.168.1.123')
    assert plan['repair_needed'] and 'pass' not in plan['current']
    result=service.apply('br',plan['plan'])
    assert result['restart_required'] and sensor.current['server']=='192.168.1.157:1883'
    assert sensor.current['topic_prefix']=='ShellyTemp-BR'
    assert sensor.calls.count(('192.168.1.123','MQTT.SetConfig'))==1
    assert sensor.calls.count(('192.168.1.123','Shelly.Reboot'))==1
    assert 'test-secret' not in json.dumps(service.history('br'))
    assert 'never-save-this' not in json.dumps(service.history('br'))
    assert not service.status('br')['reporting_after_repair']
    with sqlite3.connect(service.manager.path) as db:
        db.execute('CREATE TABLE ht_status(device_id TEXT,payload TEXT)')
        db.execute('INSERT INTO ht_status VALUES(?,?)',('br',json.dumps(dict(identity=IDENTITY,full_status_at=datetime.fromtimestamp(clock[0]+1,timezone.utc).isoformat()))))
    assert service.status('br')['reporting_after_repair']
    with pytest.raises(ProvisioningError): service.apply('br',plan['plan'])

@pytest.mark.parametrize('host',['127.0.0.1','8.8.8.8','http://192.168.1.122','169.254.1.2'])
def test_private_only(fixture,host):
    service,sensor,_=fixture
    with pytest.raises(ProvisioningError): service.inspect('br',host)
    assert not sensor.calls

def test_changed_identity_or_plan_never_dispatch(fixture):
    service,sensor,_=fixture
    p=service.inspect('br','192.168.1.122')['plan']
    sensor.id='shellyhtg3-000000000001'
    with pytest.raises(ProvisioningError): service.apply('br',p)
    assert not any(method=='MQTT.SetConfig' for _,method in sensor.calls)

def test_stale_config_and_disabled_master(fixture):
    service,sensor,_=fixture
    p=service.inspect('br','192.168.1.122')['plan']
    sensor.current['status_ntf']=True
    with pytest.raises(ProvisioningError): service.apply('br',p)
    p=service.inspect('br','192.168.1.122')['plan']
    service.manager.config['commands_enabled']=False
    with pytest.raises(ProvisioningError): service.apply('br',p)
    assert not any(method=='MQTT.SetConfig' for _,method in sensor.calls)

def test_lost_ack_no_reboot_no_retry(fixture):
    service,sensor,_=fixture
    p=service.inspect('br','192.168.1.122')['plan']
    sensor.fail=True
    assert 'incomplete' in service.apply('br',p)['outcome'].lower()
    assert not any(method=='Shelly.Reboot' for _,method in sensor.calls)
    assert service.history('br')[0]['event']=='verification_incomplete'

def test_missing_password_and_expired_inspection(fixture,monkeypatch):
    service,sensor,clock=fixture
    p=service.inspect('br','192.168.1.122')['plan']
    clock[0]+=181
    with pytest.raises(ProvisioningError): service.apply('br',p)
    p=service.inspect('br','192.168.1.122')['plan']
    monkeypatch.delenv('REMS_MQTT_PASSWORD')
    with pytest.raises(ProvisioningError): service.apply('br',p)
    assert not any(method=='MQTT.SetConfig' for _,method in sensor.calls)

def test_healthy_sensor_no_write(fixture):
    service,sensor,_=fixture
    sensor.current.update(service.desired('br')); sensor.connected=True
    p=service.inspect('br','192.168.1.122')
    assert not p['repair_needed']
    assert 'already' in service.apply('br',p['plan'])['outcome']
    assert not any(method=='MQTT.SetConfig' for _,method in sensor.calls)

def test_tls_not_downgraded(fixture):
    service,sensor,_=fixture
    sensor.current['ssl_ca']='ca.pem'
    with pytest.raises(ProvisioningError): service.inspect('br','192.168.1.122')

def test_http_access_boundaries(fixture,tmp_path):
    service,sensor,_=fixture
    db=tmp_path/'app.db';init_db(db)
    app=create_app(service.manager.config,db)
    app.extensions['sensor_provisioning'].call=sensor
    c=app.test_client(); url='/api/device-management/sensor-provisioning?device_id=br'
    body=dict(device_id='br',action='inspect',host='192.168.1.122')
    assert c.post(url,json=body).status_code==403
    assert c.post(url,json=body,headers={'Origin':'http://invalid'}).status_code==403
    assert c.post(url,json=body,headers={'Origin':'http://localhost'},environ_overrides={'REMOTE_ADDR':'192.168.1.10'}).status_code==403
    assert c.post(url,json={**body,'device_id':'other'},headers={'Origin':'http://localhost'}).status_code==400
    assert c.post(url,json=body,headers={'Origin':'http://localhost'}).status_code==200

def test_existing_config_pending_restart_does_not_rewrite_password(fixture,monkeypatch):
    service,sensor,_=fixture
    sensor.current.update(service.desired('br')); sensor.restart_pending=True
    monkeypatch.delenv('REMS_MQTT_PASSWORD')
    p=service.inspect('br','192.168.1.122')
    assert p['restart_only']
    assert service.apply('br',p['plan'])['restart_required']
    assert not any(method=='MQTT.SetConfig' for _,method in sensor.calls)
    assert ('192.168.1.122','Shelly.Reboot') in sensor.calls
