"""Preserve source acquisition snapshots separately from native Azure records."""
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlparse


def _repo_identity(url):
    """Return a case-insensitive (organization, project, repository) identity."""
    if not isinstance(url, str) or not url.strip():
        return None
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != 'https' or (parsed.hostname or '').lower() != 'dev.azure.com':
        return None
    parts = [unquote(part) for part in parsed.path.split('/') if part]
    if len(parts) != 4 or parts[2].lower() != '_git':
        return None
    return tuple(part.casefold() for part in (parts[0], parts[1], parts[3]))


def _migration_target_identity(directory):
    report = Path(directory)/'migration_report.json'
    if not report.is_file() or report.stat().st_size > 5_000_000:
        return None
    try:
        value = json.loads(report.read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeError, ValueError):
        return None
    stages = value.get('stages') if isinstance(value, dict) else None
    git = stages.get('git') if isinstance(stages, dict) else None
    target_url = git.get('target_url') if isinstance(git, dict) else None
    if not target_url and isinstance(value, dict):
        target_url = value.get('target_url') or value.get('destination_url')
    return _repo_identity(target_url)


def _looks_like_repo_archive(directory):
    directory = Path(directory)
    return (directory.joinpath('migration_report.json').is_file()
            or directory.joinpath('pr_mapping.json').is_file()
            or directory.joinpath('archive', 'pull_requests').is_dir())


def _select_archive(directory, repo_name, repository_url=None):
    """Select one repository archive without ever combining sibling archives."""
    root = Path(directory).resolve()
    expected = _repo_identity(repository_url)

    exact = root/repo_name
    if exact.is_dir():
        identity = _migration_target_identity(exact)
        if expected and identity and identity != expected:
            return None, 'repository_mismatch'
        return exact, 'selected'

    if _looks_like_repo_archive(root):
        identity = _migration_target_identity(root)
        if expected and identity and identity != expected:
            return None, 'repository_mismatch'
        return root, 'selected'

    matches = []
    try:
        children = [path for path in root.iterdir() if path.is_dir()]
    except OSError:
        return None, 'not_found'
    for child in children:
        identity = _migration_target_identity(child)
        if expected and identity == expected:
            matches.append(child)
            continue
        if expected and identity:
            continue
        if not expected and identity:
            if identity[2] == str(repo_name).casefold():
                matches.append(child)
            continue

        # Some acquisition exports omit migration_report.json but use the
        # repository name followed by a unique archive identifier, e.g.
        # ADMIN-7ad3f8035954. Accept this fallback only for a repository-shaped
        # folder, and still reject ambiguous matches below.
        folder_name = child.name.casefold()
        repo_name_key = str(repo_name).casefold()
        suffix = folder_name[len(repo_name_key) + 1:] \
            if folder_name.startswith(repo_name_key + '-') else ''
        if (suffix and re.fullmatch(r'[0-9a-f]{8,64}', suffix)
                and _looks_like_repo_archive(child)):
            matches.append(child)
    if len(matches) == 1:
        return matches[0], 'selected'
    if len(matches) > 1:
        return None, 'ambiguous_repository_match'
    return None, 'repository_not_found'


def _migration_pr_record(path, value):
    """Return True for one-PR JSON files emitted by the acquisition tool."""
    normalized = str(path).replace('\\', '/').lower()
    name = normalized.rsplit('/', 1)[-1]
    return (('/pull_requests/' in '/' + normalized or normalized.startswith('pull_requests/'))
            and name.startswith('pr_') and name.endswith('.json')
            and isinstance(value, dict) and isinstance(value.get('pr'), dict))


def load_archive(directory, repo_name, repository_url=None):
    if not directory:
        return {'status':'not_provided','files':{},'historical_pr_count':None}
    root = Path(directory).resolve()
    if not root.is_dir():
        return {'status':'not_found','files':{},'historical_pr_count':None}
    target, selection_status = _select_archive(root, repo_name, repository_url)
    if target is None:
        return {'status':selection_status,'files':{},'historical_pr_count':None,
                'archive_root':str(root)}
    results = {}
    for path in sorted(target.rglob('*.json')):
        if len(path.relative_to(target).parts) > 5 or path.stat().st_size > 30_000_000: continue
        if any(p.startswith('.') for p in path.relative_to(target).parts): continue
        try:
            obj = json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeError, ValueError): continue
        results[str(path.relative_to(target))] = obj
    counts = []
    individual_pr_ids = set()
    for key, val in results.items():
        base = Path(key).name.lower()
        if _migration_pr_record(key, val):
            pr = val['pr']
            pr_id = (pr.get('pullRequestId') or pr.get('original_pr_id')
                     or pr.get('source_pr_id') or key)
            individual_pr_ids.add(str(pr_id))
            continue
        # The acquisition index is a useful count fallback, but the detailed
        # archive/pull_requests/pr_*.json files remain the data source.
        if base == 'index.json' and isinstance(val, dict):
            indexed = val.get('pull_requests') or val.get('pullRequests')
            if isinstance(indexed, list): counts.append(len(indexed))
            continue
        if ('pull_request' in base or base.startswith('prs') or base.startswith('all_prs')):
            if isinstance(val, list): counts.append(len(val))
            elif isinstance(val, dict):
                for field in ('value','pull_requests','pullRequests','prs'):
                    if isinstance(val.get(field), list): counts.append(len(val[field])); break
    if individual_pr_ids: counts.append(len(individual_pr_ids))
    return {'status':'loaded' if results else 'no_json_found','files':results,
            'historical_pr_count':max(counts) if counts else None,
            'archive_root':str(root),'archive_path':str(target)}
