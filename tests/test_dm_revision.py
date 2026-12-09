from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from rems.device_management import DeviceManager, can_reuse
from test_device_management import Response


def test_revision_policy():
    now=datetime.now(timezone.utc)
    current=dict(identity='shelly-test',host='192.168.1.4',firmware='1',model='plug',generation=4,revisions={'cfg_rev':1,'schedule_rev':2},revision_uptime=1900)
    prior=dict(current,revision_uptime=1000,configuration_available=True,last_full_inspection_at=(now-timedelta(seconds=900)).isoformat(),last_revision_check_at=(now-timedelta(seconds=900)).isoformat())
    assert can_reuse(prior,current,now)
    for change in ({'revision_uptime':10},{'firmware':'2'},{'host':'192.168.1.5'},{'revisions':{'cfg_rev':1}},{'revisions':{'cfg_rev':2,'schedule_rev':2}}):
        assert not can_reuse(prior,dict(current,**change),now)
    assert not can_reuse(dict(prior,errors=['partial']),current,now)
    assert not can_reuse(dict(prior,last_full_inspection_at=(now-timedelta(days=1)).isoformat()),current,now)


def test_periodic_reuse_and_manual_full(tmp_path):
    m=DeviceManager({'devices':[{'id':'plug','type':'shelly_plug_gen4','host':'192.168.1.4'}]},tmp_path/'raw.db')
    setting={'auto_off_delay':3600}; rev={'cfg_rev':1,'schedule_rev':2,'uptime':1000}; calls=[]
    def get(url,**kwargs):
        method=url.split('/')[-1]; calls.append(method)
        return Response({'Shelly.GetDeviceInfo':{'id':'shelly-test','mac':'ABC','ver':'1'},'Shelly.GetStatus':{'sys':rev},'Shelly.GetConfig':{'switch:0':setting}}[method])
    def probe(periodic=True):
        m.last_probe=0
        return m.probe('192.168.1.4',periodic=periodic)
    with patch('rems.device_management.requests.get',side_effect=get), patch('rems.device_management.inspect_extensions',return_value={'errors':[],'components':{},'schedules':[]}) as ext:
        first=probe(); calls.clear()
        second=probe(); assert calls==['Shelly.GetDeviceInfo','Shelly.GetStatus']; assert ext.call_count==1
        assert second['last_full_inspection_at']==first['last_full_inspection_at']
        setting['auto_off_delay']=7200
        third=probe(False); assert third['configuration']['auto_off_delay']==7200
        rev['cfg_rev']=2; ext.return_value={'errors':['components'],'components':{}}
        fourth=probe(); assert fourth['configuration']==third['configuration']; assert fourth['last_full_inspection_at']==third['last_full_inspection_at']
        assert fourth['configuration_verification']=='full inspection failed or incomplete'
        ext.return_value={'errors':[],'components':{},'schedules':[]}
        assert probe()['configuration_verification']=='full inspection verified'
    import sqlite3
    with sqlite3.connect(m.path) as db: assert db.execute('select count(*) from dm_history').fetchone()[0]==2
