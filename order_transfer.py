"""Online SQLite backup and non-overwriting restore for a new workstation."""
from contextlib import closing
from pathlib import Path
import os, sqlite3, sys, uuid, datetime

def transfer(source, dest, restoring=False):
    dest.parent.mkdir(parents=True,exist_ok=True)
    if dest.exists() or any(Path(str(dest)+suffix).exists() for suffix in ('-wal','-shm','-journal')):
        raise FileExistsError('目标已存在。为保护订单，不覆盖现有数据库。')
    tmp=dest.with_name(uuid.uuid4().hex+'.partial')
    try:
        with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(tmp)) as out:
            src.backup(out)
            if out.execute('pragma integrity_check').fetchall()!=[('ok',)]:raise ValueError('数据库完整性检查失败')
            count=out.execute('select coalesce(sum(json_array_length(records)),0) from area').fetchone()[0]
            with out:
                out.execute('delete from sessions')
                out.execute('delete from cache_instance')
                out.execute("update sync24 set requested='',enabled=0,due=0,status='需登录',message='迁移后请重新登录'")
                out.execute("update inspection set state='需登录'")
                out.execute("update flow set state='unknown',note='迁移前任务未完成，请先核对' where state in ('queued','running','sent') or payload=?",('{"awaitTrack":true}',))
            if out.execute('pragma integrity_check').fetchall()!=[('ok',)]:raise ValueError('校验失败')
        tmp.rename(dest)
        print('恢复完成' if restoring else '备份完成',count,'单',dest)
    finally:
        tmp.unlink(missing_ok=True)

if __name__=='__main__':
    root=Path(os.getenv('ORDER_DB') or Path(os.environ['LOCALAPPDATA'])/'FulfillmentDesk')
    db=root/'orders.sqlite'
    if len(sys.argv)==1:
        transfer(db,root/'backups'/datetime.datetime.now().strftime('orders-%Y%m%d-%H%M%S.sqlite'))
    elif len(sys.argv)==3 and sys.argv[1]=='restore':
        transfer(Path(sys.argv[2]),db,True)
    else:sys.exit('请拖入一个备份文件。')
