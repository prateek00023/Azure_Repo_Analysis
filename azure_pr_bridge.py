"""Reconcile Azure native and source-archive PR records for original metric engine.

Never infer an original PR from a re-created destination PR without a source key.
"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path


def _items(value):
    if isinstance(value, list): return value
    if isinstance(value, dict):
        for key in ('pull_requests','pullRequests','prs','value','items'):
            if isinstance(value.get(key), list): return value[key]
    return []


def _str(value):
    return str(value or '').strip()


def _source_key(pr):
    # Only explicit provenance allows merging source-history and destination entries.
    for field in ('original_pr_id','source_pr_id','originalPullRequestId'):
        if pr.get(field) is not None: return _str(pr[field])
    desc = _str(pr.get('description') or pr.get('body'))
    for pattern in (r'(?im)^\s*(?:Original|Source)\s+PR\s*(?:ID|#)\s*:\s*#?(\d+)',
                    r'(?im)^\s*Source\s+Pull\s+Request\s*:\s*#?(\d+)'):
        m=re.search(pattern,desc)
        if m: return m.group(1)
    return ''


def _record_key(pr):
    for field in ('original_pr_id','source_pr_id','originalPullRequestId',
                  'pullRequestId','number','iid','id','source_id'):
        if pr.get(field) is not None:
            return _str(pr[field])
    return ''


def _is_migration_pr_record(path, value):
    normalized = str(path).replace('\\', '/').lower()
    name = normalized.rsplit('/', 1)[-1]
    return (('/pull_requests/' in '/' + normalized or normalized.startswith('pull_requests/'))
            and name.startswith('pr_') and name.endswith('.json')
            and isinstance(value, dict) and isinstance(value.get('pr'), dict))


def _unwrap_migration_pr(value):
    """Convert an acquisition pr_*.json envelope to the native PR shape."""
    pr = dict(value['pr'])
    source_id = _record_key(pr)
    if source_id:
        pr.setdefault('original_pr_id', source_id)
    if 'extracted_threads' not in pr:
        pr['extracted_threads'] = value.get('threads') or []
    if 'extracted_iterations' not in pr:
        pr['extracted_iterations'] = value.get('iterations') or []
    if 'linked_work_items' not in pr:
        pr['linked_work_items'] = value.get('linked_work_items') or []
    return pr


def _archive_prs(archive):
    detailed = []
    indexed = []
    for path, value in (archive.get('files') or {}).items():
        normalized = str(path).replace('\\', '/').lower()
        fname = normalized.rsplit('/', 1)[-1]
        if _is_migration_pr_record(path, value):
            detailed.append(_unwrap_migration_pr(value))
            continue
        if fname == 'index.json' and isinstance(value, dict):
            for item in value.get('pull_requests') or value.get('pullRequests') or []:
                if not isinstance(item, dict):
                    continue
                # The index is only a fallback when detailed records are absent.
                indexed.append({
                    'original_pr_id': item.get('source_id'),
                    'pullRequestId': item.get('source_id'),
                    'status': item.get('status'),
                    'title': item.get('title'),
                    'author': item.get('author'),
                    'creationDate': item.get('created_at'),
                    'closedDate': item.get('closed_at'),
                    'reviewers': item.get('reviewers') or [],
                })
            continue
        if any(x in fname for x in ('pull_request','pullrequest','all_prs','prs.json')):
            detailed.extend(x for x in _items(value) if isinstance(x, dict))
    return detailed or indexed


def _migration_mapping(archive):
    """Return destination-to-source IDs and source IDs covered by pr_mapping."""
    destination_to_source = {}
    mapped_sources = set()
    found = False
    for path, value in (archive.get('files') or {}).items():
        if Path(path).name.lower() != 'pr_mapping.json' or not isinstance(value, dict):
            continue
        found = True
        for source_id, record in value.items():
            source_key = _str(source_id)
            if not source_key or not isinstance(record, dict):
                continue
            mapped_sources.add(source_key)
            destination_id = (record.get('destination_id') or record.get('target_pr_id')
                              or record.get('destinationPullRequestId'))
            if destination_id is not None:
                destination_to_source[_str(destination_id)] = source_key
    return destination_to_source, mapped_sources, found


def normalize_pr(pr, source='native'):
    status = _str(pr.get('status') or pr.get('state') or pr.get('lifecycle_status')).lower()
    status = {'active':'open','completed':'merged','abandoned':'closed','declined':'closed'}.get(status,status)
    if status not in ('open','merged','closed'): status='closed'
    created=pr.get('creationDate') or pr.get('created_at')
    closed=pr.get('closedDate') or pr.get('closed_at')
    merged=pr.get('merged_at') or pr.get('mergedAt')
    if status=='merged' and not merged: merged=closed
    author = pr.get('createdBy') or pr.get('user') or pr.get('author') or {}
    if not isinstance(author,dict): author={'login':_str(author)}
    threads=pr.get('extracted_threads') or pr.get('threads') or []
    details=[]; reviews=[]
    for thread in threads:
        if not isinstance(thread,dict): continue
        inline=bool((thread.get('threadContext') or {}).get('filePath'))
        for comment in thread.get('comments') or []:
            if not isinstance(comment,dict) or comment.get('isDeleted'): continue
            item={'body':comment.get('content') or comment.get('body') or '',
                  'author':comment.get('author'), 'created_at':comment.get('publishedDate')}
            (reviews if inline else details).append(item)
    if not threads:
        details=pr.get('comment_details') or []
        reviews=pr.get('review_comment_details') or []
    pid=pr.get('pullRequestId') or pr.get('number') or pr.get('iid') or pr.get('id')
    return {'number':pid, 'id':pid,'title':_str(pr.get('title')),
            'body':_str(pr.get('description') or pr.get('body')),
            'state':status,'lifecycle_status':status,'provider':'azure_devops',
            'provider_state':status,'created_at':created,'closed_at':closed,
            'merged_at':merged,'user':{'login':author.get('uniqueName') or author.get('login') or author.get('displayName') or ''},
            'head_sha':(pr.get('lastMergeSourceCommit') or {}).get('commitId') if isinstance(pr.get('lastMergeSourceCommit'),dict) else '',
            'merge_commit_sha':(pr.get('lastMergeCommit') or {}).get('commitId') if isinstance(pr.get('lastMergeCommit'),dict) else pr.get('merge_commit_sha'),
            'comments':len(details),'review_comments':len(reviews),
            'comment_details':details,'review_comment_details':reviews,
            'review_details':pr.get('reviewers') or [],'commit_message_details':pr.get('commit_message_details') or [],
            '_provenance':source,'_original_key':_source_key(pr)}


def reconcile(native, archive):
    """Archive PRs with established source identity win over recreated destination PRs.
    No speculative union when native/archived identities cannot be matched.
    """
    historical = _archive_prs(archive)
    # Archive filename/shape may not establish provenance; don't merge vague lists.
    unique_archive={}
    for pr in historical:
        key = _record_key(pr)
        if key: unique_archive.setdefault(key,pr)
    archive_norm={k:normalize_pr(v,'archive') for k,v in unique_archive.items()}
    destination_to_source, mapped_sources, mapping_found = _migration_mapping(archive)
    mapping_complete = mapping_found and set(archive_norm).issubset(mapped_sources)
    native_norm=[]; unmatched=0; mapped_native=0
    for pr in native:
        native_id = _record_key(pr)
        key = _source_key(pr) or destination_to_source.get(native_id, '')
        if key and key in archive_norm:
            mapped_native += 1
            continue
        native_norm.append(normalize_pr(pr))
        # A complete migration map makes an unmapped destination PR a genuine
        # target-only addition. Without one, overlap remains ambiguous.
        if archive_norm and not key and not mapping_complete: unmatched+=1
    if archive_norm and unmatched:
        # Ambiguous native entries could duplicate source PRs: don't silently count them.
        return list(archive_norm.values()), {
            'status':'ambiguous_native_archived_overlap',
            'archive_prs':len(archive_norm),
            'mapped_native_prs':mapped_native,
            'unmatched_native':unmatched,
            'complete':False,
        }
    if archive_norm:
        return list(archive_norm.values())+native_norm, {
            'status':'reconciled',
            'archive_prs':len(archive_norm),
            'mapped_native_prs':mapped_native,
            'native_only_prs':len(native_norm),
            'mapping':'complete' if mapping_complete else ('present' if mapping_found else 'not_provided'),
            'complete':True,
        }
    return native_norm, {'status':'native_only' if not archive.get('files') else 'archive_prs_unavailable','archive_prs':0,'complete':not bool(archive.get('files'))}


def payload(native,archive):
    prs,coverage=reconcile(native,archive)
    return {'prs':prs,'coverage':coverage}


def calculate_with_original(core, records):
    prs=records['prs']
    metrics=core.calculatePrMetrics(prs)
    metrics.update(core.calculatePrCommentMetrics(prs))
    details={p['number']:{'comments':p['comment_details'], 'review_comments':p['review_comment_details'],
                          'reviews':p['review_details'],'commit_messages':p['commit_message_details']} for p in prs}
    metrics.update(core._addPrContentTokens(prs, details))
    metrics['_merge_commit_identities']=core.buildMergeCommitIdentities(prs)
    return metrics
