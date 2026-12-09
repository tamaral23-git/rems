from rems.dm_discovery import inspect_extensions, fingerprint, ReadOnlyRPC
import pytest

class RPC:
    def get(self, method, params=None):
        if method=='Shelly.ListMethods': return {'methods':['Switch.Set','Shelly.GetStatus']}
        if method=='Schedule.List': return {'rev':6,'jobs':[{'id':1,'enable':True,'timespec':'0 0 6 * * *','calls':[{'method':'HTTP.Request','params':{'password':'secret'}}]}]}
        offset=params['offset']
        item={'key':'switch:0','config':{'auto_on':True,'password':'secret'}} if offset==0 else {'key':'sys','status':{'cfg_rev':31,'schedule_rev':6,'unixtime':1}}
        return {'offset':offset,'total':2,'cfg_rev':31,'components':[item]}

def test_paginated_sanitized():
    d=inspect_extensions('192.168.1.5',RPC())
    assert not d['errors'] and len(d['components'])==2
    assert d['revisions']['schedule_rev']==6
    assert 'secret' not in str(d)
    assert d['diagnostics']['clock_offset_seconds']<0
    assert d['methods'][0]=='Switch.Set'

def test_inconsistent_page():
    class Bad(RPC):
        def get(self,m,params=None):
            d=super().get(m,params)
            if m=='Shelly.GetComponents' and params['offset']: d['cfg_rev']=32
            return d
    d=inspect_extensions('192.168.1.5',Bad())
    assert 'components' in d['errors'] and not d['components']

def test_no_write():
    with pytest.raises(ValueError): ReadOnlyRPC('192.168.1.5').get('Switch.Set')

def test_fingerprint_order():
    assert fingerprint({'a':1,'b':2})==fingerprint({'b':2,'a':1})
