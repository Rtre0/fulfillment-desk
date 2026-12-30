"""Durable browser work queue. No credentials, browser storage or raw upstream responses in this DB."""
from contextlib import closing
import json,time,threading,base64,uuid,re
from decimal import Decimal
import dxm_sync as dx
import order_browser as ui
from order_browser import Stop,guard

def init(c):
    c.executescript("""
    create table if not exists flow(
      id integer primary key, actor integer, host integer, account integer, area integer, shop text,
      oid text, pkg text, op text, state text, note text, stamp integer, snapshot text, payload text, pdf blob);
    create index if not exists flow_order on flow(area,oid,id);
    create unique index if not exists one_active on flow(account,pkg) where state in ('queued','running','sent');
    create table if not exists flow_edit(
      area integer, oid text, account integer, shop text, pkg text, section text, rev integer,
      original text, draft text, primary key(area,oid,account,shop,pkg,section));
    """)
    c.commit()

def stamp():return int(time.time())
def dump(x):return json.dumps(x,ensure_ascii=False,separators=(',',':'))
def snapshot(r):
    return {k:r.get(k) for k in ('id','pkg','sku','qty','time','stage','track','carrier','status')}
def get_order(c,uid,aid,key):
    link=c.execute('select account from binding where area=?',(aid,)).fetchone()
    guard(link,'请先绑定店小秘账号')
    account=link[0]
    a=next((a for a in dx.access(c,uid,account) if a['id']==aid),None)
    guard(a,'店铺权限已变化')
    rows=json.loads(a['records'])
    r=next((x for x in rows if x['key']==key),None)
    guard(r and r.get('pkg') and r.get('sku') and re.fullmatch(r'\d{3}-\d{7}-\d{7}',r['id']) and re.fullmatch('[A-Za-z0-9_-]{4,60}',r['pkg']),'仅支持已匹配包裹号和 SKU 的 Amazon 订单')
    guard(sum(x.get('pkg')==r['pkg'] or x['id']==r['id'] for x in rows)==1,'拆分或重复包裹需要人工核对')
    return a,rows,r,account
def editor(c,identity):
    edits={}
    for x in c.execute('select * from flow_edit where area=? and oid=? and account=? and shop=? and pkg=?',identity):
        edits[x['section']]=dict(rev=x['rev'],original=json.loads(x['original']),draft=json.loads(x['draft']))
    return edits
def put_edit(c,identity,section,rev,original,draft):
    c.execute('insert or replace into flow_edit values(?,?,?,?,?,?,?,?,?)',(*identity,section,rev,dump(original),dump(draft)))
def authorized_host(c,uid,account,aid):
    candidates=c.execute("""select j.* from sync24 j join users u on u.id=j.uid where account=? and
    (j.uid=? or (j.enabled=1 and u.role!='员工')) order by j.uid=? desc,j.uid""",(account,uid,uid))
    for j in candidates:
        areas=dx.access(c,j['uid'],account)
        if j['scope']==dx.scope(areas) and any(a['id']==aid for a in areas) and j['status']!='需登录':
            return j['uid']
    raise Stop('需要登录，请在账号与店铺完成登录或巡检')
def required_customs(values):
    for k,title in [('cn','中文品名'),('en','英文品名'),('value','申报金额（USD）'),('weight','申报重量（g）')]:
        value=str(values.get(k) or '').strip()
        guard(value,title+'为必填项')
        if k in ('weight','value'):
            guard(re.fullmatch(r'\d{1,7}(\.\d{1,4})?',value) and Decimal(value)>0,title+'须为正数')

def reply(c,u,v):
    uid=u['id']
    aid,key,op=v['area'],v['key'],v['op']
    a,rows,r,account=get_order(c,uid,aid,key)
    identity=(aid,key,account,a['external'],r['pkg'])
    edits=editor(c,identity)
    if 'channel' not in edits and op in ('status','draft','bundle'):
        last=c.execute("select original from flow_edit where area=? and account=? and shop=? and section='channel' order by rowid desc limit 1",(aid,account,a['external'])).fetchone()
        choices=json.loads(last[0]).get('_choices') if last else None
        if choices:edits['channel']=dict(rev=0,original={'carrier':r.get('carrier') or '','_choices':choices},draft={})
    jobs=[dict(j) for j in c.execute("""select f.id,op,state,note,stamp,pdf is not null as label,u.name as actor
        from flow f left join users u on u.id=f.actor where area=? and oid=? and account=? and shop=? and pkg=?
        order by f.id desc limit 25""",identity)]
    if type(v.get('account_id'))!=int or v['account_id']!=account:raise Stop('绑定账号不一致')
    if op=='status':return dict(jobs=jobs,edits=edits,version=a['version'],order=snapshot(r),shop=a['external'])
    if op=='pdf':
        res=c.execute('select pdf,snapshot from flow where area=? and oid=? and account=? and shop=? and pkg=? and id=?',(*identity,v['id'])).fetchone()
        guard(res and res[0] and json.loads(res[1])['track']==r.get('track'),'面单无效或运单已更换')
        return dict(pdf=base64.b64encode(res[0]).decode())
    guard(v.get('version')==a['version'],'订单已更新，请刷新后确认')
    guard(not any(j['state'] in ('queued','running','sent') for j in jobs),'该包裹正在处理，请勿重复提交')
    if op=='bundle':
        guard(r['stage'] in ('已审核','待处理') and r['status']=='待发货' and v.get('confirm')==r['pkg'],'请核对当前订单阶段')
        sections=v.get('sections')
        guard(isinstance(sections,dict) and set(sections)==set(ui.GROUPS),'请补齐三项资料')
        changed=[]
        for g in ui.GROUPS:
            d=sections[g]
            prev=edits.get(g)
            guard(prev and isinstance(d,dict) and isinstance(d.get('fields'),dict) and d.get('rev')==prev['rev'],'资料有更新，请重新打开')
            raw=d['fields']
            guard(set(raw)==set(prev['original']).intersection(ui.FIELDS[g]) and all(isinstance(t,str) for t in raw.values()),'资料缺失，请重新核对')
            if g=='customs':required_customs(raw)
            if g=='channel':guard(raw.get('carrier','').strip(),'请选择物流渠道')
            reply(c,u,dict(v,op='draft',group=g,rev=d['rev'],fields=raw))
            if any(t.strip()!=prev['original'][k] for k,t in raw.items()):changed.append(g)
        name=sections['customs']['fields']['cn'].strip()
        if any(x.get('sku')==r['sku'] and x.get('cnName')!=name for x in rows):
            for x in rows:
                if x.get('sku')==r['sku']:x['cnName']=name
            c.execute('update area set records=?,version=version+1 where id=?',(dump(rows),aid))
        if not changed:return dict(saved=True)
        return chain(c,u,v,changed)
    opts={}
    if op=='refresh' and v.get('prepare') is True and r['stage'] in ('待处理','已审核'):
        guard(not any(j['state']=='unknown' for j in jobs),'请先核实上次提交')
        opts['missing']=[g for g in ui.GROUPS if not edits.get(g,{}).get('rev')]
        if not opts['missing']:return dict(saved=True)
    group=v.get('group') if op=='draft' else op.removeprefix('read_')
    if op=='draft' or group in ui.GROUPS:
        guard(group in ui.GROUPS,'未知编辑区')
        guard(r['status']=='待发货' and r.get('stage') in ('待审核','已付款','待处理','已审核'),'当前阶段不可编辑')
        prev=edits.get(group,dict(rev=0,original={},draft={}))
        guard(prev['rev']==v.get('rev'),'其他人已修改，请重新打开')
        if op=='draft':
            raw=v['fields']
            guard(isinstance(raw,dict) and all(k in prev['original'] and k in ui.FIELDS[group] and isinstance(t,str) and len(t)<=180 for k,t in raw.items()),'请先读取有效字段')
            patch={k:t.strip() for k,t in raw.items() if t.strip()!=prev['original'][k]}
            guard(all(x or k in ('street2','house','district','company','tax','material','purpose','hs','importHs','maker','exportValue') for k,x in patch.items()),'必填项不可清空')
            if 'carrier' in patch:
                guard(patch['carrier'] in prev['original'].get('_choices',[]),'请刷新订单并选择店小秘提供的选项')
            for f in ('weight','value','exportValue'):
                if patch.get(f):guard(re.fullmatch(r'\d{1,7}(\.\d{1,4})?',patch[f]) and Decimal(patch[f])>0,'重量、申报金额须为正数')
            put_edit(c,identity,group,prev['rev']+1,prev['original'],patch)
            return dict(saved=True)
        if op==group:
            if group=='customs':required_customs({**prev['original'],**prev['draft']})
            guard(prev['draft'],'尚未保存改动')
            if group=='channel':guard(prev['draft'].get('carrier') in prev['original'].get('_choices',[]),'请重新读取店小秘渠道')
            guard(v.get('confirm')==r['pkg'],'请确认当前包裹')
            opts=prev
        else:
            guard(not prev['draft'] or any(j['state']=='unknown' and j['op']==group for j in jobs),'请先清除或提交现有草稿')
    else:guard(op=='refresh' or op in ui.STEPS,'操作不支持')
    if op=='label':guard(r.get('track') and r.get('stage') in ui.STEPS['label'][2],'需先移入待打单')
    if op not in ('refresh','label') and not op.startswith('read_'):
        guard(r['status']=='待发货' and v.get('confirm')==r['pkg'],'请核对包裹及订单状态')
        if op in ui.STEPS:
            guard(r.get('stage') in ui.STEPS[op][2],'此阶段不可操作')
            if op=='number':required_customs(edits.get('customs',{}).get('original',{}))
            if op=='number':guard(not r.get('track') and r.get('carrier'),'请先设置物流并确认尚未取号')
            if op=='allocate':guard(r.get('track'),'分配单号后可移入待打单')
            guard(not any(d['draft'] for d in edits.values()),'请先处理未提交的修改')
        if op=='ship':guard(v.get('handed') is True and r.get('track') and v.get('track')==r['track'],'确认实际交运并核对国际单号')
        guard(not c.execute("""select 1 from flow where account=? and pkg=? and state='unknown'""",(account,r['pkg'])).fetchone(),'有未核实提交，请先回读原操作结果')
    if op=='number' or (v.get('autoPrint') is True and op=='refresh' and r['stage']=='运单号申请'):
        opts['autoPrint']=True
    host=authorized_host(c,uid,account,aid)
    job=c.execute("""insert into flow(actor,host,account,area,shop,oid,pkg,op,state,note,stamp,snapshot,payload)
      values(?,?,?,?,?,?,?,?,'queued','等待独立浏览器',?,?,?)""",(uid,host,account,aid,a['external'],key,r['pkg'],op,stamp(),dump(snapshot(r)),dump(opts)))
    return dict(job=job.lastrowid)

def chain(c,u,v,groups):
    a,_,r,account=get_order(c,u['id'],v['area'],v['key'])
    guard(account==v['account_id'] and r['pkg']==v['confirm'],'包裹或账号已变化')
    g=groups[0]
    rev=editor(c,(a['id'],r['key'],account,a['external'],r['pkg']))[g]['rev']
    result=reply(c,u,dict(v,version=a['version'],op=g,rev=rev))
    job=result['job']
    payload=json.loads(c.execute('select payload from flow where id=?',(job,)).fetchone()[0])
    payload['remaining']=groups[1:]
    c.execute('update flow set payload=? where id=?',(dump(payload),job))
    return result

def check_job(c,j):
    a,rows,r,acc=get_order(c,j['actor'],j['area'],j['oid'])
    guard(acc==j['account'] and a['external']==j['shop'] and snapshot(r)==json.loads(j['snapshot']),'订单、店铺或分配有变化')
    guard(authorized_host(c,j['actor'],acc,j['area'])==j['host'],'登录授权已变化')
    return a,rows,r
def finish(c,j,current,fields,pdf):
    a,rows,r=check_job(c,j)
    guard(current['pkg']==r['pkg'] and current['id']==r['id'],'回读订单不匹配')
    guard(not r.get('track') or r['track']==current.get('track'),'国际单号冲突，请人工核对')
    guard(not (r['status']=='已发货' and current['status']=='待发货'),'平台与本地发货状态冲突')
    guard(r['status'] in ('待发货','已发货') or current['status']==r['status'],'订单已终止，请人工核对')
    op=j['op']
    group=op.removeprefix('read_')
    identity=(j['area'],j['oid'],j['account'],j['shop'],j['pkg'])
    if op=='refresh':
        cached=editor(c,identity)
        for section,values in fields.items():
            prev=cached.get(section,{'rev':0})
            remaining={k:v for k,v in prev.get('draft',{}).items() if values.get(k)!=v}
            put_edit(c,identity,section,prev['rev']+1,values,remaining)
    elif fields:
        prev=editor(c,identity).get(group,{'rev':0})
        remaining={k:x for k,x in prev.get('draft',{}).items() if fields.get(k)!=x} if op.startswith('read_') else {}
        put_edit(c,identity,group,prev['rev']+1,fields,remaining)
    if op=='refresh' or fields:
        for old in c.execute("select * from flow where account=? and pkg=? and state='unknown' and area=? and oid=? and shop=?",(j['account'],r['pkg'],j['area'],r['key'],j['shop'])).fetchall():
            kind=old['op']
            if kind in ui.STEPS:
                confirmed=current['stage'] in ui.STEPS[kind][-1] or (current['stage'] in ('已发货','发货成功','已签收') and bool(current.get('track')))
            else:
                actual=fields.get(kind) if op=='refresh' else fields if group==kind else None
                confirmed=bool(actual) and all(actual.get(k)==v for k,v in json.loads(old['payload'])['draft'].items())
            if confirmed:c.execute("update flow set state='ok',note='后续回读已核实',payload='{}' where id=?",(old['id'],))
    if op!='label':
        before=dict(r)
        for f in ('stage','status','track','carrier','shippedAt','deliverBy','dxmSource'):
            if current.get(f):r[f]=current[f]
        if 'channel' in fields and op=='refresh':r['carrier']=fields['channel']['carrier']
        if r['stage']=='已签收':r['state']='已完成'
        if r['status']=='已发货':r['state']=r.get('state') or '未上网'
        if r!=before:
            c.execute('update area set records=?,version=version+1 where id=?',(dump(rows),a['id']))
    note='面单已下载，请预览核对' if pdf else '已回读 · '+current['stage']
    if op=='refresh' and current['stage'] in ('已付款','待审核','已审核','待处理'):
        missing='、'.join(v[0] for k,v in ui.GROUPS.items() if k not in editor(c,identity))
        note+=' · '+('未更新 '+missing+'，保留原缓存' if missing else '地址、报关、物流已存本地')
    if op=='number' and not current.get('track'):note='申请已受理，等待分配单号，请稍后刷新'
    c.execute("update flow set state='ok',note=?,stamp=?,pdf=?,payload='{}' where id=?",(note,stamp(),pdf,j['id']))

    remaining=json.loads(j['payload']).get('remaining',[])
    if op in ui.GROUPS and remaining:
        try:
            return chain(c,{'id':j['actor']},dict(area=j['area'],key=j['oid'],account_id=j['account'],confirm=j['pkg']),remaining)
        except Stop as ex:
            c.execute('update flow set note=? where id=?',('本项已核实，后续暂停 · '+str(ex),j['id']))
    if op=='number' and current['stage']=='运单号申请' and not current.get('track'):
        c.execute("update flow set payload=?,note=? where id=?",('{"awaitTrack":true}','已受理，等待同步单号后自动移入待打单',j['id']))
    if op in ('number','refresh') and json.loads(j['payload']).get('autoPrint') and current['stage']=='运单号申请' and current.get('track'):
        # Queue only after the tracking number is saved. Both changes commit before dispatch.
        try:
            version=c.execute('select version from area where id=?',(j['area'],)).fetchone()[0]
            reply(c,{'id':j['actor']},dict(account_id=j['account'],op='allocate',area=j['area'],key=j['oid'],version=version,confirm=j['pkg']))
        except Stop as ex:
            c.execute('update flow set note=? where id=?',('运单号已保存，暂未移入待打单 · '+str(ex),j['id']))


def worker(conn,folder,j):
    from playwright.sync_api import sync_playwright
    sent=False
    def mark():
        nonlocal sent
        with closing(conn()) as c,c:
            c.execute('begin immediate')
            check_job(c,j)
            guard(c.execute("update flow set state='sent',note='核对提交结果' where id=? and state='running'",(j['id'],)).rowcount,'任务已过期')
        sent=True
    try:
        with closing(conn()) as c:
            guard(stamp()-j['stamp']<600,'排队超过十分钟，请重新确认')
            a,rows,r=check_job(c,j)
            profile=a['profile']
            directory=dx.session.directory(c,folder,j['host'],j['account'],profile)
        guard((directory/'Default').is_dir(),'需要登录，请先登录独立 Chrome')
        opts=json.loads(j['payload'])
        with dx.session.lock(directory), sync_playwright() as p:
            ctx=p.chromium.launch_persistent_context(str(directory),channel='chrome',headless=True,accept_downloads=True,timezone_id='Asia/Shanghai',viewport={'width':1440,'height':920})
            try:
                page=dx.session.attach(ctx.new_page(),conn,(j['host'],j['account']),profile)
                verified=None
                while True:
                    result=ui.run(page,r,j['shop'],j['op'],opts.get('draft'),opts.get('original'),mark,
                                  missing=opts.get('missing'),verified=verified)
                    with closing(conn()) as c,c:
                        c.execute('begin immediate')
                        nxt=finish(c,j,*result)
                    sent=False
                    if not nxt:break
                    # The scheduler reserves this account until the worker returns.
                    with closing(conn()) as c,c:
                        c.execute('begin immediate')
                        if not c.execute("update flow set state='running',note='正在核对订单资料' where id=? and state='queued'",(nxt['job'],)).rowcount:break
                        j=dict(c.execute('select * from flow where id=?',(nxt['job'],)).fetchone())
                        a,_,r=check_job(c,j)
                        guard(a['profile']==profile and page.desk_key==(j['host'],j['account']),'账号授权已变化')
                        verified=result[0]
                        guard(all(verified.get(k)==r.get(k) for k in ('pkg','id','sku','qty')),'包裹或商品有变化')
                        opts=json.loads(j['payload'])
            finally:ctx.close()
    except Exception as ex:
        note=str(ex) if isinstance(ex,(Stop,dx.Problem)) else '浏览器操作未完成，请检查登录、网络或页面控件'
        if sent:note='结果待核实，禁止重复提交 · '+note
        with closing(conn()) as c,c:
            c.execute("update flow set state=?,note=?,stamp=? where id=? and state in ('running','sent','queued')",('unknown' if sent else 'error',note,stamp(),j['id']))
            if isinstance(ex,dx.Problem) or '需要登录' in note:
                state='需登录' if '需要登录' in note else '需检查'
                dx.record_check(c,(j['host'],j['account']),state)
                c.execute("update sync24 set status=?,message=? where uid=? and account=? and requested='' and enabled=1",(state,note,j['host'],j['account']))

def pending_numbers(c):
    for j in c.execute("select * from flow where op='number' and state='ok' and payload=?",('{"awaitTrack":true}',)).fetchall():
        try:
            a,_,r,account=get_order(c,j['actor'],j['area'],j['oid'])
            old=json.loads(j['snapshot'])
            guard(account==j['account'] and a['external']==j['shop'] and all(r.get(k)==old.get(k) for k in ('id','pkg','sku','qty','carrier')),'绑定或订单发生变化')
            if r['stage']=='运单号申请' and not c.execute("select 1 from flow where account=? and pkg=? and id>? and op in ('allocate','number')",(account,j['pkg'],j['id'])).fetchone():
                if not r.get('track'):continue
                if c.execute("select 1 from flow where account=? and pkg=? and state in ('queued','running','sent')",(account,j['pkg'])).fetchone():continue
                reply(c,{'id':j['actor']},dict(account_id=j['account'],area=j['area'],key=j['oid'],op='allocate',confirm=j['pkg'],version=a['version']))
            note='取号结果已同步，请查看后续操作记录'
        except Stop as ex:note='自动移单已停止 · '+str(ex)
        c.execute("update flow set payload='{}',note=? where id=?",(note,j['id']))

def start(conn,folder,active,lock):
    def execute(j):
        try:worker(conn,folder,j)
        finally:
            with lock:active.discard((j['host'],j['account']))
    with closing(conn()) as c,c:
        c.execute("update flow set state='unknown',note='服务重启，请核实上次提交' where state='sent'")
        c.execute("update flow set state='error',note='服务重启，尚未提交' where state in ('running','queued')")
    def loop():
        next_check=0
        while True:
            try:
                with closing(conn()) as c,c:
                    if stamp()>=next_check:
                        c.execute('begin immediate')
                        pending_numbers(c)
                        c.commit()
                        next_check=stamp()+10
                    for row in c.execute("select * from flow where state='queued' order by id").fetchall():
                        with lock:
                            if len(active)>=3 or any(a==row['account'] for _,a in active):continue
                            if not c.execute("update flow set state='running',note='正在核对店铺与包裹' where id=? and state='queued'",(row['id'],)).rowcount:continue
                            c.commit()
                            active.add((row['host'],row['account']))
                        threading.Thread(target=execute,args=(dict(row),),daemon=True).start()
            except Exception as ex:print('order-flow:',type(ex).__name__,flush=True)
            time.sleep(1)
    threading.Thread(target=loop,daemon=True).start()


