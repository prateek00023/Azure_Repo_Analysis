"""Read-only Azure DevOps REST extraction. No server writes."""
import base64
import json
import random
import time
from urllib.parse import quote, urlparse
import requests

class AzureApiError(RuntimeError):
    pass

class AzureClient:
    def __init__(self, org, project, pat, timeout=35, retries=5):
        self.root = 'https://dev.azure.com/' + quote(org, safe='') + '/' + quote(project, safe='')
        self.pat = pat
        self.timeout = timeout
        self.retries = retries
        self.session = requests.Session()
        if pat:
            self.session.auth = ('', pat)
        self.session.headers['Accept'] = 'application/json'

    def get(self, path, params=None):
        return self._request('GET', path, params=params)

    def post(self, path, data):
        return self._request('POST', path, data=data)

    def _request(self, method, path, params=None, data=None):
        url = self.root + '/_apis/' + path.lstrip('/')
        params = dict(params or {})
        params.setdefault('api-version', '7.1')
        for i in range(self.retries + 1):
            try:
                response = self.session.request(method, url, params=params, json=data, timeout=self.timeout)
            except requests.RequestException as exc:
                if i == self.retries:
                    raise AzureApiError(f'Connection failed on {path}: {type(exc).__name__}') from exc
                time.sleep(min(2 ** i + random.random(), 30))
                continue
            if response.status_code in (429, 500, 502, 503, 504):
                if i == self.retries:
                    raise AzureApiError(f'Azure API retry exhausted: HTTP {response.status_code}, {path}')
                wait = response.headers.get('Retry-After')
                try: seconds = max(0, float(wait))
                except (TypeError, ValueError): seconds = 2 ** i + random.random()
                time.sleep(min(seconds, 120))
                continue
            if not response.ok:
                raise AzureApiError(f'Azure API HTTP {response.status_code} on {path}: {response.text[:250]}')
            try: return response.json(), response.headers
            except ValueError as exc: raise AzureApiError(f'Invalid JSON on {path}') from exc
        raise AzureApiError('Retries exceeded')

    def pages(self, path, params=None, page_size=100):
        """Azure APIs with $skip/$top, e.g. PR lists. Never silently truncate."""
        result = []
        skip = 0
        seen_ids = set()
        while True:
            query = dict(params or {}, **{'$skip': skip, '$top': page_size})
            body, _ = self.get(path, query)
            items = body.get('value', [])
            if not isinstance(items, list): raise AzureApiError('Unexpected response collection')
            result.extend(items)
            if len(items) < page_size: break
            ids = tuple(str(x.get('pullRequestId', x.get('id'))) for x in items)
            if ids in seen_ids: raise AzureApiError('Pagination appears stuck')
            seen_ids.add(ids)
            skip += len(items)
        return result

    def continuation_pages(self, path, params=None, page_size=100):
        result, token, seen = [], None, set()
        while True:
            query = dict(params or {})
            query['$top'] = page_size
            if token: query['continuationToken'] = token
            body, headers = self.get(path, query)
            values = body.get('value', [])
            result.extend(values)
            nxt = headers.get('x-ms-continuationtoken') or body.get('continuationToken')
            if not nxt: return result
            if nxt in seen: raise AzureApiError('Repeated continuation token')
            seen.add(nxt); token = nxt

    def extract(self, repository, *, work_items=False, ci=True, detail=True):
        repo, _ = self.get('git/repositories/' + quote(repository, safe=''))
        rid = repo['id']
        base = 'git/repositories/' + quote(rid, safe='')
        prs = self.pages(base+'/pullrequests', {'searchCriteria.status':'all'}, 100)
        for pr in prs:
            pr_id = pr['pullRequestId']
            if detail:
                try:
                    full, _ = self.get(base+'/pullRequests/'+str(pr_id))
                    pr.update(full)
                    pr['extracted_threads'] = self.pages(base+'/pullRequests/'+str(pr_id)+'/threads', {}, 100)
                    pr['extracted_iterations'] = self.pages(base+'/pullRequests/'+str(pr_id)+'/iterations', {}, 100)
                except AzureApiError as exc:
                    pr['extraction_error'] = str(exc)
        output = {'repository':repo, 'pull_requests':prs, 'work_items':[], 'builds':[], 'coverage': {'pull_requests':'complete', 'work_items':'disabled' if not work_items else 'attempted', 'builds':'disabled' if not ci else 'attempted'}}
        if work_items:
            # Project-wide query: association with specific repository is NOT assumed.
            wiql = {'query': 'SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project ORDER BY [System.Id]'}
            wi, _ = self.post('wit/wiql', wiql)
            ids = [str(x['id']) for x in wi.get('workItems', [])]
            records = []
            for start in range(0, len(ids), 200):
                chunk, _ = self.get('wit/workitems', {'ids': ','.join(ids[start:start+200]), '$expand':'Relations', 'errorPolicy':'Omit'})
                records.extend(chunk.get('value', []))
            output['work_items'] = records
            output['coverage']['work_items'] = 'project_wide_not_repo_scoped'
        if ci:
            output['builds'] = self.continuation_pages('build/builds', {'repositoryId':rid, 'repositoryType':'TfsGit'}, 100)
            output['coverage']['builds'] = 'native_repository_filtered'
        return output


def parse_azure_url(url):
    parsed = urlparse(url)
    if parsed.scheme != 'https' or parsed.hostname != 'dev.azure.com':
        raise ValueError('Expected https://dev.azure.com/ORG/PROJECT/_git/REPO')
    parts = [x for x in parsed.path.split('/') if x]
    if len(parts) != 4 or parts[2].lower() != '_git':
        raise ValueError('Expected https://dev.azure.com/ORG/PROJECT/_git/REPO')
    return tuple(parts[:2] + [parts[3]])
