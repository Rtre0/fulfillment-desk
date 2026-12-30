"""Small local read-through cache, optional loopback Redis. Only call after checking shop access."""
import json,os,time,uuid,threading
from collections import OrderedDict
_client=None
_until=0
_lock=threading.Lock()
_recent=OrderedDict()
def init(c):
    global _prefix
    c.execute('create table if not exists cache_instance(id text primary key)')
    c.execute('insert into cache_instance select ? where not exists(select 1 from cache_instance)',(uuid.uuid4().hex,))
    _prefix='orders:'+c.execute('select id from cache_instance').fetchone()[0]+':'
    c.commit()
def records(c,a):
    global _client,_until
    key=_prefix+f"{a['company']}:{a['id']}:{a['version']}"
    with _lock:
        if key in _recent:
            _recent.move_to_end(key)
            return _recent[key]
    rows=None
    port=os.getenv('ORDER_REDIS_PORT')
    if port and time.monotonic()>=_until:
        try:
            if _client is None:
                import redis
                _client=redis.Redis(host='127.0.0.1',port=int(port),socket_timeout=.15,socket_connect_timeout=.15,
                                   password=os.getenv('ORDER_REDIS_PASSWORD'),decode_responses=True)
            payload=_client.get(key)
            if payload:rows=json.loads(payload)
        except Exception:
            _until=time.monotonic()+60
    if not isinstance(rows,list):
        raw=c.execute('select records from area where id=? and company=? and version=?',(a['id'],a['company'],a['version'])).fetchone()
        if not raw:raise ValueError('订单已更新，请刷新')
        rows=json.loads(raw[0])
        if _client and time.monotonic()>=_until:
            try:_client.setex(key,300,raw[0])
            except Exception:_until=time.monotonic()+60
    with _lock:
        for k in list(_recent):
            if k.rsplit(':',1)[0]==key.rsplit(':',1)[0]:del _recent[k]
        _recent[key]=rows
        while len(_recent)>32:_recent.popitem(last=False)
    return rows

