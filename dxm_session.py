"""Account-bound Chrome sessions. Never export browser storage."""
from contextlib import contextmanager,closing,ExitStack
import os,re,time,uuid,shutil,psutil
from pathlib import Path
from urllib.parse import urlsplit

class Problem(Exception):pass
class Busy(Problem):pass
BUSY='该账号窗口正开着，请先关闭'
URL='https://www.dianxiaomi.com/web/order/all'

def migrate(c):
    cols={r[1] for r in c.execute('pragma table_info(dxm)')}
    for name,kind in [('expected_user','text'),('verified_user','text'),('verified_at','integer'),('last_check_at','integer'),('ok_streak','integer not null default 0')]:
        if name not in cols:c.execute('alter table dxm add column '+name+' '+kind)
    c.execute("create trigger if not exists fixed_profile before update of profile on dxm when new.profile is not old.profile begin select raise(abort,'profile immutable');end")
    c.execute('create table if not exists probe_clock(uid integer,account integer,stamp integer,primary key(uid,account))')

def owner(c,account):
    row=c.execute('select profile,coalesce(verified_user,expected_user,alias) from dxm where id=?',(account,)).fetchone()
    if type(account)!=int or not row or account<=0:raise Problem('未找到指定账号')
    try:profile=str(uuid.UUID(row[0]))
    except Exception:raise Problem('账号配置目录无效')
    if profile!=row[0] or not row[1]:raise Problem('账号配置不完整')
    return profile,row[1].strip()

def directory(c,folder,uid,account,profile):
    actual,_=owner(c,account)
    who=c.execute('select role from users where id=? and enabled=1',(uid,)).fetchone()
    if not who or actual!=profile:raise Problem('账号与配置目录不一致')
    name=actual if who[0]=='总管理员' else f'user-{int(uid)}-{actual}'
    root=folder/'ChromeProfiles'
    path=root/name
    if root.resolve()!=folder.resolve()/'ChromeProfiles' or path.resolve()!=root.resolve()/name:raise Problem('配置目录异常')
    return path

def opened(path):
    target=os.path.normcase(os.path.abspath(path))
    for proc in psutil.process_iter(['name']):
        if (proc.info['name'] or '').lower() not in ('chrome.exe','chrome','chromium'):continue
        try:
            for arg in proc.cmdline():
                if arg.startswith('--user-data-dir=') and os.path.normcase(os.path.abspath(arg.split('=',1)[1].strip('"')))==target:return True
        except (psutil.NoSuchProcess,psutil.AccessDenied):continue
    return False

@contextmanager
def lock(path):
    import msvcrt
    path.parent.mkdir(parents=True,exist_ok=True)
    with (path.parent/(path.name+'.lock')).open('a+b') as f:
        f.seek(0)
        try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:raise Busy(BUSY)
        if opened(path):raise Busy(BUSY)
        yield

def remove(c,folder,co,account):
    row=c.execute('select profile from dxm where company=? and id=?',(co,account)).fetchone()
    if not row or c.execute('select 1 from binding where account=?',(account,)).fetchone():raise ValueError('请先解除店铺绑定')
    profile,_=owner(c,account)
    root=folder/'ChromeProfiles'
    if root.resolve()!=folder.resolve()/'ChromeProfiles':raise ValueError('目录异常')
    paths=[root/profile]+[p for p in root.glob('user-*-'+profile) if re.fullmatch('user-[0-9]+-'+profile,p.name)]
    with ExitStack() as stack:
        for p in paths:
            if p.resolve()!=root.resolve()/p.name:raise ValueError('目录异常')
            stack.enter_context(lock(p))
        for p in paths:
            if p.is_dir():shutil.rmtree(p)
        for table in ('sync24','inspection','flow_days','probe_clock','flow_edit'):
            c.execute('delete from '+table+' where account=?',(account,))
        c.execute('delete from dxm where id=? and company=?',(account,co))

def check_user(page):
    key=page.desk_key
    with closing(page.desk_conn()) as c,c:
        profile,expected=owner(c,key[1])
        if profile!=page.desk_profile:raise Problem('账号与配置目录不一致')
        name=page.locator('.btn-user .user-name:visible')
        try:name.first.wait_for(timeout=5000)
        except Exception:raise Problem('需检查：无法读取账号身份')
        if name.count()!=1:raise Problem('需检查：账号标识不唯一')
        shown=name.inner_text().strip()
        title=(name.get_attribute('title') or '').strip()
        if not shown or shown!=expected or (title and title!=shown):raise Problem('账号不一致，已阻止操作')
        if not c.execute("""update dxm set verified_user=?,verified_at=? where id=? and profile=?
             and coalesce(verified_user,expected_user,alias)=?""",(shown,int(time.time()),key[1],profile,shown)).rowcount:
            raise Problem('账号不一致，已阻止操作')

def attach(page,conn,key,profile):
    page.desk_key=key
    page.desk_profile=profile
    page.desk_conn=conn
    return page

def order_page(page):
    page.set_default_timeout(9000)
    try:
        page.goto(URL,wait_until='domcontentloaded',timeout=40000)
        if page.locator('input[type=password]:visible').count():raise Problem('需要登录，请点击登录并同步')
        page.wait_for_function("""()=>[...document.querySelectorAll('input[type=password],.order-actions-buttons,.vxe-table--body')].some(e=>e.getClientRects().length)||/\\/login/i.test(location.pathname)""",timeout=20000)
    except Problem:raise
    except Exception:raise Problem('订单页加载超时或网络异常，未确认登录态')
    addr=urlsplit(page.url)
    if page.locator('input[type=password]:visible').count() or re.search(r'/(?:login|signin)(?:[/.]|$)',addr.path,re.I):
        raise Problem('需要登录，请点击登录并同步')
    if addr.netloc!='www.dianxiaomi.com' or addr.scheme!='https' or not addr.path.startswith('/web/order/'):
        raise Problem('页面跳转异常，未确认登录态')
    check_user(page)
    menu=page.locator('.order-actions-buttons button.ant-dropdown-trigger:visible').filter(has_text=re.compile(r'导入\s*[/／]\s*导出|导出订单|订单导出'))
    try:menu.first.wait_for(timeout=5000)
    except Exception:
        if page.locator('.order-actions-buttons:visible,.vxe-table--body:visible').count():raise Problem('需检查：订单页无导出入口，请检查导出权限')
        raise Problem('订单页未加载完成，无法确认')
    if menu.count()!=1:raise Problem('导出入口不唯一')
    return menu

