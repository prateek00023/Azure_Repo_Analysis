"""Azure acquired-repository metadata analyzer; read-only to user/source repositories.

Reuses the supplied original repository analyzer for code metrics, while extracting
Azure collaboration metadata via REST and preserving acquisition archives separately.
"""
import argparse
import base64
from contextlib import contextmanager
import csv
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import traceback
from urllib.parse import quote

from azure_metadata_provider import AzureClient, AzureApiError, parse_azure_url
from acquisition_archive_reader import load_archive

ROOT = Path(__file__).resolve().parent
CORE = ROOT/'repo_analysis_tool'/'Repo_analysis_tool.py'


def envfile(path):
    if not path.is_file(): return
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line: continue
        k, v = line.split('=', 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def run(command, env=None, cwd=None):
    cp = subprocess.run(command, env=env, cwd=cwd, text=True, capture_output=True, errors='replace')
    if cp.returncode:
        # Git/Python errors may echo secrets in URLs: strip PAT from stdout/stderr.
        output = (cp.stderr or cp.stdout)[-1000:]
        for key in ('AZURE_SOURCE_PAT','AZURE_TARGET_PAT','AZURE_PAT'):
            token = os.getenv(key)
            if token: output=output.replace(token, '[REDACTED]')
        raise RuntimeError(f'Command exited {cp.returncode}: {output}')
    return cp


def clone_isolated(url, dest, token):
    if dest.exists():
        raise RuntimeError('Clone destination already exists: '+str(dest))
    env = os.environ.copy()
    # Basic auth injected in child env, never placed in clone URL, logs, or .git config.
    if token:
        b64 = base64.b64encode((':'+token).encode()).decode()
        env['GIT_CONFIG_COUNT'] = '1'
        env['GIT_CONFIG_KEY_0'] = 'http.https://dev.azure.com/.extraheader'
        env['GIT_CONFIG_VALUE_0'] = 'AUTHORIZATION: Basic '+b64
    run(['git','clone','--no-single-branch',url,str(dest)], env=env)
    # Don't retain auth tokens in cloned repo.
    run(['git','-C',str(dest),'rev-parse','--is-inside-work-tree'])


def next_clone_path(root, name):
    """Choose a new persistent path without deleting or overwriting an old clone."""
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    candidate = root/name
    suffix = 2
    while candidate.exists():
        candidate = root/(name+'_'+str(suffix))
        suffix += 1
    return candidate


@contextmanager
def clone_destination(repo, safe_name, clone_dir=None):
    if clone_dir:
        yield next_clone_path(clone_dir, safe_name), True
        return
    with tempfile.TemporaryDirectory(prefix='azure_repo_analysis_') as workspace:
        yield Path(workspace)/repo, False


def choose_branch(path, name):
    if not name: return
    # only working on isolated temporary clone
    run(['git','-C',str(path),'checkout','--detach','refs/remotes/origin/'+name])


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str), encoding='utf-8')
    tmp.replace(path)


def write_csv(path, rows, columns):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=columns,extrasaction='ignore'); w.writeheader(); w.writerows(rows)


def summarize(prs):
    return {'count':len(prs), 'active':sum(x.get('status')=='active' for x in prs),
            'completed':sum(x.get('status')=='completed' for x in prs),
            'abandoned':sum(x.get('status')=='abandoned' for x in prs),
            'comments':sum(len(t.get('comments',[])) for p in prs for t in p.get('extracted_threads',[])),
            'reviewers':len({str(r.get('id')) for p in prs for r in p.get('reviewers',[]) if r.get('id')}),
            'incomplete_details':sum(bool(p.get('extraction_error')) for p in prs)}


def mark_incomplete_pr_metrics(code_dir, reason):
    """Prevent original blacklist OK from being presented as verified on partial PR data."""
    for path in code_dir.rglob('*.csv'):
        if path.name not in ('summary_all.csv','summary_metadata.csv','legacy.csv'): continue
        with path.open(encoding='utf-8-sig',newline='') as f:
            reader=csv.DictReader(f); fields=reader.fieldnames or []; rows=list(reader)
        if not fields: continue
        if 'blacklist_status' in fields:
            for row in rows: row['blacklist_status']='UNKNOWN_INCOMPLETE_DATA'
            write_csv(path,rows,fields)
    for path in code_dir.rglob('*_report.json'):
        try:
            data=json.loads(path.read_text(encoding='utf-8'))
            if 'github_prs' in data:
                data['github_prs']['blacklist_status']='UNKNOWN_INCOMPLETE_DATA'
                data['github_prs']['azure_pr_coverage_warning']=reason
                write_json(path,data)
        except (ValueError,OSError): pass


def analyze_one(args, url, branch, root_out, archive):
    org, project, repo = parse_azure_url(url)
    safe = re.sub('[^A-Za-z0-9_.-]','_', org+'__'+project+'__'+repo)
    target = root_out/safe
    target.mkdir(parents=True,exist_ok=True)
    output = {'url':url,'branch':branch,'status':'running','errors':[],'coverage':{}}
    write_json(target/'analysis_status.json', output)
    try:
        # Always fetch metadata first, so the base engine's PR metrics and blacklist
        # consume Azure records rather than empty GitHub results.
        historical=load_archive(archive,repo,url)
        write_json(target/'acquisition_archive_snapshot.json',historical)
        output['historical_archive_status']=historical['status']
        output['historical_archive_path']=historical.get('archive_path')
        output['historical_pr_count']=historical['historical_pr_count']
        client=AzureClient(org,project,args.pat)
        metadata=None
        try:
            metadata=client.extract(repo,work_items=args.work_items,ci=not args.no_ci,detail=not args.no_pr_details)
            write_json(target/'azure_native_metadata.json',metadata)
            prs=metadata['pull_requests']
            stats=summarize(prs)
            write_csv(target/'azure_pr_summary.csv', [{
                'id':p.get('pullRequestId'), 'title':p.get('title'), 'status':p.get('status'),
                'created':p.get('creationDate'), 'closed':p.get('closedDate'),
                'creator':(p.get('createdBy') or {}).get('displayName'),
                'source_branch':p.get('sourceRefName'),'target_branch':p.get('targetRefName'),
                'reviewer_count':len(p.get('reviewers',[])), 'thread_count':len(p.get('extracted_threads',[])),
                'detail_error':p.get('extraction_error','')
            } for p in prs], ['id','title','status','created','closed','creator','source_branch','target_branch','reviewer_count','thread_count','detail_error'])
            output['native_pr_stats']=stats
            output['coverage'].update(metadata['coverage'])
            output['coverage']['pull_request_details']='partial' if stats['incomplete_details'] else ('disabled' if args.no_pr_details else 'complete')
        except (AzureApiError,ValueError) as exc:
            output['errors'].append('Azure metadata: '+str(exc))
            output['coverage']['azure_api']='failed'
        from azure_pr_bridge import payload
        pr_data=payload((metadata or {}).get('pull_requests',[]),historical)
        if args.acquired and historical['status'] != 'loaded':
            pr_data['coverage']['complete']=False
            pr_data['coverage']['status']='acquired_source_archive_missing'
        if metadata is None and not pr_data['prs']:
            pr_data['coverage']['status']='unavailable'
            pr_data['coverage']['complete']=False
        if args.no_pr_details and pr_data['prs']:
            pr_data['coverage']['complete']=False
            pr_data['coverage']['status']='details_disabled'
        if metadata and stats['incomplete_details']:
            pr_data['coverage']['complete']=False
            pr_data['coverage']['status']='native_details_partial'
        if not pr_data['coverage']['complete']:
            output['errors'].append('PR coverage incomplete: '+pr_data['coverage']['status'])
        output['pr_reconciliation']=pr_data['coverage']
        write_json(target/'reconciled_prs.json',pr_data)
        with clone_destination(repo,safe,args.clone_dir) as (source,persistent):
            if persistent:
                output['clone_path']=str(source)
            clone_isolated(url, source, args.pat)
            choose_branch(source, branch)
            cmd=[sys.executable, str(CORE), '--input',str(source),'--output-dir',str(target/'code_analysis'), '--mode',args.mode]
            env=os.environ.copy()
            env['AZURE_ANALYZER_PR_DATA']=str((target/'reconciled_prs.json').resolve())
            process=subprocess.run(cmd,cwd=str(ROOT/'repo_analysis_tool'),env=env,capture_output=True,text=True,errors='replace')
            stdout=process.stdout[-100000:]+'\n'+process.stderr[-100000:]
            for secret in (args.pat,):
                if secret: stdout=stdout.replace(secret,'[REDACTED]')
            (target/'analysis_console.log').write_text(stdout,encoding='utf-8')
            if process.returncode: raise RuntimeError(f'Original analyzer failed (exit {process.returncode}). See analysis_console.log')
            reports=list((target/'code_analysis').rglob('*_report.json'))
            if not reports: raise RuntimeError('Original analyzer produced no repository JSON report')
            code_report=json.loads(reports[0].read_text(encoding='utf-8'))
            output['code_report']=str(reports[0].relative_to(target))
            loc=code_report.get('ground_truth',{}).get('loc',{})
            output['coverage']['scc']='unavailable' if loc.get('source')=='none' else 'measured'
            if not pr_data['coverage']['complete']:
                mark_incomplete_pr_metrics(target/'code_analysis',pr_data['coverage']['status'])
            metrics=code_report.get('github_prs',{})
            output['blacklist_status']=metrics.get('blacklist_status','UNAVAILABLE') if pr_data['coverage']['complete'] else 'UNKNOWN_INCOMPLETE_DATA'
            output['pr_velocity_profile']=metrics.get('pr_velocity_profile','N/A')
        output['status']='partial' if output['errors'] or output['coverage'].get('scc')=='unavailable' else 'complete'
    except Exception as exc:
        output['status']='failed'
        output['errors'].append(str(exc))
    write_json(target/'analysis_status.json',output)
    return output


def arguments(argv=None):
    p=argparse.ArgumentParser(description='Read-only Azure DevOps acquired repo metadata analyzer')
    group=p.add_mutually_exclusive_group(required=True)
    group.add_argument('--repo-url',help='https://dev.azure.com/ORG/PROJECT/_git/REPO')
    group.add_argument('--projects',help='CSV with repo_url,branch (optional project_name)')
    p.add_argument('--branch',default='',help='Remote branch for single repo; default is HEAD')
    p.add_argument('--output',default='./azure_analysis_output')
    p.add_argument('--clone-dir',help='Keep repository clones under this directory instead of deleting temporary clones')
    p.add_argument('--archive-dir',help='Optional preserved v0.6 acquisition output archive')
    p.add_argument('--mode',choices=['stage1','stage2','full'],default='full')
    p.add_argument('--work-items',action='store_true',help='Fetch PROJECT-wide Azure Boards work items')
    p.add_argument('--no-ci',action='store_true')
    p.add_argument('--no-pr-details',action='store_true')
    p.add_argument('--acquired',action='store_true',help='Require source acquisition archive for historical PR completeness')
    p.add_argument('--dry-run',action='store_true')
    p.add_argument('--pat-env',default='AZURE_TARGET_PAT',help='Environment variable holding PAT')
    return p.parse_args(argv)


def load_rows(args):
    if args.repo_url: return [(args.repo_url,args.branch)]
    path=Path(args.projects)
    with path.open(newline='',encoding='utf-8-sig') as f:
        rdr=csv.DictReader(f)
        if not rdr.fieldnames or 'repo_url' not in rdr.fieldnames: raise ValueError('CSV requires repo_url header')
        rows=[(x.get('repo_url','').strip(),x.get('branch','').strip()) for x in rdr]
    if not rows: raise ValueError('Empty CSV')
    seen=set()
    for u,b in rows:
        parse_azure_url(u)
        key=(u.casefold(),b.casefold())
        if key in seen: raise ValueError('Duplicate repository+branch in CSV: '+u)
        seen.add(key)
    return rows


def combine_original_sheets(root_out, statuses):
    """Preserve original columns; consolidate all per-repository CSVs at root."""
    names=('summary_all.csv','summary_metadata.csv','legacy.csv')
    for name in names:
        columns=[]; rows=[]
        for status in statuses:
            if status['status']=='failed': continue
            org,proj,repo=parse_azure_url(status['url'])
            safe=re.sub('[^A-Za-z0-9_.-]','_',org+'__'+proj+'__'+repo)
            path=root_out/safe/'code_analysis'/name
            if not path.exists(): continue
            with path.open(encoding='utf-8-sig',newline='') as f:
                reader=csv.DictReader(f)
                for h in reader.fieldnames or []:
                    if h not in columns: columns.append(h)
                rows.extend(reader)
        if columns: write_csv(root_out/name,rows,columns)
    combined=[]
    for status in statuses:
        org,proj,repo=parse_azure_url(status['url'])
        safe=re.sub('[^A-Za-z0-9_.-]','_',org+'__'+proj+'__'+repo)
        path=root_out/safe/'code_analysis'/'legacy.csv'
        records=[]
        if path.exists():
            with path.open(encoding='utf-8-sig',newline='') as f: records=list(csv.DictReader(f))
        if not records: records=[{}]
        for record in records:
            combined.append({'Project Name':proj, 'Repository Target':status['url'],
                'Requested Branch':status['branch'], 'Analysis Status':status['status'],
                'PR Data Coverage':status.get('pr_reconciliation',{}).get('status','unavailable'),
                'Verified Blacklist Status':status.get('blacklist_status','UNAVAILABLE'),
                'Analysis Error':'; '.join(status['errors']),**record})
    fields=[]
    for row in combined:
        for key in row:
            if key not in fields: fields.append(key)
    write_csv(root_out/'combined_legacy.csv',combined,fields)


def main(argv=None):
    args=arguments(argv)
    envfile(ROOT/'.env')
    try: rows=load_rows(args)
    except (ValueError,OSError) as exc:
        print('[ERROR]',exc,file=sys.stderr); return 2
    for url,branch in rows: parse_azure_url(url)
    if args.dry_run:
        for url,branch in rows: print('PLAN',url,'branch=',branch or 'remote HEAD')
        return 0
    args.pat=os.getenv(args.pat_env,'')
    if not args.pat: print('[ERROR] Missing PAT in '+args.pat_env,file=sys.stderr); return 2
    root_out=Path(args.output).resolve(); root_out.mkdir(parents=True,exist_ok=True)
    statuses=[]
    for url,branch in rows:
        print('Analyzing',url,flush=True)
        status=analyze_one(args,url,branch,root_out,args.archive_dir)
        statuses.append(status)
        print(' =>',status['status'],flush=True)
    combine_original_sheets(root_out,statuses)
    write_csv(root_out/'batch_status.csv',[{'url':s['url'],'branch':s['branch'],'status':s['status'],'error':'; '.join(s['errors'])} for s in statuses],['url','branch','status','error'])
    return 1 if any(s['status']=='failed' for s in statuses) else 3 if any(s['status']=='partial' for s in statuses) else 0

if __name__=='__main__': sys.exit(main())
