"""Operate visible controls in the account's existing isolated browser only."""
import re, time, tempfile
from pathlib import Path
from urllib.parse import urlsplit

import dxm_sync as dx

class Stop(Exception):pass

STEPS={
 'audit': ('paid?go=m100',('审核',),('已付款','待审核'),('待处理','已审核')),
 'number': ('approved?go=m101',('申请运单号',),('待处理','已审核'),('运单号申请','待打单','待打单（有货）')),
 'allocate': ('processed/self_warehouse?go=m10201',('移入待打单',),('运单号申请',),('待打单','待打单（有货）','待打单（缺货）')),
 'label': ('allocated/has?go=m10301',('打印面单','PDF打印'),('待打单','待打单（有货）'),()),
 'ship': ('allocated/has?go=m10301',('提交发货','发货'),('待打单','待打单（有货）'),('已发货','发货成功','已签收')),
}
GROUPS={
 'address':('收货地址','收件人信息','收货信息'),
 'customs':('报关信息','报关资料'),
 'channel':('物流信息','物流方式')
}
FIELDS={
 'address':{'recipient':['收件人','收货人','姓名'],'phone':['联系电话','电话','手机号码'],'zip':['邮编','邮政编码'],'mobile':['手机'],'district':['区/县'],'house':['门牌号'],'company':['公司'],'tax':['税号'],'province':['州/省','省/州','省州','都道府县'],'city':['城市','市区'],'street':['地址1','详细地址','街道地址'],'street2':['地址2']},
 'customs':{'material':['材质'],'purpose':['用途'],'importHs':['进口海关编码'],'maker':['制造商识别码'],'exportValue':['出口申报金额'],'cn':['中文名称','中文报关名','中文品名','报关中文名'],'en':['英文名称','英文报关名','英文品名','报关英文名'],'weight':['申报重量','申报重量(g)','报关重量(g)','重量(g)'],'value':['申报金额','申报单价','申报价值','报关单价'],'hs':['海关编码','HS编码']},
 'channel':{'carrier':['物流方式','物流渠道']}
}
def guard(ok,msg):
    if not ok:raise Stop(msg)
def verify(page):
    url=urlsplit(page.url)
    guard(url.scheme=='https' and url.netloc=='www.dianxiaomi.com' and url.path.startswith('/web/order/') and not page.locator('input[type=password]:visible').count(),'需要登录，请在账号与店铺中重新登录')
def read_order(page,r,shop):
    # Keep the original order date in the window even after the initial 24 hours.
    end=min(int(time.time()),dx.parse_date(r['time'])+43200)
    rows=dx.export_page(page,end)
    own=[x for s,x in rows if s==shop and x and x['id']==r['id']]
    guard(len(own)==1,'未找到唯一的同店订单，可能已拆单或导出范围不符')
    x=own[0]
    guard(x['sku']==r['sku'],'店小秘 SKU 与本地不一致，已停止提交')
    guard(x['qty']==r['qty'],'店小秘商品数量与本地不一致，已停止提交')
    if x.get('pkg')!=r['pkg']:
        raise Stop('包裹号已变化，本地 '+r['pkg']+'，店小秘 '+str(x.get('pkg') or '缺失')+'。请同步订单后重新打开核对，未提交修改')
    return x

def exact(words):
    return re.compile(r'^\s*(?:'+'|'.join(re.escape(s).replace('/',chr(92)+'/') for s in words)+r')\s*$')
def unique(loc,msg):
    loc=loc.filter(visible=True)
    guard(loc.count()==1,msg)
    return loc
def control(root,words):
    return unique(root.get_by_text(exact(words)),'无法唯一定位「'+words[0]+'」，操作已停止')
def locate(page,r,shop,action):
    route=STEPS[action][0] if action in STEPS else ('paid?go=m100' if r['stage'] in ('已付款','待审核') else 'approved?go=m101')
    page.set_default_timeout(8000)
    page.goto('https://www.dianxiaomi.com/web/order/'+route,wait_until='domcontentloaded',timeout=38000)
    verify(page)
    page.get_by_text('导入/导出',exact=True).filter(visible=True).first.wait_for()
    pkg=page.get_by_text(r['pkg'],exact=True).filter(visible=True)
    try:pkg.first.wait_for(timeout=3000)
    except Exception:
        search=page.get_by_placeholder(re.compile('订单号|包裹号')).filter(visible=True)
        if search.count()!=1:
            control(page,['搜索']).click()
        box=unique(search,'找不到订单搜索框，请核对店小秘页面')
        box.fill(r['id'])
        box.press('Enter')
        try:pkg.first.wait_for(timeout=8000)
        except Exception:raise Stop('当前状态页找不到指定包裹，请先刷新订单')
    verify(page)
    anchor=unique(pkg,'包裹号不唯一')
    # An order header and its following product row may be siblings.
    dx.session.check_user(page)
    row=anchor.locator('xpath=ancestor::tr[1]')
    guard(row.count()==1,'未识别订单表格')
    header=row.inner_text()
    guard(re.search(r'Amazon\s*[:：]\s*'+re.escape(shop)+r'(?=\s*[\]】」\n]|$)',header,re.I),'店铺标识与绑定不一致')
    if r['id'] not in header:
        row=row.locator('xpath=following-sibling::tr[1]')
    guard(row.count()==1 and re.findall(r'\b\d{3}-\d{7}-\d{7}\b',row.inner_text())==[r['id']],'无法唯一匹配 Amazon 订单')
    return row

def editor(page,row,group):
    if row is not None:control(row,['详情','订单详情']).click()
    scope=page.locator('.order-detail-content:visible')
    scope.first.wait_for()
    scope=unique(scope,'存在多个详情窗口')
    tab=scope.locator('.order-detail-content__nav-item').filter(has_text=exact(GROUPS[group]))
    unique(tab,'无法定位详情页签').click()
    header=scope.locator('.order-detail-content__header')
    header.filter(has_text=GROUPS[group][0]).wait_for()
    edit=scope.get_by_text('编辑',exact=True).filter(visible=True)
    edit.first.wait_for()
    unique(edit,'未识别编辑入口').click()
    save=scope.get_by_text('保存',exact=True).filter(visible=True)
    save.first.wait_for()
    verify(page)
    scope.locator('.ant-select-selector:visible' if group=='channel' else '.ant-form-item input:visible').first.wait_for()
    return scope,unique(save,'保存按钮不唯一')
def field(root,names):
    labels=re.compile(r'^\s*\*?\s*(?:'+'|'.join(r'\s*'.join(re.escape(c) for c in n) for n in names)+r')\s*[:：]?\s*$')
    items=root.locator('.ant-form-item:visible').filter(has=root.page.locator('.ant-form-item-label label').filter(has_text=labels))
    if items.count()!=1:return None
    if '物流方式' in names:
        return unique(items.locator('.ant-select-selector'),'无法确定物流方式选择器')
    inp=items.locator('input:visible:not([readonly]):not([disabled]),textarea:visible')
    return inp if inp.count()==1 else None

def channel_options(el,keep=False):
    box=el.page.locator('.ant-select-dropdown:visible .ant-select-item-option:visible')
    el.click()
    try:
        box.first.wait_for(timeout=4500)
        result=[(o.get_attribute('title') or o.inner_text()).strip() for o in box.all() if o.get_attribute('aria-disabled')!='true']
        guard(result and all(result) and len(set(result))==len(result),'物流方式为空或重名，请核对')
        return result
    finally:
        if not keep:el.page.keyboard.press('Escape')

def get_fields(root,group,keep=False):
    out={}
    for key,names in FIELDS[group].items():
        loc=field(root,names)
        if loc is None:continue
        if key=='carrier':
            guard(root.get_by_text('自动获取',exact=True).locator('xpath=ancestor::label[1]').locator('input:checked').count()==1,'当前非自动获取模式，未修改物流')
            selected=loc.locator('.ant-select-selection-item')
            out[key]=(selected.get_attribute('title') or selected.inner_text()).strip() if selected.count()==1 else ''
            out['_choices']=channel_options(loc,keep)
        else:out[key]=loc.input_value().strip()
    required={'address':('recipient','city','street'),'customs':('cn','en','weight','value'),'channel':('carrier',)}
    guard(all(k in out for k in required[group]),'表单缺少必需字段或有多件商品，请人工核对')
    return out

def channel_match(page,value):
    options=page.locator('.ant-select-dropdown:visible .ant-select-item-option:visible')
    for _ in range(20):
        names=options.evaluate_all("es=>es.map(e=>(e.title||e.innerText).trim())")
        hits=[i for i,x in enumerate(names) if x==value]
        guard(len(hits)<2,'当前列表存在同名物流渠道，未提交')
        if hits:
            item=options.nth(hits[0])
            guard(item.get_attribute('aria-disabled')!='true' and (item.get_attribute('title') or item.inner_text()).strip()==value,'所选渠道不可用，请刷新订单')
            return item
        page.wait_for_timeout(150)
    raise Stop('未找到所选渠道，请刷新订单核对可用物流方式')

def modify(page,root,group,patch):
    for k,value in patch.items():
        el=field(root,FIELDS[group][k])
        guard(el is not None,'目标字段不可用')
        if k=='carrier':
            option=channel_match(page,value)
            option.click()
            page.locator('.ant-select-dropdown:visible').first.wait_for(state='hidden')
        else:
            el.fill(value)
            el.press('Tab')
    check={'carrier':el.locator('.ant-select-selection-item').inner_text().strip()} if group=='channel' else get_fields(root,group)
    guard(all(check.get(k)==v for k,v in patch.items()),'页面未接受填写值，未提交')

def only_current(page):
    confirm=page.locator('.ant-modal:visible').filter(has_text='是否确认修改报关信息')
    confirm.first.wait_for(timeout=4500)
    dialog=unique(confirm,'无法核对报关修改范围')
    radio=unique(dialog.locator('label').filter(has_text=exact(['仅修改当前订单'])),'无法限定当前订单，停止提交')
    radio.click()
    guard(radio.locator('input[type=radio]:checked').count()==1 and dialog.locator('input[type=radio]:checked').count()==1,'无法确认只修改当前订单')
    control(dialog,['确定']).click()

def pdf_download(page,button):
    with tempfile.TemporaryDirectory() as tmp:
        with page.expect_download(timeout=25000) as ev:button.click()
        file=ev.value
        try:
            path=Path(tmp)/'label.pdf'
            file.save_as(path)
            guard(path.stat().st_size<=10_000_000,'面单超过 10 MB')
            b=path.read_bytes()
            guard(b.startswith(b'%PDF-') and b'%%EOF' in b[-2048:],'下载结果不是有效 PDF')
            return b
        finally:file.delete()

def run(page,r,shop,op,patch,before,mark,*,missing=None,verified=None):
    # Opening an editor only needs the exact package in the approved orders list.
    # An explicit reconciliation or the first write still checks the full export.
    current=dict(r) if missing else dict(verified) if verified else read_order(page,r,shop)
    if op=='refresh':
        bundle={}
        if current['stage'] in ('已付款','待审核','已审核','待处理'):
            row=None
            reuse=False
            for group in GROUPS:
                if missing and group not in missing:continue
                try:
                    if not reuse:row=locate(page,current,shop,group)
                    scope,save=editor(page,None if reuse else row,group)
                    bundle[group]=get_fields(scope,group)
                    if group!='channel':
                        control(scope,['返回']).click()
                        save.wait_for(state='hidden')
                        reuse=True
                except dx.Problem:raise
                except Exception:
                    if missing and not bundle and row is None:raise
                    reuse=False
        if missing:
            guard(bundle,'未能读取订单资料，请检查店小秘登录和权限')
            if 'channel' in bundle:current['carrier']=bundle['channel']['carrier']
        return current,bundle,None
    stage=current['stage']
    guard(all((current.get(f) or '')==(r.get(f) or '') for f in ('stage','track','carrier')),'店小秘状态或物流信息已变化，请刷新后重新确认')
    group=op.removeprefix('read_')
    if group in GROUPS:
        guard(stage in ('已付款','待审核','待处理','已审核'),'此阶段不允许修改，请刷新')
        root,save=editor(page,locate(page,current,shop,group),group)
        values=get_fields(root,group,keep=op=='channel')
        if op.startswith('read_'):return current,values,None
        if op=='channel':
            guard(before.get('carrier')==values.get('carrier'),'店小秘已选物流方式有变化，请刷新订单')
        else:guard(before==values,'店小秘字段已变化，请重新读取后核对')
        guard(patch and all(k in values for k in patch),'请先读取可编辑字段')
        modify(page,root,group,patch)
        verify(page)
        dx.session.check_user(page)
        mark()
        save.click()
        if group=="customs":only_current(page)
        save.wait_for(state='hidden')
        root,_=editor(page,locate(page,current,shop,group),group)
        values=get_fields(root,group)
        guard(all(values.get(k)==v for k,v in patch.items()),'回读与提交值不一致')
        if group=='channel':current['carrier']=values['carrier']
        return current,values,None
    _,words,allowed,after=STEPS[op]
    guard(stage in allowed,'当前阶段不能执行此操作')
    if op=='number':guard(not current.get('track') and current.get('carrier'),'需先设置物流渠道且未取号')
    if op in ('allocate','ship','label'):guard(current.get('track'),'尚未获取国际运单号')
    row=locate(page,current,shop,op)
    button=control(row,words)
    guard(not page.locator('table tbody input[type=checkbox]:checked').count(),'存在已选订单，请核对')
    verify(page)
    if op=='label':return current,{},pdf_download(page,button)
    dx.session.check_user(page)
    mark()
    button.click()
    dialog=page.get_by_role('dialog').filter(visible=True)
    try:dialog.first.wait_for(timeout=2000)
    except Exception:pass
    if dialog.count():
        verify(page)
        dlg=unique(dialog,'出现多个窗口')
        msg=dlg.inner_text()
        guard((r['pkg'] in msg or r['id'] in msg) and any(w in msg for w in words) and '批量' not in msg,'确认窗口需要人工核对')
        guard(len(set(re.findall(r'\b\d{3}-\d{7}-\d{7}\b',msg))-{r['id']})==0,'窗口中出现其他订单')
        control(dlg,['确定','确认','确认'+words[0]]).click()
    try:button.wait_for(state='hidden',timeout=8000)
    except Exception:pass
    updated=read_order(page,r,shop)
    if op=='number':
        for delay in (4,10,20):
            if updated.get('track') or updated['stage'] not in (*allowed,'运单号申请'):break
            time.sleep(delay)
            updated=read_order(page,r,shop)
    guard(updated['stage'] in after,'状态暂未推进')
    if op=='ship':guard(updated.get('track')==current['track'],'发货运单号不一致')
    return updated,{},None





