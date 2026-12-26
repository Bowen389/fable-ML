"""Run with python -m market_cycle [--latest] [--audit]."""
import argparse
import re
import subprocess
import tempfile
from pathlib import Path
import pandas as pd
from .reports import write_report


def git(root,*args):
    return subprocess.check_output(['git','-C',str(root),*args])


def materialize(root,dest,ref):
    """Only import bar files from the selected Git object. Never execute its code."""
    sha=git(root,'rev-parse','--verify',ref+'^{commit}').decode().strip()
    files=git(root,'ls-tree','-r','--name-only',sha,'--','data/bars','data/broad_kline.csv')
    for name in files.decode().splitlines():
        if re.fullmatch(r'data/(broad_kline\.csv|bars/\d{4}-\d{2}\.csv(\.gz)?)',name):
            target=dest/name
            target.parent.mkdir(parents=True,exist_ok=True)
            target.write_bytes(git(root,'show',sha+':'+name))
    return sha


def main():
    parser=argparse.ArgumentParser(description='CS2 · 大盘波段模拟（只读行情，无交易接口）')
    source=parser.add_mutually_exclusive_group()
    source.add_argument('--latest',action='store_true',help='从 origin 的 main 获取行情，保持当前分支不动')
    source.add_argument('--root',type=Path,help='本地数据仓库目录')
    parser.add_argument('--out',type=Path,default=Path('cycle_output'))
    period=parser.add_mutually_exclusive_group()
    period.add_argument('--start',help='以 YYYY-MM-DD 为首个可发信号的日期，之前保持空仓')
    period.add_argument('--audit',action='store_true',help='额外运行费用、窗口、随机对照')
    parser.add_argument('--as-of',help='北京时间观察日 YYYY-MM-DD，仅作历史回放')
    args=parser.parse_args()
    now=pd.Timestamp.now(tz='Asia/Shanghai').tz_localize(None).normalize()
    today=pd.Timestamp(args.as_of).normalize() if args.as_of else now
    if today>now:
        parser.error('观察日不可晚于今天')
    root=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        if args.latest:
            git(root,'fetch','--no-tags','--no-recurse-submodules','origin','refs/heads/main')
            src=Path(tmp)
            version=materialize(root,src,'FETCH_HEAD')
        else:
            src=args.root or root
            version='local'
        start=pd.Timestamp(args.start).normalize() if args.start else None
        md=write_report(src,args.out,today,args.audit,version,start)
    print('\n'.join(md[:md.index('## 历史模拟')]))
    print((args.out/'latest.md').resolve())


if __name__=='__main__':
    main()
