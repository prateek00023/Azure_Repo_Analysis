# Azure DevOps Repository Metadata Analyzer

This runs the **original supplied repository analysis engine** on an isolated clone, and extracts native Azure DevOps PR/reviewer/thread/iteration, build and optional project-wide work-item metadata. It can also retain v0.6 acquisition archive JSON for historical coverage. The source repo is not modified.

## Requirements

- Python 3.10+
- Git in PATH
- **SCC exactly v3.7.0** in PATH (check `scc --version`)
- Azure DevOps PAT with **Code (Read)**; add **Build (Read)** for CI and **Work Items (Read)** if using `--work-items`.

## Setup on Windows PowerShell

```powershell
cd "D:\Azure_repo_analyzer"
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```

Put `AZURE_TARGET_PAT=your_token` in `.env`.

## Choose the metadata workflow

| Input | Command | Metadata produced |
|---|---|---|
| Azure DevOps URL | `Azure_repo_analysis_tool.py` | Azure PR/build/archive metadata plus code and Git analysis |
| Extracted ZIP or existing local directory | `repo_analysis_tool\Repo_analysis_tool.py` | Local code and Git metadata only; no Azure PR/build API metadata |

`Azure_repo_analysis_tool.py` requires an Azure URL because it uses the URL to
identify the organization, project, and repository for Azure API requests. The
core analyzer accepts a local directory directly.

## Azure metadata extraction

These workflows require `AZURE_TARGET_PAT` in `.env`. The PAT needs **Code
(Read)** and, when applicable, **Build (Read)** or **Work Items (Read)**.

### Single Azure repository

Run a dry check first:

```powershell
python Azure_repo_analysis_tool.py `
  --repo-url "https://dev.azure.com/ORG/PROJECT/_git/REPO" `
  --branch main `
  --dry-run
```

Run the full extraction:

```powershell
python Azure_repo_analysis_tool.py `
  --repo-url "https://dev.azure.com/ORG/PROJECT/_git/REPO" `
  --branch main `
  --output ".\reports_single"
```

For a repository acquired from another Azure organization, include the
acquisition archive so historical completed and abandoned PRs can be reconciled
with recreated target PRs:

```powershell
python Azure_repo_analysis_tool.py `
  --repo-url "https://dev.azure.com/ORG/PROJECT/_git/REPO" `
  --branch main `
  --acquired `
  --archive-dir "D:\Azure_Acquisition_Output\repo-folder" `
  --output ".\reports_single_acquired"
```

Add `--work-items` when project-wide Azure Boards metadata is required.

### Bulk Azure repositories with `projects.csv`

Create `projects.csv`:

```csv
project_name,repo_url,branch
Demo,https://dev.azure.com/ORG/Demo/_git/demo-repo,main
Payments,https://dev.azure.com/ORG/Payments/_git/payment-api,main
Payments,https://dev.azure.com/ORG/Payments/_git/payment-ui,develop
```

Validate every row without calling Azure or cloning:

```powershell
python Azure_repo_analysis_tool.py `
  --projects ".\projects.csv" `
  --dry-run
```

Run the bulk extraction:

```powershell
python Azure_repo_analysis_tool.py `
  --projects ".\projects.csv" `
  --output ".\reports_bulk"
```

For acquired repositories, `--archive-dir` may point to the common acquisition
output directory containing all hashed repository folders:

```powershell
python Azure_repo_analysis_tool.py `
  --projects ".\projects.csv" `
  --acquired `
  --archive-dir "D:\Azure_Acquisition_Output" `
  --output ".\reports_bulk_acquired"
```

Each hashed archive folder is matched using the target URL stored in its
`migration_report.json`. A missing or ambiguous match produces incomplete PR
coverage instead of combining data from different repositories.

### Keep the Azure clones

By default, each isolated clone is deleted after its repository finishes. Add
`--clone-dir` to retain clones used for either a single or bulk analysis:

Single repository:

```powershell
python Azure_repo_analysis_tool.py `
  --repo-url "https://dev.azure.com/ORG/PROJECT/_git/REPO" `
  --branch main `
  --clone-dir ".\cloned_repositories" `
  --output ".\reports_single"
```

Bulk repositories from `projects.csv`:

```powershell
python Azure_repo_analysis_tool.py `
  --projects ".\projects.csv" `
  --clone-dir ".\cloned_repositories" `
  --output ".\reports_bulk"
```

Existing retained clones are never overwritten; later runs receive a numeric
suffix such as `_2`. Clone folders use the organization, project, and repository
names, for example:

```text
cloned_repositories\ORG__PROJECT__REPO
cloned_repositories\ORG__PROJECT__REPO_2
```

## Extracted ZIP or local repository analysis

The core analyzer does not call the Azure metadata API and does not reconcile
Azure acquisition archives. Use it when only code, repository structure, and
available local Git metadata are required.

### Single extracted repository

Extract the ZIP, then analyze the resulting directory:

```powershell
Expand-Archive `
  -Path "C:\Repository_Zips\demo-repo.zip" `
  -DestinationPath "C:\Repositories\demo-repo"

python .\repo_analysis_tool\Repo_analysis_tool.py `
  --input "C:\Repositories\demo-repo" `
  --mode full `
  --output-dir ".\local_reports\demo-repo"
```

If the extracted directory contains `.git`, an exact branch may be selected:

```powershell
python .\repo_analysis_tool\Repo_analysis_tool.py `
  --input "C:\Repositories\demo-repo" `
  --branch main `
  --mode full `
  --output-dir ".\local_reports\demo-repo"
```

### Bulk extracted repositories with `projects.csv`

For the core analyzer, the column remains named `repo_url`, but it may contain a
local directory path:

```csv
project_name,repo_url,branch
Demo,"C:\Repositories\demo-repo",main
Payments,"C:\Repositories\payment-api",main
Payments,"C:\Repositories\payment-ui",develop
```

Run:

```powershell
python .\repo_analysis_tool\Repo_analysis_tool.py `
  --projects ".\local_projects.csv" `
  --mode full `
  --output-dir ".\local_reports"
```

Project CSV mode requires an exact branch for every row. Therefore, extracted
repositories used in this mode must contain `.git` and the requested local
branch. The analyzer does not fetch or pull local repositories and never
forcibly discards local changes.

For ZIP snapshots that do not contain `.git`, single-repository `--input` mode
still produces code metrics, but commit history, contributors, branches, and
first/last commit dates are unavailable.

## Files produced by the Azure workflow

Each repository has a separate output directory:

- `code_analysis/`: original engine's code analysis JSON/CSV, including metrics for LOC, tokens, Git history, framework, quality, security and acceptance where generated.
- `azure_native_metadata.json`: destination native PRs/threads/reviewers/iterations, builds, and optional project-wide Boards items.
- `azure_pr_summary.csv`: readable PR summary.
- `acquisition_archive_snapshot.json`: existing historical archives, kept separate and not double-counted.
- `analysis_status.json`: coverage, errors and status.
- `analysis_console.log`: original analyzer diagnostics.

The top-level output directory contains consolidated `summary_all.csv`,
`summary_metadata.csv`, `legacy.csv`, `combined_legacy.csv`, and
`batch_status.csv` files.

The core local workflow writes its code-analysis JSON and CSV reports beneath
the selected `--output-dir`. Project CSV mode also produces project-level
acceptance reports and a root `combined_legacy.csv`.

Exit codes: `0` complete, `3` partial, `1` failed, `2` invalid input or configuration.

## Important boundaries

- **Acquisition archives and native Azure PRs are not summed** because the same PR may appear in both. Without complete source archives, original historical PR counts are unknown.
- Boards work items are **project-wide**, not guaranteed to correspond to the analyzed repository.
- A PR detail extraction failure is reported rather than silently treated as an empty thread/reviewer list.
- SCC failure makes metrics incomplete, not valid zero LOC.
- The original analyzer is copied and has its `origin`-removal action disabled. Azure URLs are analyzed in isolated clones, so branch checkout does not affect an existing working copy. Clones are temporary unless `--clone-dir` is provided.
- Uses read-only REST requests except the WIQL query endpoint (POST used to **read/query** Boards work items). There are no destination writes.
- Live Azure integration was not tested; validate on one acquired test repository before trusting acceptance decisions.
- Large repositories can consume substantial time and disk space; output archives can contain confidential code or metadata.

## v2: Same core CSV and blacklist calculation

The Azure PR adapter now runs **before** the original analysis engine so the original `calculatePrMetrics`, `calculatePrCommentMetrics`, PR token calculators and `calculate_pr_velocity_profile` receive actual Azure PRs (or reconciled source history). Original engine report column names and acceptance calculations are retained.

At the top-level `--output` directory, you get:

- `summary_all.csv` — consolidated original column layout
- `summary_metadata.csv` — consolidated original column layout
- `legacy.csv` — consolidated original acceptance/blacklist columns
- `combined_legacy.csv` — all batch input repositories including failed ones, with coverage and status fields
- `batch_status.csv` — successes/partial/failures

Each repository also has `reconciled_prs.json`, `azure_native_metadata.json`, `acquisition_archive_snapshot.json`, and the original engine's `code_analysis` outputs.

**For repos acquired from another Azure organization**, specify `--acquired --archive-dir PATH_TO_ACQUISITION_OUTPUT`. If historical acquisition archives are missing, ambiguous or details incomplete, `blacklist_status` will be `UNKNOWN_INCOMPLETE_DATA`, never an unverified `OK`. A fresh native Azure repo may be analyzed without `--acquired`; native API history is then treated as the available source history.

```powershell
python Azure_repo_analysis_tool.py `
  --repo-url "https://dev.azure.com/ORG/PROJECT/_git/REPO" `
  --branch main `
  --acquired `
  --archive-dir "D:\Azure_Reports" `
  --work-items `
  --output ".\reports"
```

**Important accuracy boundaries:** A migration archive may not contain all original PR information; duplicate resolution requires trustworthy source PR IDs. Work items returned by Azure Boards are project-wide and are not counted as repository-specific issues without an explicit relationship. Exact output values require live PAT access, the original SCC v3.7.0, compatible token dependencies, and source historical metadata. This package has local unit tests but has **not** been validated against a live Azure DevOps organization. Do not regard an incomplete PR audit as an acceptance approval.
