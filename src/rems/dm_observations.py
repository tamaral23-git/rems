"""Bounded discovery hints and sanitized configuration comparisons."""
import ipaddress
import re
import socket
import struct

IDENTITY = re.compile(r'shelly[a-z0-9-]{1,80}', re.I)

def mqtt_hint(topic, payload):
    import json
    if not topic.endswith('/announce') or len(payload)>8192: return None
    try:
        d=json.loads(payload)
        identity=d.get('id',''); host=d.get('ip','')
        if not IDENTITY.fullmatch(identity): return None
        return identity.lower(), str(ipaddress.IPv4Address(host))
    except (ValueError,TypeError,AttributeError): return None

def changes(before, after, path=''):
    if isinstance(before,dict) and isinstance(after,dict):
        result=[]
        for key in sorted(before.keys()|after.keys()):
            p=f'{path}/{key}'
            if key not in before: result.append({'path':p,'after':after[key],'kind':'added'})
            elif key not in after: result.append({'path':p,'before':before[key],'kind':'removed'})
            else: result.extend(changes(before[key],after[key],p))
        return result
    return [] if before==after else [{'path':path,'before':before,'after':after,'kind':'changed'}]

def mdns_hosts():
    """One bounded DNS-SD query; source IP is only a hint, verified by RPC."""
    name=b'\x07_shelly\x04_tcp\x05local\x00'
    query=struct.pack('!6H',0,0,1,0,0,0)+name+struct.pack('!HH',12,0x8001)
    hosts=set()
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
        sock.settimeout(.35)
        sock.sendto(query,('224.0.0.251',5353))
        for _ in range(16):
            try: data, peer=sock.recvfrom(9000)
            except socket.timeout: break
            if len(data)>=12 and data[2]&128 and peer[1]==5353: hosts.add(peer[0])
    return sorted(hosts)
