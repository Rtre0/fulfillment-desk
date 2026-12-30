import subprocess,ipaddress

import os,sqlite3,json,hashlib,hmac,secrets,time,html,uuid,sys
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import parse_qs,urlsplit
from contextlib import closing
base=Path(__file__).resolve().parent
folder=Path(os.getenv('ORDER_DB',Path(os.getenv('LOCALAPPDATA',str(base)))/'FulfillmentDesk'))
folder.mkdir(exist_ok=True,parents=True)
db=folder/'orders.sqlite'
port=int(os.getenv('ORDER_PORT','18726'))
host='127.0.0.1:'+str(port)
def conn():
 c=sqlite3.connect(db,timeout=8);c.row_factory=sqlite3.Row;return c
with closing(conn()) as c:
 c.executescript("""
 CREATE TABLE IF NOT EXISTS company(id INTEGER PRIMARY KEY,name TEXT UNIQUE NOT NULL);
 CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,name TEXT UNIQUE COLLATE NOCASE,salt BLOB,pw BLOB,role TEXT,company INTEGER,enabled INTEGER DEFAULT 1);
 CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,uid INTEGER,expiry INTEGER);
 CREATE TABLE IF NOT EXISTS area(id INTEGER PRIMARY KEY,company INTEGER,business TEXT,shop TEXT,owner INTEGER,version INTEGER DEFAULT 0,records TEXT DEFAULT '[]',rates TEXT DEFAULT '[]',UNIQUE(company,shop));
 CREATE TABLE IF NOT EXISTS trash(kind TEXT,ref INTEGER,name TEXT,company INTEGER,primary key(kind,ref));
 CREATE TABLE IF NOT EXISTS dxm(id INTEGER PRIMARY KEY AUTOINCREMENT,company INTEGER,alias TEXT,profile TEXT UNIQUE,opened INTEGER,UNIQUE(company,alias));
 CREATE TABLE IF NOT EXISTS binding(area INTEGER PRIMARY KEY,account INTEGER,external TEXT,UNIQUE(account,external));
 CREATE TABLE IF NOT EXISTS imports(area INTEGER,ts INTEGER,actor INTEGER,account INTEGER,added INTEGER,changed INTEGER);
 CREATE TABLE IF NOT EXISTS failures(t INTEGER);
 """)
import dxm_sync,order_cache,order_flow
with closing(conn()) as setup:
 dxm_sync.init(setup)
 order_cache.init(setup)
 order_flow.init(setup)
 with setup:
  setup.execute("begin immediate")
  dxm_sync.fill_existing(setup)
def password(p,s):return hashlib.pbkdf2_hmac('sha256',p.encode(),s,600000)
def esc(s):return html.escape(str(s))
def check(ok,msg='无权访问此业务'):
 if not ok:raise ValueError(msg)
def field(label,name,typ='text'):
 return f'<label>{label}<input required maxlength="100" type="{typ}" name="{name}"></label>'
def form(cmd,inside,title):
 return f'<form method="post" action="/"><input type="hidden" name="cmd" value="{cmd}">{inside}<button>{title}</button></form>'
def picker(name,items):
 return '<select required name="'+name+'">' + ''.join(f'<option value="{i}">{esc(label)}</option>' for i,label in items)+'</select>'
def page(body):
 return '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>发货管理 · 工作区</title><style>
 *{box-sizing:border-box}body{margin:40px auto;background:#f5f5f7;color:#1d1d20;max-width:990px;padding:0 18px;font:15px/1.6 system-ui}section{background:white;border-radius:20px;padding:22px;margin:18px 0}form,.row{display:flex;gap:10px;flex-wrap:wrap;align-items:end;margin:8px 0}h2,h3{margin:0 0 12px}label,small{font-size:13px;color:#565660}input,button,select,a{display:block;border:0;border-radius:11px;padding:11px 14px;font:inherit;background:#eeeef3;max-width:100%;color:inherit}input{min-width:150px;font-size:15px}a,button{cursor:pointer;text-decoration:none;background:#006add;color:white;font-size:14px}a:hover,button:hover{background:#0056ad}.row{align-items:center;justify-content:space-between;border-bottom:1px solid #ededf1;padding:9px 0}.row button{background:#e9eff8;color:#005bbb}a{width:fit-content}p{color:#51515c}.login{max-width:450px;margin:13vh auto}.login form,.login input,.login button{width:100%}.login label{width:100%}.login button{margin-top:12px}b{overflow-wrap:anywhere}form.danger button{background:#fff0ef;color:#ac2323}.login .remember{display:flex;align-items:center;gap:8px}.login input[type=checkbox]{width:18px;min-width:18px;height:18px;margin:0;accent-color:#006add}summary{cursor:pointer;font-weight:600}details{margin:14px 0;background:#f6f7fa;border-radius:14px;padding:14px}h3{margin-top:24px}.bound,.unbound{display:inline-block;padding:3px 10px;border-radius:8px;background:#e6f5ef;color:#176243}.unbound{background:#fff2d9;color:#804908}.source{background:#fff;margin:6px 0;border-radius:12px;padding:10px}.source small{display:block}.row a{border-radius:18px;padding:8px 16px}.source button{font-weight:600}input{max-width:100%}label{max-width:100%}@media(prefers-color-scheme:dark){body{background:#151517;color:#f7f7fa}section,.source{background:#232327}details,select,input,textarea{background:#323238;color:#eee}label,small,p{color:#c5c5cf}.row{border-color:#424247}} </style>'''+body+'</html>'
def source_for(c,a):
 return c.execute('select b.account,b.external,d.alias from binding b join dxm d on d.id=b.account where b.area=? and d.company=?',(a['id'],a['company'])).fetchone()
def allowed(u,a):
 return a and (u['role']=='总管理员' or u['company']==a['company'] and (u['role']=='公司管理员' or a['owner']==u['id']))
def removal(cmd,hidden,title,warning):
 return form(cmd,hidden,title).replace('<form ',f'<form class="danger" onsubmit="return confirm(this.dataset.warning)" data-warning="{esc(warning)}" ')
def desk(c,u,remote=False):
 root=u['role']=='总管理员';admin=u['role']!='员工'
 companies=c.execute('select * from company where (? or id=?) and id not in (select ref from trash where kind=\'company\')',(root,u['company'])).fetchall()
 users=c.execute('select * from users where (? or company=?) and id not in (select ref from trash where kind=\'user\')',(root,u['company'])).fetchall()
 out='<a href="/">← 采购发货</a><div class="row"><h2>发货管理 · '+('子账号管理' if admin else '我的店铺')+'</h2><b>'+esc(u['name'])+' · '+u['role']+'</b>'+form('logout','','退出登录')+'</div>'
 if root:out+='<section>'+form('company',field('公司名称','name'),'新增公司')+'</section>'
 if root and not companies:out+='<section><h3>子账号与店铺</h3><p>先新增公司，再创建员工子账号。每个店铺只能指定一名负责人，员工可以管理多个店铺。</p></section>'
 for co in companies:
  i=co['id'];hidden=f'<input type="hidden" name="company" value="{i}">'
  staff=[(x['id'],x['name']) for x in users if x['company']==i and x['role']=='员工' and x['enabled']]
  out+='<section><div class="row"><h2>'+esc(co['name'])+'</h2>'
  if root:out+=removal('removecompany',hidden,'删除公司','将公司「'+co['name']+'」及所属账号和店铺移入回收站，所有下属账号将退出。订单保留。确认删除？')
  out+='</div>'
  if admin:
   out+='<details><summary>子账号管理 · 店铺分配</summary>'+form('user',hidden+field('登录名','name')+field('子账号密码（至少 12 位）','pass','password')+picker('role',[(r,r) for r in (['员工','公司管理员'] if root else ['员工'])]),'创建子账号')
   for x in users:
    if x['company']==i and (root or x['role']=='员工'):
     out+='<div class="row"><b>'+esc(x['name'])+' · '+x['role']+'</b>'+form('toggle',hidden+f'<input type="hidden" name="uid" value="{x["id"]}">','停用' if x['enabled'] else '启用')+removal('removeuser',hidden+f'<input type="hidden" name="uid" value="{x["id"]}">','删除员工' if x['role']=='员工' else '删除管理员','删除账号「'+x['name']+'」并退出登录？名下店铺将改为待分配，订单保留。')+'</div>'
   if staff:out+=form('area',hidden+field('业务名称','business')+'<label>店铺名称或编号（每行一家）<textarea style="display:block;border:1px solid #ccc;border-radius:10px;padding:9px" required name="shop"></textarea></label>'+picker('owner',staff),'分配店铺')
   else:out+='<p>请先创建员工账号，再按业务分配店铺。</p>'
   out+='</details>'
  areas=[a for a in c.execute('select id,company,business,shop,owner from area where company=?',(i,)) if allowed(u,a)]

  if not areas and not admin:out+='<p>尚未分配店铺，请联系管理员。</p>'
  accounts=[(v['id'],v['alias']) for v in c.execute('select id,alias from dxm where company=?',(i,))] if admin else []
  if admin:
   out+=f'<details><summary>店小秘账号池 · {len(accounts)} 个</summary><a href="/#sync">打开账号池</a><p><a href="/#stores">添加店铺并分配员工</a>下方可单独登记店小秘登录名，每行一个。每个 DX 编号使用一个独立 Chrome 资料目录，请在对应窗口登录并核对店铺。启动时间不代表登录状态。</p>'
   out+=form('pool',hidden+'<textarea required name="aliases" placeholder="例如 日本站 01" rows="3" style="border:1px solid #bbb;border-radius:12px;padding:10px"></textarea>','仅登记账号')
   for aid,alias in accounts:
    stores=[x[0] for x in c.execute('select shop from area join binding on area.id=binding.area where company=? and account=?',(i,aid))]
    out+='<div class="row source"><div><small>DX-'+str(aid)+'</small><b>'+esc(alias)+'</b></div><small>'+esc('、'.join(stores) or '未绑定店铺')+'</small>'
    stamp=c.execute("select datetime(opened,'unixepoch','localtime') from dxm where id=?",(aid,)).fetchone()[0]
    if root:out+='<small>'+('上次启动请求 '+stamp if stamp else '尚未启动')+'</small>'
    out+='<small>请在主机打开专用 Chrome</small>' if remote else form('browser',hidden+f'<input type="hidden" name="account" value="{aid}">','打开专用 Chrome')
    if not stores:out+=removal('droppool',hidden+f'<input type="hidden" name="account" value="{aid}">','移除别名','确认移除此未绑定别名？专用 Chrome 资料仍保留在本机，请先在官网退出登录。')
    out+='</div>'
   out+='</details>'
  out+=f'<h3>我的店铺 · {len(areas)} 个</h3>'
  for a in areas:
   who=next((x['name'] for x in users if x['id']==a['owner']),'待分配')
   out+='<div class="row"><b>'+esc(a['business'])+'　/　'+esc(a['shop'])+'</b><small>'+esc(who)+'</small>'
   if admin and staff:out+=form('assign',hidden+f'<input type="hidden" name="area" value="{a["id"]}">'+picker('owner',sorted(staff,key=lambda x:x[0]!=a['owner'])),'变更负责人')
   out+=f'<a href="/orders?id={a["id"]}">采购发货</a></div>'
   if admin and accounts:
    link=c.execute('select * from binding where area=?',(a['id'],)).fetchone()
    opts=[(0,'未绑定')]+[(n,'DX-'+str(n)+' · '+alias) for n,alias in accounts]
    if link:opts.sort(key=lambda pair:pair[0]!=link['account'])
    ext=link['external'] if link else a['shop']
    out+=form('bind',hidden+f'<input type="hidden" name="area" value="{a["id"]}"><label>来源账号'+picker('account',opts)+f'</label><label>导出表中的店铺名称<input name="external" value="{esc(ext)}"></label>','保存绑定')
   bound=source_for(c,a)
   if bound:out+=f'<small class="bound">DX-{bound["account"]} · {esc(bound["external"])}</small> '
   else:out+='<small class="unbound">待绑定 · 可手动登记</small> '
   last=c.execute("select datetime(ts,'unixepoch','localtime'),added,changed from imports where area=? and account=? and actor<>0 order by rowid desc limit 1",(a['id'],bound['account'])).fetchone() if bound else None
   if last:out+=f'<small>最近导入 {last[0]}　新增 {last[1]}　更新 {last[2]}</small>' 
  out+='</section>'
 if admin:
  out+='<section><details><summary>回收站</summary>'
  for z in c.execute("select * from trash order by kind,ref"):
   if z['kind']=='company' and not root:continue
   if z['kind']=='user':
    x=c.execute("select role from users where id=?",(z['ref'],)).fetchone()
    if not root and (z['company']!=u['company'] or x['role']!='员工'):continue
    if not any(co['id']==z['company'] for co in companies):continue
   info=f'<input type="hidden" name="company" value="{z["company"]}"><input type="hidden" name="uid" value="{z["ref"]}">'
   out+='<div class="row"><b>'+('公司' if z['kind']=='company' else '账号')+' · '+esc(z['name'])+'</b>'+form('restore'+z['kind'],info,'恢复')+'</div>'
  out+='<small>同名已占用时无法恢复。单独恢复的员工需重新启用和分配店铺。</small></details></section>'
 return page(out+'<section><details><summary>修改我的密码</summary>'+form('password',field('当前密码','old','password')+field('新密码（至少 12 位）','pass','password'),'修改密码并退出')+'</details></section>')
def home(c,u,remote,only=None,site=None):
 shops=[]
 for a in c.execute("select a.id,a.company,a.owner,a.business,a.shop,a.version,a.rates,co.name as cname from area a join company co on co.id=a.company where co.id not in (select ref from trash where kind='company') order by co.name,a.shop"):
  if not allowed(u,a):continue
  link=source_for(c,a)
  logs=[dict(row) for row in c.execute("select datetime(ts,'unixepoch','localtime') as stamp,added,changed from imports where area=? and account=? and actor<>0 order by rowid desc limit 10",(a['id'],link['account']))] if link else []
  item=dict(aid=a['id'],company=a['company'],source=f"DX-{link['account']}" if link else '',external=link['external'] if link else '',shop=a['shop'],title=' / '.join([a['cname'],a['business'],a['shop']]),logs=logs,version=a['version'])
  if only is None or only==a['id']:item.update(records=order_cache.records(c,a),rates=json.loads(a['rates']))
  shops.append(item)
 current=next((v for v in shops if v['aid']==only),None) if only else None
 if only:check(current)
 ctx=dict(current or dict(title=f'全部店铺 · {len(shops)} 家',records=[],rates=[],logs=[],all=True))
 ctx.update(sync24=True,shops=shops,manager=u['role']!='员工',uid=u['id'],user=u['name'],remote=remote)
 doc=(base/'orders.html').read_text(encoding='utf8')
 return doc.replace('/*WORKSPACE*/','window.team='+json.dumps(ctx).replace('<',chr(92)+'u003c')+';')
import re,base64,threading
slots=threading.BoundedSemaphore(2)
kinds=['采购发票','采购单截图','转账凭证','发货单','签收单','货代发票','清关报税']
def track_public(code):
    if not re.fullmatch('[A-Za-z0-9-]{6,40}',code):raise ValueError('请检查单号')
    if not slots.acquire(False):raise ValueError('查件繁忙，请稍后重试')
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            try:b=p.chromium.launch(channel='msedge')
            except Exception:b=p.chromium.launch(channel='chrome')
            try:
                page=b.new_page(is_mobile=True,viewport={'width':390,'height':840})
                page.goto('https://m.kuaidi100.com/result.jsp?nu='+code,wait_until='domcontentloaded',timeout=14000)
                page.wait_for_function(r"""()=>/20\d\d[-/.]\d{1,2}[-/.]\d{1,2}\s+\d\d:\d\d/.test(document.body.innerText)""",timeout=9000)
                return parse_path(page.locator('body').inner_text())
            finally:b.close()
    except Exception:raise ValueError('未获取到可核实的轨迹，请打开查件页核对或手动补录')
    finally:slots.release()
def parse_path(text):
    events=[]
    for y,m,d,t,info in re.findall(r'(20\d\d)[-/.](\d{1,2})[-/.](\d{1,2})\s+(\d\d:\d\d)(?::\d\d)?\s+([^\n]{2,380})',text):
        if re.search('揽|收件|到达|发出|转运|快递|运输|签收|派送|投递|已送达|配送|物流|出库|退回|包裹|离开',info):
            events.append((f'{y}-{m.zfill(2)}-{d.zfill(2)} {t}',info.strip()))
    if not events:raise ValueError()
    events.sort(reverse=True)
    when,info=events[0]
    done=bool(re.search('已签收|签收成功|已送达|已妥投',info)) and not re.search('未签收|拒收|异常|退回|如已签收',info)
    return dict(domTime=when,domInfo=info,domState='已完成' if done else '运输中',path=[' '.join(e) for e in events[:60]])
def order_tools(self,c,u,path,post,raw):
    check(u)
    q=parse_qs(path.query)
    aid=int(q['id'][0]);key=q['key'][0]
    a=c.execute('select * from area where id=?',(aid,)).fetchone()
    check(allowed(u,a) and not c.execute("select 1 from trash where kind='company' and ref=?",(a['company'],)).fetchone())
    row=next((x for x in json.loads(a['records']) if x['key']==key),None)
    check(row)
    if path.path=='/track-dom':
        check(not post and self.headers.get('X-Order-Query')=='1')
        code=q['code'][0]
        check(code in [row.get('dom')]+[x.get('dom') for x in row.get('extras',[])])
        try:result=track_public(code)
        except ValueError as ex:result=dict(error=str(ex))
        return self.send(json.dumps(result),kind='application/json')
    if post:
        v=json.loads(raw)
        check(v['kind'] in kinds and isinstance(v['name'],str) and 0<len(v['name'])<=180)
        body=base64.b64decode(v['body'],validate=True)
        check(len(body)<=5242880 and body.startswith((b'%PDF-',b'\xff\xd8\xff',b'\x89PNG\r\n\x1a\n')))
        c.execute('insert into evidence(area,oid,kind,name,body) values(?,?,?,?,?)',(aid,key,v['kind'],v['name'],body))
    if 'file' in q:
        item=c.execute('select body from evidence where area=? and oid=? and id=?',(aid,key,int(q['file'][0]))).fetchone()
        check(item)
        result=base64.b64encode(item[0]).decode()
    else:result=[dict(x) for x in c.execute('select id,name,kind from evidence where area=? and oid=? order by id desc',(aid,key))]
    return self.send(json.dumps(result),kind='application/json')

with closing(conn()) as c,c:
 c.execute('create table if not exists evidence(id integer primary key,area integer,oid text,kind text,name text,body blob)')
 c.execute('create index if not exists evidence_lookup on evidence(area,oid)')
class Handler(BaseHTTPRequestHandler):
 remote=False
 origin='http://'+host
 cookie_name='ordersid'
 timeout=25
 def log_message(self,*a):pass
 def send(self,body='',status=200,token=None,kind='text/html',remember=False):
  raw=body.encode()
  compressed=len(raw)>64000 and 'gzip' in self.headers.get('Accept-Encoding','') and 'window.team=' in body
  if compressed:
   import gzip
   raw=gzip.compress(raw,compresslevel=2)
  self.send_response(status)
  if compressed:self.send_header('Content-Encoding','gzip');self.send_header('Vary','Accept-Encoding')
  self.send_header('Content-Type',kind+'; charset=utf-8');self.send_header('Cache-Control','no-store')
  self.send_header('X-Frame-Options','DENY');self.send_header('Referrer-Policy','same-origin')
  if status==303:self.send_header('Location',getattr(self,'redirect','/'))
  if token is not None:self.send_header('Set-Cookie',self.cookie_name+'='+token+'; HttpOnly; SameSite=Strict; Path=/'+('; Secure' if self.remote else '')+('; Max-Age=2592000' if remember else '; Max-Age=0' if not token else ''))
  self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
 def do_GET(self):
  try:
   check(self.headers.get_all('Host')==[urlsplit(self.origin).netloc])
   check(not self.headers.get_all('Transfer-Encoding') and len(self.headers.get_all('Content-Length',[]))<=1)
   with closing(conn()) as c, c:
    if self.command=='POST':
     check(self.headers.get_all('Origin')==[self.origin],'无法验证表单来源，请重新打开工作区后再提交。')
     c.execute('begin immediate')
    self.run_req(c)
  except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as e:
   msg=str(e) if type(e)==ValueError else '名称重复或数据格式错误'
   self.send(page('<section>'+esc(msg)+'<br><a href="/">返回工作区</a></section>'),403)
 do_POST=do_GET
 def run_req(self,c):
  post=self.command=='POST';path=urlsplit(self.path);now=int(time.time())
  sid=dict(x.strip().partition('=')[::2] for x in self.headers.get('Cookie','').split(';')).get(self.cookie_name,'')
  if self.remote:sid='remote:'+self.origin+'/'+sid
  elif sid.startswith('remote:'):sid=''
  u=c.execute('select users.* from users join sessions on users.id=sessions.uid where token=? and expiry>? and enabled=1 and not exists(select 1 from trash where (kind=\'company\' and ref=users.company) or (kind=\'user\' and ref=users.id))',(sid,now)).fetchone()
  length=int(self.headers.get('Content-Length',0));check(0<=length<=16000000)
  raw=self.rfile.read(length).decode() if post else ''
  if path.path=='/new-store':
   check(post and u and not self.remote and length<4096 and u['role'] in ('总管理员','公司管理员'))
   spec=json.loads(raw)
   check(isinstance(spec,dict) and spec.get('uid')==u['id'])
   co=int(spec['company']);employee=int(spec['owner'])
   check(u['role']=='总管理员' or co==u['company'])
   check(c.execute("select 1 from company where id=? and not exists(select 1 from trash where kind='company' and ref=?)",(co,co)).fetchone())
   check(c.execute("select 1 from users where enabled=1 and role='员工' and company=? and id=?",(co,employee)).fetchone())
   shop=spec['shop'].strip();business=spec['business'].strip()
   check(0<len(shop)<=100 and 0<len(business)<=100)
   acct=int(spec.get('account') or 0)
   if not acct:
    login=spec['login'].strip()
    check(0<len(login)<=80 and not any(x in login for x in '\n\r\t=;'))
    check(not c.execute('select 1 from dxm where company=? and alias=? collate nocase',(co,login)).fetchone())
    acct=c.execute('insert into dxm(company,alias,profile) values(?,?,?)',(co,login,str(uuid.uuid4()))).lastrowid
   check(c.execute('select 1 from dxm where company=? and id=?',(co,acct)).fetchone())
   area=c.execute('insert into area(company,business,shop,owner) values(?,?,?,?)',(co,business,shop,employee)).lastrowid
   c.execute('insert into binding values(?,?,?)',(area,acct,shop))
   dxm_sync.reply(c,u,dict(action='login',ids=[acct]),False)
   c.commit()
   return self.send(json.dumps({'account':acct,'area':area}),kind='application/json')
  if path.path=='/health' and not self.remote and not post:return self.send('orders-flow-15',kind='text/plain')
  if path.path=='/flow':
   check(post and u and length<18000)
   try:
    spec=json.loads(raw)
    check(isinstance(spec,dict) and spec.get('uid')==u['id'] and isinstance(spec.get('op'),str))
    if spec['op']=='logs':
     result=dict(jobs=[dict(j) for j in c.execute('''select f.oid,f.shop,f.pkg,f.stamp,f.state,f.op,f.note from flow f
        join area a on f.area=a.id join binding b on b.area=a.id and b.account=f.account and b.external=f.shop
        join dxm d on d.id=b.account and d.company=a.company
        where (?='总管理员' or (a.company=? and (?='公司管理员' or a.owner=?)))
        and (? is null or a.id=?) and not exists(select 1 from trash where kind='company' and ref=a.company)
        order by f.id desc limit 80''',(u['role'],u['company'],u['role'],u['id'],spec.get('area'),spec.get('area')))])
    else:result=order_flow.reply(c,u,spec)
    c.commit()
   except order_flow.Stop as ex:
    c.rollback()
    result=dict(error=str(ex))
   except sqlite3.IntegrityError:
    c.rollback()
    result=dict(error='任务已存在，请等待回读')
   return self.send(json.dumps(result),kind='application/json')
  if path.path=='/sync24':
   check(post and u and length<10000)
   spec=json.loads(raw)
   check(isinstance(spec,dict) and spec.get('uid')==u['id'])
   result=dxm_sync.reply(c,u,spec,self.remote)
   c.commit()
   return self.send(json.dumps(result),kind='application/json')
  if path.path in ('/evidence','/track-dom'):return order_tools(self,c,u,path,post,raw)
  if path.path=='/orders':
   check(u)
   aid=int(parse_qs(path.query)['id'][0]);a=c.execute('select * from area where id=?',(aid,)).fetchone();check(allowed(u,a))
   check(not c.execute("select 1 from trash where kind='company' and ref=?",(a['company'],)).fetchone())
   link=source_for(c,a)
   if post:
    v=json.loads(raw);check(v['uid']==u['id'] and v['version']==a['version'],'版本冲突，请刷新')
    check(isinstance(v['records'],list) and isinstance(v['rates'],list))
    for r in v['records']:
     check(isinstance(r,dict) and str(uuid.UUID(r['key']))==r['key'] and isinstance(r['id'],str))
     check(isinstance(r.get('extras',[]),list) and all(isinstance(x,dict) and isinstance(x.get('dom'),str) for x in r.get('extras',[])))
     for f in ['qty','rate','amount','fee','cost','net','freight']:
      check(r.get(f) in ('',None) or type(r[f]) in (float,int))
    if link and not v.get('dxmImport'):
     previous={r['key']:r for r in json.loads(a['records']) if r.get('pkg')}
     rows={r['key']:r for r in v['records']}
     check(len(rows)==len(v['records']) and previous.keys()<=rows.keys(),'订单发生变化，请重新核对')
     for k,r in previous.items():
      check(all((rows[k].get(f) or '')==(r.get(f) or '') for f in ('pkg','id','sku','qty','time','status','track','stage','carrier','deliverBy','dxmSource')),'店小秘字段请使用处理面板更改')
    if v.get('dxmImport'):
     check(link and v.get('source')==f"DX-{link['account']}" and v.get('external')==link['external'],'店铺来源已变更，请刷新后重新核对')
     check(v['rates']==json.loads(a['rates']),'运费规则已变化')
     check(len(v['records'])==len({r['id'] for r in v['records']}),'订单号重复')
     old={r['id']:r for r in json.loads(a['records'])}
     new={r['id']:r for r in v['records']}
     check(old.keys()<=new.keys())
     for k in old:
      check(all(old[k].get(f)==new[k].get(f) for f in ('key','cost','freight','dom','domState','domInfo','domTime','domQuery','fee','invoice','original','length','width','height','weight','note','net','memo','auto','method')))
      check(not (old[k].get('status')=='已发货' and new[k].get('status')=='待发货'),'已发货订单不能通过导入退回')
      check(not (old[k].get('status')=='已取消' and new[k].get('status')!='已取消'),'已取消订单不能自动恢复')
     c.execute("insert into imports values(?,?,?,?,?,?)",(aid,now,u['id'],link[0] if link else None,len(new)-len(old),sum(old[k]!=new[k] for k in old)))
    c.execute('update area set version=version+1,records=?,rates=? where id=?',(json.dumps(v['records']),json.dumps(v['rates']),aid))
    c.commit();return self.send('OK',kind='text/plain')
   return self.send(home(c,u,self.remote,aid,self.origin))
  check(path.path=='/')
  first=not c.execute('select 1 from users').fetchone()
  check(not (self.remote and first),'请在主机完成首次设置。')
  if not post:
   if u:
    if path.query=='manage=1':return self.send(desk(c,u,self.remote))
    return self.send(home(c,u,self.remote,site=self.origin))
   title='首次创建总管理员' if first else '发货管理 · 账号登录'
   return self.send(page('<section class="login"><h2>'+title+'</h2>'+form('init' if first else 'login',field('账号','name').replace('<input ','<input autocomplete="username" ')+field('密码（至少 12 位）','pass','password').replace('<input ','<input minlength="12" autocomplete="'+('new-password' if first else 'current-password')+'" ')+('' if first else '<label class="remember"><input type="checkbox" name="remember" value="1">记住登录 30 天（仅限私人设备）</label>'),title)+'</section>'))
  d={k:v[0] for k,v in parse_qs(raw).items()};cmd=d['cmd'];name=d.get('name','').strip();pw=d.get('pass','')
  if cmd=='login':
   c.execute('delete from failures where t<?',(now-60,));check(c.execute('select count(*) from failures').fetchone()[0]<10,'请稍后再试')
   x=c.execute('select * from users where name=? and enabled=1 and not exists(select 1 from trash where (kind=\'company\' and ref=users.company) or (kind=\'user\' and ref=users.id))',(name,)).fetchone()
   if not x or not hmac.compare_digest(password(pw,x['salt']),x['pw']):
    c.execute('insert into failures values(?)',(now,));return self.send(page('账号或密码有误，或账号已停用。<a href="/">返回登录</a>'),403)
   remember=d.get('remember')=='1';token=secrets.token_hex(32)
   stored='remote:'+self.origin+'/'+token if self.remote else token
   c.execute('delete from sessions where token=? or expiry<=?',(sid,now))
   c.execute('insert into sessions values(?,?,?)',(stored,x['id'],now+(2592000 if remember else 28800)))
   return self.send('',303,token,remember=remember)
  if cmd=='init':check(first,'管理员已创建，请返回工作区登录。')
  else:
   check(u)
   if cmd=='logout':
    c.execute('delete from sessions where token=?',(sid,));return self.send('',303,'')
   if cmd=='password':
    check(len(pw)>=12 and hmac.compare_digest(password(d['old'],u['salt']),u['pw']),'密码校验失败')
    salt=secrets.token_bytes(16);c.execute('update users set pw=?,salt=? where id=?',(password(pw,salt),salt,u['id']));c.execute('delete from sessions where uid=?',(u['id'],));return self.send('',303,'')
   root=u['role']=='总管理员'
   self.redirect='/?manage=1'
   if cmd=='restorecompany':
    check(root);co=int(d['company'])
    z=c.execute("select name from trash where kind='company' and ref=?",(co,)).fetchone();check(z)
    c.execute("update company set name=? where id=?",(z['name'],co));c.execute("delete from trash where kind='company' and ref=?",(co,));return self.send('',303)
   if cmd=='company':
    check(root and name);c.execute('insert into company(name) values(?)',(name,));return self.send('',303)
   co=int(d['company'])
   if cmd=='browser' and u['role']=='员工':
    check(co==u['company'] and c.execute('select 1 from area a join binding b on a.id=b.area where a.owner=? and a.company=? and b.account=?',(u['id'],co,int(d['account']))).fetchone())
   else:check((root or u['role']=='公司管理员' and u['company']==co) and c.execute('select 1 from company where id=?',(co,)).fetchone())
   check(not c.execute("select 1 from trash where kind='company' and ref=?",(co,)).fetchone())
   if cmd=='browser':
    check(not self.remote and ipaddress.ip_address(self.client_address[0]).is_loopback)
    aid=int(d['account'])
    entry=c.execute('select profile from dxm where id=? and company=?',(aid,co)).fetchone()
    check(entry)
    dxm_sync.reply(c,u,dict(action='login',ids=[aid]),False)
    return self.send('',303)
   if cmd=='pool':
    aliases=[t.strip() for t in d['aliases'].splitlines() if t.strip()]
    check(aliases and all(len(t)<=80 and not any(ch in t for ch in ('\\t','=', ';')) for t in aliases),'请输入有效的账号别名')
    used={x[0].casefold() for x in c.execute('select alias from dxm where company=?',(co,))}
    check(len({t.casefold() for t in aliases})==len(aliases) and all(t.casefold() not in used for t in aliases),'已有同名账号，请直接打开。')
    c.executemany('insert into dxm(company,alias,profile) values(?,?,?)',[(co,t,str(uuid.uuid4())) for t in aliases]);return self.send('',303)
   if cmd=='droppool':
    try:dxm_sync.session.remove(c,folder,co,int(d['account']))
    except dxm_sync.Problem as ex:raise ValueError(str(ex))
    except OSError:raise ValueError('配置目录占用或无法清理，请关闭窗口后重试')
    return self.send('',303)
   if cmd=='bind':
    aid=int(d['area']);acc=int(d['account'])
    check(c.execute('select 1 from area where id=? and company=?',(aid,co)).fetchone())
    c.execute('delete from binding where area=?',(aid,))
    if acc:
     ext=d.get('external','').strip()
     check(ext and c.execute('select 1 from dxm where id=? and company=?',(acc,co)).fetchone())
     c.execute('insert into binding values(?,?,?)',(aid,acc,ext))
    c.execute('update area set version=version+1 where id=?',(aid,));return self.send('',303)
   if cmd=='removecompany':
    check(root)
    c.execute("insert into trash select 'company',id,name,id from company where id=?",(co,))
    c.execute('update company set name=? where id=?',(secrets.token_hex(24),co))
    c.execute('delete from sessions where uid in (select id from users where company=?)',(co,))
    return self.send('',303)
  if cmd in ('init','user'):
   check(name and len(pw)>=12,'账号不能为空，密码至少 12 位')
   role='总管理员' if first else d['role'];check(first or role=='员工' or root and role=='公司管理员')
   salt=secrets.token_bytes(16);c.execute('insert into users(name,salt,pw,role,company) values(?,?,?,?,?)',(name,salt,password(pw,salt),role,None if first else co))
  elif cmd in ('toggle','removeuser','restoreuser'):
   x=c.execute('select * from users where id=? and company=?',(int(d['uid']),co)).fetchone();check(x and (root or x['role']=='员工'))
   uid=x['id']
   z=c.execute("select name from trash where kind='user' and ref=?",(uid,)).fetchone()
   if cmd=='restoreuser':
    check(z);c.execute('update users set name=?,enabled=0 where id=?',(z['name'],uid));c.execute("delete from trash where kind='user' and ref=?",(uid,));return self.send('',303)
   check(not z)
   if cmd=='removeuser':
    c.execute("insert into trash values('user',?,?,?)",(uid,x['name'],co))
    c.execute("update users set enabled=0,name=? where id=?",(secrets.token_hex(24),uid))
    c.execute('update area set owner=0,version=version+1 where owner=? and company=?',(uid,co))
    c.execute('delete from sessions where uid=?',(uid,));return self.send('',303)
   c.execute('update users set enabled=1-enabled where id=?',(x['id'],));c.execute('delete from sessions where uid=?',(x['id'],))
  elif cmd in ('area','assign'):
   owner=int(d['owner']);check(c.execute("select 1 from users where company=? and id=? and role='员工' and enabled=1",(co,owner)).fetchone())
   if cmd=='area':
    shops=[x.strip() for x in d['shop'].splitlines() if x.strip()]
    check(d['business'].strip() and shops);c.executemany('insert into area(company,business,shop,owner) values(?,?,?,?)',[(co,d['business'].strip(),x,owner) for x in shops])
   else:c.execute('update area set owner=?,version=version+1 where id=? and company=?',(owner,int(d['area']),co))
  else:check(False)
  self.send('',303)
if __name__=='__main__':
 import socket
 class LocalHTTP(ThreadingHTTPServer):
  allow_reuse_address=False
  def server_bind(self):
   if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):
    self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
   super().server_bind()
 web=LocalHTTP(('127.0.0.1',port),Handler)
 if not os.getenv('ORDER_DISABLE_WORKER'):dxm_sync.run_service(conn,folder)
 print('http://'+host,flush=True)
 web.serve_forever()

