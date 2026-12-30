"""店小秘标准模板，只读使用订单页的按时间导出。"""
import datetime as dt
import json, math, os, re, threading, time, uuid, zipfile, tempfile, warnings
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from openpyxl import load_workbook

ZONE = dt.timezone(dt.timedelta(hours=8))
DAY = 86400
URL = 'https://www.dianxiaomi.com/web/order/all'
def stamp(n):
    return dt.datetime.fromtimestamp(n,ZONE).strftime('%Y-%m-%d %H:%M:%S')
def parse_date(value):
    return int(dt.datetime.fromisoformat(str(value).strip()).replace(tzinfo=ZONE).timestamp())

import dxm_session as session
from dxm_session import Problem

def read_export(path,start,end):
    if end-start != DAY:
        raise Problem('时间范围需为 24 小时')
    with zipfile.ZipFile(path) as z:
        if sum(e.file_size for e in z.infolist())>80_000_000:
            raise Problem('订单表过大，请分店核对')
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore',message='Workbook contains no default style.*')
        book=load_workbook(path,read_only=True,data_only=True,keep_links=False)
    try:
        ws=book.worksheets[0]
        ws.reset_dimensions()  # 店小秘标准模板声明 A1，但实际数据在后续行列
        rows=ws.iter_rows(values_only=True)
        header=[str(x).strip() for x in next(rows,())]
        required='包裹号 订单号 订单状态 平台渠道 店铺账号 下单时间 币种缩写 订单金额 SKU 产品总数'.split()
        if any(header.count(x)!=1 for x in required):
            raise Problem('标准模板列名变化，已暂停本次写入')
        fields=required+' 产品名称 图片网址 物流方式 运单号 发货时间 剩余发货天数 付款时间 提交时间 退款时间 面单打印时间 拣货单打印时间 送达时间'.split()
        idx={k:header.index(k) for k in fields if k in header}
        result=[]
        for i,row in enumerate(rows):
            if i>=10000: raise Problem('订单量过大，请分店核对')
            if not any(row):continue
            v={k:str(row[j]).strip() if j<len(row) and row[j]!=None else '' for k,j in idx.items()}
            shop=v['店铺账号']
            try:
                when=parse_date(v['下单时间'])
                if not start<=when<=end:continue
                if not v['平台渠道'].lower().startswith('amazon') or v['币种缩写'].upper()!='JPY':raise ValueError()
                amount=float(v['订单金额'].replace(',',''))
                qty=float(v['产品总数'])
                if not math.isfinite(amount) or amount<0 or not qty.is_integer() or not 1<=qty<=100000:raise ValueError()
                order=v['订单号']
                if not re.fullmatch(r'\d{3}-\d{7}-\d{7}',order):raise ValueError()
                sku=v['SKU']
                if not sku or re.search(r'[\r\n;；|]',sku):raise ValueError()
                stage=v['订单状态']
                if stage=='已处理':stage='运单号申请'  # 原始值保留在 dxmSource
                if stage in ('已发货','发货成功','已出库','已签收'):status='已发货'
                elif stage in ('已交运','发货失败','已付款','已审核','待审核','待处理','运单号申请','待发货','待打单','待打单（有货）','待打单（缺货）','待打单（异常）'):status='待发货'
                elif stage in ('已退款','已退还','已关闭'):status=stage
                elif stage in ('已取消','已忽略'):status='已取消'
                else:raise ValueError()
                r=dict(id=order,time=stamp(when)[:16],sku=sku,amount=amount,qty=int(qty),stage=stage,status=status)
                # Keep the original template fields separate from local purchasing and logistics.
                r['dxmSource']={k:x for k,x in v.items() if k not in ('剩余发货天数','图片网址')}
                if v.get('送达时间'):
                    try:r['deliverBy']=stamp(parse_date(v['送达时间']))[:16]
                    except (ValueError,OverflowError):pass
                for k,t in [('包裹号','pkg'),('产品名称','name'),('物流方式','carrier'),('运单号','track')]:
                    if v.get(k):r[t]=v[k]
                pic=v.get('图片网址','')
                if pic.startswith('https://') and not re.search(r'[\s<>"]',pic):r['pic']=pic
                if v.get('发货时间') and status=='已发货':r['shippedAt']=stamp(parse_date(v['发货时间']))[:16]
                days=v.get('剩余发货天数','')
                if days and status=='待发货' and re.fullmatch(r'-?\d+(\.\d+)?',days) and abs(float(days))<=180:
                    r['deadline']=stamp(end+round(float(days)*DAY))[:16]
                    r['estimate']=True
                result.append((shop,r))
            except (ValueError,OverflowError,IndexError,TypeError):
                result.append((shop,None))
        return result
    finally:
        book.close()

from decimal import Decimal, ROUND_HALF_UP

def estimate(r):
    if not r.get('pkg') or not r.get('dxmSource'):return
    if r.get('net') not in ('',None) and (r.get('netEstimate') is None or r.get('netEstimate')!=r['net']):
        r.pop('netEstimate',None)
        return
    if not r.get('rate') or r.get('amount') is None:return
    value=Decimal(str(r['amount']))*Decimal('0.85')*Decimal(str(r['rate']))
    if value.is_finite() and value>=0:
        r['net']=r['netEstimate']=float(value.quantize(Decimal('0.01'),rounding=ROUND_HALF_UP))

def fill_existing(c):
    for aid,raw in c.execute('select id,records from area').fetchall():
        rows=json.loads(raw)
        for r in rows:estimate(r)
        if rows!=json.loads(raw):
            c.execute('update area set records=?,version=version+1 where id=?',(json.dumps(rows,ensure_ascii=False,separators=(',',':')),aid))

def merge(records,items,rates=()):
    known={x['id']:x for x in records}
    if len(known)!=len(records):raise Problem('本地订单号重复，请核对')
    counts=Counter(x['id'] for x in items if x)
    added=changed=skipped=0
    for raw in items:
        if not raw or counts[raw['id']]!=1:
            skipped+=1
            continue
        old=known.get(raw['id'])
        if old and any(old.get(k) and raw.get(k) and old[k]!=raw[k] for k in ('sku','pkg','track')):
            skipped+=1
            continue
        if old and ((old.get('status') in ('已取消','已退款','已退还','已关闭') and raw['status'] not in ('已取消','已退款','已退还','已关闭')) or
                    (old.get('status')=='已发货' and raw['status']=='待发货')):
            skipped+=1
            continue
        r=dict(old or {})
        if not old:
            r.update(key=str(uuid.uuid4()),rate=.048,fee=0,invoice='否',domState='未上网',net='',name=raw['sku'])
            candidates=[x for x in records if x.get('sku')==raw['sku'] and x.get('status') not in ('已取消','已退款')]
            preferred=next((x.get('cnName') for x in reversed(candidates) if x.get('cnName')),None)
            if preferred:r['cnName']=preferred
            for f in ('cost','freight','length','width','height','weight'):
                choices=[x for x in candidates if x.get(f) not in ('',None)]
                last=max(choices,key=lambda x:((x.get('memo') or {}).get(f,0),x.get('time','')),default={})
                r[f]=last.get(f,'')
            if r['freight']=='' and all(r.get(k) for k in ('length','width','height','weight')):
                options=[]
                for rule in rates:
                    try:
                        kg=max(float(r['weight']),float(r['length'])*float(r['width'])*float(r['height'])/float(rule['divisor']) if rule['divisor'] else 0)
                        if rule['limit'] and kg>rule['limit']:continue
                        price=rule['base']+math.ceil(max(0,kg-rule['first'])/rule['step']-1e-9)*rule['extra']
                        options.append((round(price,2),rule['name']))
                    except (KeyError,ValueError,ZeroDivisionError,TypeError):continue
                if options:
                    r['freight'],r['method']=min(options)
                    r['auto']='是'
        if raw.get('status')=='已发货':
            r.pop('estimate',None)
        for k,v in raw.items():
            if k in ('deadline','estimate') and old and old.get('deadline'):continue
            if k=='name' and old and old.get('name') not in ('',None,raw['sku']):continue
            r[k]=v
        if r.get('stage')=='已签收':r['state']='已完成'
        if r['status']=='已发货':r['state']=r.get('state') or '未上网'
        elif not old:r['state']=''
        estimate(r)
        if not old:added+=1
        elif r!=old:changed+=1
        known[r['id']]=r
    return list(known.values()),added,changed,skipped

def access(c,uid,account):
    return c.execute("""SELECT a.*,b.external,d.profile FROM area a
      JOIN dxm d ON d.company=a.company JOIN binding b ON b.area=a.id AND d.id=b.account
      JOIN users u ON u.id=? AND u.enabled=1 WHERE d.id=?
      AND (u.role='总管理员' OR (u.company=a.company AND (u.role='公司管理员' OR a.owner=u.id)))
      AND NOT EXISTS (SELECT 1 FROM trash WHERE (kind='company' AND ref=a.company) OR (kind='user' AND ref=u.id))
      ORDER BY a.id""",(uid,account)).fetchall()

def scope(areas):
    return json.dumps([(a['company'],a['id'],a['external']) for a in areas])

def reconcile_packages(c,a,account,records,items,source):
    # Require an unambiguous full shop export even for filtered historical syncs.
    if not source or not all(source):return 0
    existing={r['id']:r for r in records}
    local=Counter(r.get('pkg') for r in records)
    remote=Counter(r.get('pkg') for r in source)
    ids=Counter(r['id'] for r in source)
    candidates=Counter(r['id'] for r in items if r)
    changed=0
    for x in items:
        if not x or not (r:=existing.get(x['id'])):continue
        old,new=r.get('pkg'),x.get('pkg')
        if not old or not new or old==new:continue
        if ids[x['id']]!=1 or candidates[x['id']]!=1 or local[old]!=1 or local[new] or remote[old] or remote[new]!=1:continue
        if not all(re.fullmatch(r'XM[A-Za-z0-9_-]{2,58}',v) for v in (old,new)):continue
        if not re.fullmatch(r'[0-9]{3}-[0-9]{7}-[0-9]{7}',x['id']):continue
        if any(not r.get(k) or r[k]!=x.get(k) for k in ('sku','qty','time','amount')):continue
        if any(t.get('track') or t.get('status')!='待发货' or t.get('stage') not in ('待审核','已付款','待处理','已审核') for t in (r,x)):continue
        if r.get('dxmSource',{}).get('店铺账号')!=a['external'] or x.get('dxmSource',{}).get('店铺账号')!=a['external']:continue
        if new in r.get('previousPackages',[]):continue
        if c.execute("""select 1 from flow where account=? and (pkg in (?,?) or (area=? and oid=?))
                     and (state in ('queued','running','sent','unknown') or pkg=? or (op in ('number','allocate','ship') and state='ok'))""",
                     (account,old,new,a['id'],r['key'],new)).fetchone():continue
        if c.execute("select 1 from flow_edit where account=? and pkg=?",(account,new)).fetchone():continue
        # Retain original values for the pre-write comparison. Never replay a failed job.
        c.execute("""update flow_edit set pkg=?,rev=rev+1 where area=? and oid=? and account=? and shop=? and pkg=?""",
                  (new,a['id'],r['key'],account,a['external'],old))
        r.setdefault('previousPackages',[]).append(old)
        r['pkg']=new
        changed+=1
    return changed

def apply(c,uid,account,selected,rows,*,source=None):
    areas=access(c,uid,account)
    if not areas or scope(areas)!=selected:raise Problem('店铺权限或绑定已变化，请重新同步')
    if rows and not any(s in {a['external'] for a in areas} for s,r in rows):
        raise Problem('导出的店名与绑定不符，请核对账号和店名')
    plus=edit=skip=same=relinked=0
    for a in areas:
        own=[r for s,r in rows if s==a['external']]
        if not own:continue
        records=json.loads(a['records'])
        full=own if source is None else [x for s,x in source if s==a['external']]
        count=reconcile_packages(c,a,account,records,own,full)
        relinked+=count
        updated,n,m,k=merge(records,own,json.loads(a['rates']))
        if count and m<count:raise Problem('包裹关联不完整，请重新核对')
        if n+m:
            payload=json.dumps(updated,ensure_ascii=False,separators=(',',':'))
            if len(payload.encode())>14000000:raise Problem('店铺订单过多，请先归档')
            c.execute('update area set records=?,version=version+1 where id=?',(payload,a['id']))
            c.execute('insert into imports values(?,?,?,?,?,?)',(a['id'],int(time.time()),uid,account,n,m))
        plus+=n;edit+=m;skip+=k;same+=len(own)-n-m-k
    return f'新增 {plus} · 更新 {edit} · 未变 {same} · 需核对 {skip}'+(f' · 包裹换号 {relinked}' if relinked else '')

def check_page(page):return session.order_page(page)

def export_page(page,end):
    try:return _export_page(page,end)
    except Problem:raise
    except Exception as exc:
        import traceback
        line=next((entry.line or '' for entry in traceback.extract_tb(exc.__traceback__) if entry.name=='_export_page'),'')
        step='选择标准模板' if any(word in line for word in ('chooser','标准模板','combobox')) else '设置时间' if 'box.' in line else '下载订单表' if any(word in line for word in ('download','link','href','read_export')) else '打开导出窗口'
        raise Problem('同步中断 · '+step+'失败，请检查店小秘页面或网络后重试') from exc

def delivery_times(page):
    # Standard template omits Amazon promised delivery. Read only order + preceding package row.
    pairs={}
    try:
        entries=page.locator('tr').evaluate_all(r"""rows=>rows.flatMap(row=>{
          const text=row.innerText, prev=row.previousElementSibling?.innerText||'';
          if(!/送达/.test(text))return [];
          const order=text.match(/\b\d{3}-\d{7}-\d{7}\b/g),
                pkg=prev.match(/\bXM[A-Za-z0-9_-]+\b/g),
                date=text.match(/送达\s*[:：]\s*(\d{4}-\d\d-\d\d \d\d:\d\d)/);
          return order?.length===1&&pkg?.length===1&&date?[[order[0],pkg[0],date[1]]]:[];
        })""")
        for order,pkg,date in entries:
            try:parse_date(date)
            except ValueError:continue
            key=(order,pkg)
            pairs[key]=date if pairs.get(key,date)==date else None
    except Exception:pass # ETA is optional; never prevent a valid export.
    return pairs

def _export_page(page,end):
    menu=check_page(page)
    promises=delivery_times(page)
    menu.click()
    choose=page.get_by_text('按时间导出',exact=True).filter(visible=True)
    try:choose.wait_for(timeout=2200)
    except Exception:menu.hover()
    choose.click()
    dlg=page.get_by_role('dialog',name='导出订单').filter(visible=True).first
    dlg.get_by_text('下单时间',exact=True).wait_for()
    if not dlg.get_by_role('checkbox',name='全部',exact=True).is_checked():
        dlg.get_by_text('全部',exact=True).click()
    package=dlg.get_by_role('radio',name=re.compile('按包裹导出'))
    if not package.is_checked():dlg.get_by_text(re.compile('^按包裹导出')).last.click()
    dates=dlg.get_by_placeholder('请选择日期',exact=True).filter(visible=True)
    expected=[stamp(end-DAY),stamp(end)]
    for i,value in enumerate(expected):
        box=dates.nth(i)
        box.click()
        box.fill(value)
        box.press('Enter')
    if not dlg.get_by_text('标准模板',exact=True).filter(visible=True).count():
        chooser=dlg.get_by_text('请选择模板',exact=True).filter(visible=True)
        if chooser.is_visible():
            if chooser.evaluate('e=>getComputedStyle(e).pointerEvents')=='none':
                chooser.locator('..').click()
            else:chooser.click()
        else:dlg.get_by_role('combobox').last.click()
        page.get_by_text('标准模板',exact=True).filter(visible=True).last.click()
    dlg.get_by_text('标准模板',exact=True).filter(visible=True).first.wait_for()
    if [dates.nth(i).input_value() for i in range(2)]!=expected or not package.is_checked() or not dlg.get_by_role('checkbox',name='全部',exact=True).is_checked():
        raise Problem('导出条件未生效，已停止')
    dlg.get_by_role('button',name='导出',exact=True).click()
    download=page.get_by_role('button',name=re.compile('^下载')).filter(visible=True)
    empty=page.get_by_text(re.compile(r'暂无.*订单|没有符合.*订单|无可导出|没有可导出|已导出[：:]\s*0个包裹')).filter(visible=True)
    try:
        download.or_(empty).first.wait_for(timeout=45000)
        if empty.count():return []
        download.click(timeout=80000)
    except Exception:
        if empty.count():return []
        raise Problem('未生成下载文件，请查看店小秘导出提示')
    link=page.get_by_role('link',name='高速下载地址',exact=True).filter(visible=True)
    href=urlsplit(link.get_attribute('href') or '')
    if href.scheme!='https' or href.hostname not in ('dxmdl.dianxiaomi.com','dxmdownload.dianxiaomi.com') or not href.path.endswith('.xlsx'):
        raise Problem('下载来源或文件格式变化，已暂停')
    with tempfile.TemporaryDirectory(prefix='orders24-') as tmp:
        with page.expect_download(timeout=45000) as waiting:link.click()
        download_file=waiting.value
        try:
            path=Path(tmp)/'orders.xlsx'
            download_file.save_as(path)
            result=read_export(path,end-DAY,end)
            for _,row in result:
                if row and (date:=promises.get((row['id'],row.get('pkg')))):
                    row['deliverBy']=date
            return result
        finally:download_file.delete()


def init(c):
    session.migrate(c)
    c.executescript("""
      CREATE TABLE IF NOT EXISTS sync24(
        uid integer,account integer,enabled integer default 0,requested text default '',
        status text default '未连接',message text default '',stamp integer default 0,
        due integer default 0,scope text default '',until_ts integer default 0,
        primary key(uid,account));
    """)

    c.execute("""create table if not exists inspection(
        uid integer,account integer,state text,stamp integer,primary key(uid,account))""")
    c.execute('create table if not exists flow_days(uid integer, account integer, day text, checked integer, primary key(uid,account,day))')
    # Compatibility with the two running gateways, which only read each authorized
    # shop's activity log. Actor 0 is a system status line, never an order import.
    c.execute("""create trigger if not exists inspection_snapshot after insert on inspection
        when exists (select 1 from users where id=new.uid and role!='员工' and enabled=1)
        begin
          delete from imports where actor=0 and account=new.account and changed like '0 · 登录巡检 %';
          insert into imports(area,ts,actor,account,added,changed)
            select b.area,new.stamp,0,b.account,0,'0 · 登录巡检 ' ||
              case new.state when '正常' then '正常' when '需登录' then '需登录' else '未确认' end
            from binding b join area a on a.id=b.area join dxm d on d.id=b.account and d.company=a.company
            where b.account=new.account and exists(select 1 from users u where u.id=new.uid and
                 (u.role='总管理员' or u.company=a.company));
        end""")
def record_check(c,key,state):
    state='需检查' if state=='未确认' else state
    c.execute("update dxm set last_check_at=?,ok_streak=case when ?='正常' then ok_streak+1 else 0 end where id=?",(int(time.time()),state,key[1]))
    c.execute('insert or replace into inspection values(?,?,?,?)',(*key,state,int(time.time())))

def reply(c,user,body,remote):
    uid=user['id']
    action=body.get('action','status')
    if action not in ('status','login','run','enable','pause','inspect','panel'):raise ValueError('操作不支持')
    ids=body.get('ids',[])
    if not isinstance(ids,list) or not ids or any(type(x)!=int or x<=0 for x in ids) or len(ids)>50:raise ValueError('请分批同步')
    result=[]
    for account in dict.fromkeys(map(int,ids)):
        areas=access(c,uid,account)
        if not areas:raise ValueError('未找到指定账号或没有店铺权限')
        current=scope(areas)
        now=int(time.time())
        # A manager's scheduler can service assigned shops without giving staff browser access.
        host=c.execute("""select j.* from sync24 j join users u on u.id=j.uid
          where j.enabled=1 and j.account=? and u.role!='员工' and u.enabled=1
          order by j.uid limit 1""",(account,)).fetchone()
        shared=bool(host and host['uid']!=uid and user['role']=='员工' and
                    scope(access(c,host['uid'],account))==host['scope'])
        if shared and c.execute("select 1 from sync24 where uid=? and account=? and (enabled=1 or status in ('等待登录','排队中','同步中'))",(uid,account)).fetchone():shared=False
        if action=='login':shared=False
        owner=host['uid'] if shared else uid
        if action=='login' and remote:raise ValueError('请在公司主机登录')
        if shared and action not in ('run','status','login','inspect','panel'):raise ValueError('由管理员设置自动同步')
        if action!='status':
            if remote and not shared and not c.execute('select 1 from sync24 where uid=? and account=? and scope=?',(uid,account,current)).fetchone():
                raise ValueError('请先在公司主机连接店小秘')
            if remote and action=='enable':raise ValueError('请在公司主机启用定时同步')
            if not shared:
                c.execute("insert or ignore into sync24(uid,account) values(?,?)",(uid,account))
            if action=='pause':
                c.execute("""update sync24 set enabled=0,requested='',due=0,status='已暂停',message='',stamp=? where uid=? and account=?""",(now,uid,account))
            else:
                row=c.execute('select * from sync24 where uid=? and account=?',(owner,account)).fetchone()
                if action in ('login','enable'):c.execute('update sync24 set enabled=1 where uid=? and account=?',(uid,account))
                if action in ('run','inspect','panel') and row['status'] in ('等待登录','启动登录'):
                    raise ValueError(session.BUSY)
                if action=='login' and row['status']=='等待登录' and now-row['stamp']<360:
                    c.execute("update sync24 set requested='focus' where uid=? and account=?",(uid,account))
                elif action=='login' and (row['status']!='启动登录' or now-row['stamp']>120):
                    message='当前任务结束后优先打开独立 Chrome' if row['status']=='同步中' else '正在排队打开独立 Chrome'
                    c.execute("""update sync24 set requested='login',status='排队中',message=?,stamp=?,scope=?,until_ts=?,due=0
                        where uid=? and account=?""",(message,now,current,now,uid,account))
                elif row['status'] not in ('同步中','等待登录','启动登录','排队中') or now-row['stamp']>600:
                    if action in ('enable','run','inspect') or (action=='panel' and row['status'] not in ('需登录','尚未同步')):
                        c.execute("""update sync24 set requested=?,status='排队中',message='',stamp=?,scope=?,until_ts=?
                            where uid=? and account=?""",('inspect' if action=='inspect' else 'run',now,host['scope'] if shared else current,now,owner,account))
        row=c.execute('select * from sync24 where uid=? and account=?',(owner,account)).fetchone()
        info=dict(account=account,enabled=False,status='尚未同步',message='',stamp=0,due=0,shared=shared)
        if row:
            for k in ('enabled','status','message','stamp','due'):info[k]=row[k]
            info['loginQueued']=row['requested']=='login'
            if row['status']=='需登录':info['due']=0
            if shared and row['status'] not in ('需检查','需登录'):info['message']='管理员已开启定时同步'
        last=c.execute('select state,stamp from inspection where uid=? and account=?',(owner,account)).fetchone()
        info.update(health=last[0] if last else '未巡检',checkedAt=last[1] if last else 0)
        meta=c.execute('select verified_user,verified_at,last_check_at,ok_streak from dxm where id=?',(account,)).fetchone()
        info.update(verifiedUser=meta[0] if user['role']!='员工' else '',okStreak=meta[3])
        result.append(info)
    return result

def eligible_history(areas,rows,now):
    fresh={(s,x['id']) for s,x in rows if x}
    selected=set()
    for a in areas:
        for x in json.loads(a['records']):
            pair=(a['external'],x['id'])
            if pair in fresh or not x.get('pkg'):continue
            try:age=now-parse_date(x['time'])
            except (KeyError,ValueError,TypeError):continue
            if 0<=age<=60*DAY:selected.add(pair)
    return selected

def backlog(c,key,now,manual=False):
    # Refresh at most one older 24-hour window per run, oldest check first.
    dates={}
    for a in access(c,*key):
        for r in json.loads(a['records']):
            if not r.get('pkg') or r.get('status') not in ('待发货','已发货'):continue
            try:t=parse_date(r['time'])
            except (ValueError,KeyError,TypeError):continue
            if not DAY<now-t<=60*DAY:continue
            day=stamp(t)[:10]
            interval=600 if r['status']=='待发货' else (1800 if now-t<7*DAY else DAY)
            dates[day]=min(interval,dates.get(day,DAY))
    last=dict(c.execute('select day,checked from flow_days where uid=? and account=?',key))
    due=[(last.get(d,0),interval,d) for d,interval in dates.items() if (manual and interval==600) or now-last.get(d,0)>=interval]
    return min(due)[-1] if due else None

def run_service(conn,folder):
    from playwright.sync_api import sync_playwright
    slots=threading.Semaphore(3)
    active=set()
    lock=threading.Lock()
    import order_flow
    order_flow.start(conn,folder,active,lock)
    def change(key,state,msg='',wait=0):
        now=int(time.time())
        with closing(conn()) as c,c:
            c.execute("""update sync24 set status=?,message=?,stamp=?,due=case when enabled=1 then ? else 0 end,requested='' 
               where uid=? and account=? and status!='已暂停' and requested!='login'""",(state,msg,now,now+wait if wait else 0,*key))
    def worker(job):
        key=job['uid'],job['account']
        inspecting=job['requested']=='inspect'
        day=None;older=[]
        checked=False
        from contextlib import ExitStack
        locks=ExitStack()
        try:
            with closing(conn()) as c:
                areas=access(c,*key)
                if not areas or scope(areas)!=job['scope']:raise Problem('店铺分配已变化，请重新开启')
                profile,_=session.owner(c,key[1])
                if any(x['profile']!=profile for x in areas):raise Problem('账号与配置目录不一致')
                directory=session.directory(c,folder,*key,profile)
                locks.enter_context(session.lock(directory))
            visible=job['requested']=='login'
            if not visible and not (directory/'Default').is_dir():raise Problem('需要登录，请点「登录并同步」')
            directory.mkdir(exist_ok=True,parents=True)
            with sync_playwright() as pw:
                try:
                    ctx=pw.chromium.launch_persistent_context(str(directory),channel='chrome',headless=not visible,
                        accept_downloads=True,viewport={'width':1440,'height':920},timezone_id='Asia/Shanghai',
                        args=['--no-first-run','--no-default-browser-check'])
                except Exception:
                    if session.opened(directory):raise Problem(session.BUSY)
                    raise Problem('独立 Chrome 无法启动，请关闭该账号的旧窗口后重试')
                try:
                    page=session.attach(ctx.pages[0] if ctx.pages else ctx.new_page(),conn,key,profile)
                    if visible:
                        page.bring_to_front()
                        try:page.goto(URL,wait_until='domcontentloaded',timeout=45000)
                        except Exception:
                            raise Problem('登录窗口未能打开店小秘，请检查网络后重试')
                        page.bring_to_front()
                        change(key,'等待登录','请在独立 Chrome 完成登录，5 分钟内有效。若窗口在后台，请点「显示登录窗口」')
                        until=time.monotonic()+300
                        while time.monotonic()<until:
                            with closing(conn()) as db,db:
                                current=db.execute('select status,requested from sync24 where uid=? and account=?',key).fetchone()
                                if not current or current['status']!='等待登录':return
                                if current['requested']=='focus':
                                    db.execute("update sync24 set requested='' where uid=? and account=? and requested='focus'",key)
                                    if ctx.pages:ctx.pages[-1].bring_to_front()
                            if not ctx.pages:raise Problem('需要登录，窗口已关闭，请点击「登录并同步」重试')
                            for tab in ctx.pages:
                                url=urlsplit(tab.url)
                                if url.hostname!='www.dianxiaomi.com':continue
                                if tab.locator('.order-actions-buttons:visible,.vxe-table--body:visible').count() or (
                                        url.path.startswith('/web/home') and tab.get_by_role('link',name='订单',exact=True).first.is_visible()):
                                    page=session.attach(tab,conn,key,profile)
                                    session.check_user(page)
                                    break
                            else:
                                page.wait_for_timeout(700)
                                continue
                            break
                        else:raise Problem('需要登录，窗口已超时，请点击「登录并同步」重试')
                    change(key,'同步中','正在检查登录状态' if inspecting else '按下单时间导出最近 24 小时')
                    with slots:
                        end=int(time.time()) if visible or not job['until_ts'] else job['until_ts']
                        if inspecting:
                            check_page(page)
                            rows=[]
                        else:
                            rows=export_page(page,end)
                            with closing(conn()) as db:day=backlog(db,key,end,bool(job['requested']))
                            if day:
                                try:older=export_page(page,parse_date(day+' 23:59:59'))
                                except Problem:raise
                                except Exception:day='failed'
                        checked=True
                finally:
                    ctx.close()
            with closing(conn()) as c,c:
                c.execute('begin immediate')
                current=c.execute('select status from sync24 where uid=? and account=?',key).fetchone()
                if not current or current[0]!='同步中':return
                if scope(access(c,*key))!=job['scope']:raise Problem('店铺分配已变化，请重新开启')
                record_check(c,key,'正常')
                info='店小秘订单页可用' if inspecting else apply(c,*key,job['scope'],rows)
                if not inspecting and not rows:info='最近 24 小时没有可同步的订单'
                if day=='failed':info+=' · 历史订单待重试'
                elif day:
                    existing=eligible_history(access(c,*key),rows,end)
                    matched=[(s,{k:v for k,v in x.items() if k not in ('deadline','estimate')}) for s,x in older if x and (s,x['id']) in existing]
                    info+=' · '+day+' '+apply(c,*key,job['scope'],matched,source=older)
                    c.execute('insert or replace into flow_days values(?,?,?,?)',(*key,day,int(time.time())))
                now=int(time.time())
                due=(job['due'] if job['due']>now else now+1800) if inspecting else now+300
                c.execute("""update sync24 set status='完成',message=?,stamp=?,due=case when enabled=1 then ? else 0 end
                         where uid=? and account=?""",(info,now,due,*key))
        except Problem as e:
            msg=str(e)
            with closing(conn()) as c,c:
                if scope(access(c,*key))==job['scope']:
                    record_check(c,key,'正常' if checked else ('需登录' if '需要登录' in msg else '未确认'))
            change(key,'需登录' if '需要登录' in msg else '需检查',msg,0 if '分配' in msg else 1800)
        except Exception as e:
            with closing(conn()) as c,c:
                if scope(access(c,*key))==job['scope']:record_check(c,key,'未确认')
            change(key,'需检查','浏览器或导出表异常，请检查登录和网络后重试 · '+type(e).__name__,1800)
        finally:
            locks.close()
            with lock:active.discard(key)
    def probe(key):
        state='需检查';msg='巡检网络异常，暂时无法判断'
        try:
            with closing(conn()) as c:
                areas=access(c,*key)
                if not areas:return
                profile,_=session.owner(c,key[1])
                directory=session.directory(c,folder,*key,profile)
            with session.lock(directory):
                if not (directory/'Default').is_dir():raise Problem('需要登录，请点击登录并同步')
                with sync_playwright() as pw:
                    ctx=pw.chromium.launch_persistent_context(str(directory),channel='chrome',headless=True,timezone_id='Asia/Shanghai')
                    try:check_page(session.attach(ctx.pages[0] if ctx.pages else ctx.new_page(),conn,key,profile))
                    finally:ctx.close()
            state='正常';msg='账号核对通过'
        except Problem as ex:
            msg=str(ex)
            if '需要登录' in msg:state='需登录'
        except Exception:pass
        finally:
            try:
                with closing(conn()) as c,c:
                    if access(c,*key):
                        record_check(c,key,state)
                        c.execute("insert or replace into probe_clock values(?,?,?)",(*key,int(time.time())))
                        if state!='正常':
                            c.execute("update sync24 set status=?,message=? where uid=? and account=? and requested='' and enabled=1",(state,msg,*key))
                        else:
                            c.execute("update sync24 set status='已连接',message=?,due=? where uid=? and account=? and requested='' and enabled=1 and status='需登录'",(msg,int(time.time()),*key))
            finally:
                with lock:active.discard(key)
    def loop():
        with closing(conn()) as c,c:
            c.execute("""update sync24 set status='需重试',requested='',message='服务重启，请重试',due=case when enabled=1 then ? else 0 end
                      where status in ('等待登录','同步中','启动登录')""",(int(time.time()),))
        while True:
            try:
                now=int(time.time())
                with closing(conn()) as c,c:
                    rows=c.execute("""select * from sync24 where requested not in ('','focus') or (enabled=1 and status!='需登录' and due>0 and due<=?)
                       order by requested='login' desc,stamp""",(now,)).fetchall()
                    for j in rows:
                        key=j['uid'],j['account']
                        with lock:
                            if len(active)>=3 or any(a==key[1] for _,a in active):continue
                            ok=c.execute("""update sync24 set status=case when requested='login' then '启动登录' else '同步中' end,
                                 message=case when requested='login' then '正在启动独立 Chrome，请稍候' else '正在连接店小秘' end,
                                 requested='',stamp=?,due=0 where uid=? and account=? and requested=?
                                 and (requested!='' or (enabled=1 and due>0 and due<=?)) and stamp=?""",(now,*key,j['requested'],now,j['stamp'])).rowcount
                            c.commit()
                            if not ok:continue
                            active.add(key)
                        job=dict(j)
                        if not j['requested']:
                            job['until_ts']=now
                            if j['status']=='需登录':job['requested']='inspect'
                        threading.Thread(target=worker,args=(job,),daemon=True).start()
                    for uid,account in c.execute("select s.uid,s.account from sync24 s join dxm d on d.id=s.account join users u on u.id=s.uid left join probe_clock p on p.uid=s.uid and p.account=s.account where s.enabled=1 and u.enabled=1 and s.requested='' and coalesce(p.stamp,0)<=? order by coalesce(p.stamp,0)",(now-1800,)).fetchall():
                        key=uid,account
                        with lock:
                            if len(active)>=3 or any(a==account for _,a in active):continue
                            if not access(c,*key):continue
                            active.add(key)
                        threading.Thread(target=probe,args=(key,),daemon=True).start()
            except Exception as exc:
                print('sync24:',type(exc).__name__,flush=True)
            time.sleep(1.5)
    threading.Thread(target=loop,daemon=True).start()


