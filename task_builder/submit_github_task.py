#!/usr/bin/env python3
"""
Submit a CRS task that points at a GitHub repository tarball (no local file:// needed).

Usage example:
  python submit_github_task.py \
    --repo https://github.com/tob-challenges/example-libpng \
    --ref main \
    --project-name example-libpng \
    --crs-url http://localhost:5080

This script will:
 - Resolve the tarball URL for the given repo+ref
 - Download the tarball (streaming) and compute SHA256
 - Do the same for the fuzz-tooling repo (defaults provided)
 - Build the Task JSON and POST it to the CRS `/v1/task/` API

The worker's downloader supports HTTP(S) URLs and verifies SHA256, so we compute the
hash here to allow the worker to validate the download.
"""

import argparse
import hashlib
import json
import os
import sys
import tarfile
import tempfile
import time
import shutil
from urllib.parse import urlparse

import requests
from typing import Optional


DEFAULT_FUZZ_TOOLING = "https://github.com/google/oss-fuzz"
DEFAULT_FUZZ_TOOLING_REF = "main"


def parse_repo(repo_input: str):
    # Accept formats: https://github.com/owner/repo(.git), git@github.com:owner/repo, owner/repo
    if repo_input.endswith('.git'):
        repo_input = repo_input[:-4]

    if repo_input.startswith('git@github.com:'):
        path = repo_input.split(':', 1)[1]
    elif repo_input.startswith('https://github.com/'):
        path = repo_input.split('https://github.com/', 1)[1]
    elif '/' in repo_input and not repo_input.startswith('http'):
        path = repo_input
    else:
        raise ValueError('Unsupported repo format: ' + repo_input)

    parts = path.strip('/').split('/')
    if len(parts) < 2:
        raise ValueError('Repo must be owner/name')
    owner, name = parts[0], parts[1]
    return owner, name


def tarball_url_for(owner: str, name: str, ref: str) -> str:
    # GitHub tarball URL works for branches, tags or commits
    return f"https://github.com/{owner}/{name}/archive/{ref}.tar.gz"


def stream_sha256(url: str, session: requests.Session = None) -> str:
    s = session or requests.Session()
    with s.get(url, stream=True, timeout=300) as resp:
        resp.raise_for_status()
        h = hashlib.sha256()
        total = 0
        for chunk in resp.iter_content(chunk_size=8192):
            if not chunk:
                continue
            h.update(chunk)
            total += len(chunk)
        return h.hexdigest()


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(8192), b''):
            h.update(chunk)
    return h.hexdigest()


def download_to_file(url: str, session: requests.Session, dest_path: str) -> None:
    with session.get(url, stream=True, timeout=300) as resp:
        resp.raise_for_status()
        with open(dest_path, 'wb') as out:
            for chunk in resp.iter_content(chunk_size=8192):
                if not chunk:
                    continue
                out.write(chunk)


def extract_tar_to_dir(tar_path: str, extract_dir: str) -> None:
    with tarfile.open(tar_path, 'r:gz') as tf:
        tf.extractall(path=extract_dir)


def make_fuzz_tooling_tar_from_extracted(extract_dir: str, out_tar_path: str, overlay_projects_dir: Optional[str] = None) -> None:
    # Ensure contents are under a directory named `fuzz-tooling`
    entries = [e for e in os.listdir(extract_dir) if not e.startswith('.')]
    fuzz_root = os.path.join(extract_dir, 'fuzz-tooling')
    os.makedirs(fuzz_root, exist_ok=True)

    # If there is a single top-level directory like oss-fuzz-master, move its contents
    if len(entries) == 1 and os.path.isdir(os.path.join(extract_dir, entries[0])):
        top = os.path.join(extract_dir, entries[0])
        # move all children into fuzz-tooling
        for child in os.listdir(top):
            shutil.move(os.path.join(top, child), fuzz_root)
    else:
        # move all top-level entries into fuzz-tooling
        for e in entries:
            shutil.move(os.path.join(extract_dir, e), fuzz_root)

    # If a local overlay for projects is provided, copy into fuzz-tooling/projects
    if overlay_projects_dir and os.path.isdir(overlay_projects_dir):
        dest_projects = os.path.join(fuzz_root, 'projects')
        os.makedirs(dest_projects, exist_ok=True)
        for name in os.listdir(overlay_projects_dir):
            src_path = os.path.join(overlay_projects_dir, name)
            dst_path = os.path.join(dest_projects, name)
            if os.path.isdir(src_path):
                shutil.copytree(src_path, dst_path, dirs_exist_ok=True)
            else:
                shutil.copy2(src_path, dst_path)

    # Create a tar.gz from fuzz-tooling directory
    with tarfile.open(out_tar_path, 'w:gz') as tf:
        # We want the tarball to have a top-level folder named fuzz-tooling
        for root, dirs, files in os.walk(fuzz_root):
            for f in files:
                full = os.path.join(root, f)
                arcname = os.path.relpath(full, extract_dir)
                tf.add(full, arcname=arcname)


def make_repo_tar_with_projectname(extract_dir: str, project_name: str, out_tar_path: str, build_sh_path: Optional[str] = None) -> None:
    # Create a directory named project_name and move extracted contents underneath it
    project_root = os.path.join(extract_dir, project_name)
    os.makedirs(project_root, exist_ok=True)

    entries = [e for e in os.listdir(extract_dir) if not e.startswith('.') and e != project_name]
    if len(entries) == 1 and os.path.isdir(os.path.join(extract_dir, entries[0])):
        top = os.path.join(extract_dir, entries[0])
        for child in os.listdir(top):
            shutil.move(os.path.join(top, child), project_root)
    else:
        for e in entries:
            shutil.move(os.path.join(extract_dir, e), project_root)

    # Inject build.sh if provided
    if build_sh_path and os.path.isfile(build_sh_path):
        dest_build_sh = os.path.join(project_root, 'build.sh')
        shutil.copy2(build_sh_path, dest_build_sh)
        os.chmod(dest_build_sh, 0o755)
        print(f"Injected build.sh from {build_sh_path} into {project_name}/build.sh")

    # Create tar.gz with top-level folder = project_name
    with tarfile.open(out_tar_path, 'w:gz') as tf:
        for root, dirs, files in os.walk(project_root):
            for f in files:
                full = os.path.join(root, f)
                arcname = os.path.relpath(full, extract_dir)
                tf.add(full, arcname=arcname)


def get_github_default_branch(owner: str, name: str, session: requests.Session = None) -> Optional[str]:
    s = session or requests.Session()
    api_url = f"https://api.github.com/repos/{owner}/{name}"
    try:
        r = s.get(api_url, timeout=15)
        if r.status_code == 200:
            data = r.json()
            return data.get('default_branch')
    except Exception:
        pass
    return None


def build_task_json(repo_url: str, repo_sha: str, tooling_url: str, tooling_sha: str, project_name: str):
    now_ms = int(time.time() * 1000)
    # Simple UUID-like tokens using timestamp if uuid library not desired here
    import uuid
    message_id = str(uuid.uuid4())
    task_id = str(uuid.uuid4())

    task = {
        "message_id": message_id,
        "message_time": now_ms,
        "tasks": [
            {
                "task_id": task_id,
                "type": "full",
                "deadline": now_ms + 24 * 60 * 60 * 1000,
                "focus": project_name,
                "project_name": project_name,
                "harnesses_included": False,
                "source": [
                    {"type": "repo", "url": repo_url, "sha256": repo_sha},
                    {"type": "fuzz-tooling", "url": tooling_url, "sha256": tooling_sha},
                ],
            }
        ],
    }
    return task


def submit_task(crs_url: str, task_json: dict, user: str = None, pwd: str = None):
    url = crs_url.rstrip('/') + '/v1/task/'
    headers = {'Content-Type': 'application/json'}
    auth = (user, pwd) if user and pwd else None
    resp = requests.post(url, headers=headers, data=json.dumps(task_json), auth=auth, timeout=60)
    resp.raise_for_status()
    return resp


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--repo', required=True, help='GitHub repo (https://github.com/owner/repo or owner/repo)')
    p.add_argument('--ref', default='main', help='Branch, tag or commit SHA (default: main)')
    p.add_argument('--project-name', required=True, help='Project name (used for focus/project_name)')
    p.add_argument('--fuzz-tooling-url', default=DEFAULT_FUZZ_TOOLING, help='Fuzz tooling repo URL')
    p.add_argument('--fuzz-tooling-ref', default=DEFAULT_FUZZ_TOOLING_REF, help='Fuzz tooling ref (commit/tag/branch)')
    p.add_argument('--tooling-local', action='store_true', help='Download and repackage tooling tarball locally as fuzz-tooling and submit as file:// URL')
    p.add_argument('--tooling-out', default=None, help='When used with --tooling-local, write the repackaged tarball to this path instead of a temp file (keeps file after script exits)')
    p.add_argument('--tooling-overlay-projects', default=None, help='Optional local overlay directory to inject under fuzz-tooling/projects (e.g., oss-fuzz/projects containing your project folder)')
    p.add_argument('--repack-repo-local', action='store_true', help='Repackage the repo tarball so its top-level directory equals --project-name and submit it as file:// URL')
    p.add_argument('--repo-out', default=None, help='When used with --repack-repo-local, write the repackaged repo tarball to this path instead of a temp file')
    p.add_argument('--build-sh', default=None, help='Path to build.sh to inject into the repo tarball (only used with --repack-repo-local)')
    p.add_argument('--crs-url', default='http://localhost:8080', help='CRS server URL')
    p.add_argument('--user', default=None, help='CRS basic auth user (optional)')
    p.add_argument('--pass', dest='pwd', default=None, help='CRS basic auth password (optional)')
    args = p.parse_args()

    owner, name = parse_repo(args.repo)

    session = requests.Session()

    # Try to resolve a working ref/tarball. If the provided ref yields 404,
    # attempt the repository default branch (via API) and common fallbacks.
    candidate_refs = []
    if args.ref:
        candidate_refs.append(args.ref)

    default_branch = get_github_default_branch(owner, name, session)
    if default_branch and default_branch not in candidate_refs:
        candidate_refs.append(default_branch)

    # Add common fallbacks
    for fallback in ("main", "master"):
        if fallback not in candidate_refs:
            candidate_refs.append(fallback)

    repo_tar = None
    repo_sha = None

    print(f"Trying refs for {owner}/{name}: {candidate_refs}")
    for ref in candidate_refs:
        url = tarball_url_for(owner, name, ref)
        print(f"Attempting tarball URL: {url}")
        try:
            sha = stream_sha256(url, session)
            repo_tar = url
            repo_sha = sha
            print(f"Selected repo tarball: {repo_tar}")
            break
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                print(f"Not found for ref '{ref}', trying next candidate...")
                continue
            print(f"Failed to download {url}: {e}")
            sys.exit(1)
        except Exception as e:
            print(f"Failed to download/compute SHA for {url}: {e}")
            sys.exit(1)

    if not repo_tar:
        print(f"Could not find a working tarball for {owner}/{name} using refs: {candidate_refs}")
        print("Check the repository URL or supply an explicit --ref commit/branch/tag.")
        sys.exit(1)

    # Optionally repackage the repo tarball locally so its top-level directory equals project-name
    if args.repack_repo_local:
        print("Repackaging repo tarball locally to ensure top-level directory matches project name...")
        if args.repo_out:
            repo_out_path = os.path.abspath(args.repo_out)
            os.makedirs(os.path.dirname(repo_out_path), exist_ok=True)
            rtd = tempfile.mkdtemp(prefix='repo-repack-')
            cleanup_repo_td = True
        else:
            rtd = tempfile.mkdtemp(prefix='repo-repack-')
            repo_out_path = os.path.join(rtd, f'{name}-{args.ref}-repacked.tar.gz')
            cleanup_repo_td = True

        orig_repo_tar = os.path.join(rtd, 'orig_repo.tar.gz')
        try:
            download_to_file(repo_tar, session, orig_repo_tar)
            extract_dir = os.path.join(rtd, 'extracted')
            os.makedirs(extract_dir, exist_ok=True)
            extract_tar_to_dir(orig_repo_tar, extract_dir)
            make_repo_tar_with_projectname(extract_dir, args.project_name, repo_out_path, build_sh_path=args.build_sh)
        except Exception as e:
            print(f"Failed to repackage repo tarball: {e}")
            if cleanup_repo_td and os.path.isdir(rtd):
                shutil.rmtree(rtd, ignore_errors=True)
            sys.exit(1)

        repo_sha = file_sha256(repo_out_path)
        repo_tar = 'file://' + os.path.abspath(repo_out_path)
        print(f"Created local repo tarball: {repo_tar}")
        print(f"Repo SHA256: {repo_sha}")

    # Resolve fuzz-tooling tarball URL and compute SHA256 robustly (try provided ref, default branch, fallbacks)
    tooling_tar = None
    tooling_sha = None
    try:
        ft_owner, ft_name = parse_repo(args.fuzz_tooling_url)
        # Build candidate refs for tooling similar to how we resolved the repo
        ft_candidate_refs = []
        if args.fuzz_tooling_ref:
            ft_candidate_refs.append(args.fuzz_tooling_ref)
        ft_default_branch = get_github_default_branch(ft_owner, ft_name, session)
        if ft_default_branch and ft_default_branch not in ft_candidate_refs:
            ft_candidate_refs.append(ft_default_branch)
        for fallback in ("main", "master"):
            if fallback not in ft_candidate_refs:
                ft_candidate_refs.append(fallback)

        print(f"Trying tooling refs for {ft_owner}/{ft_name}: {ft_candidate_refs}")
        for ref in ft_candidate_refs:
            url = tarball_url_for(ft_owner, ft_name, ref)
            print(f"Attempting fuzz-tooling tarball URL: {url}")
            try:
                sha = stream_sha256(url, session)
                tooling_tar = url
                tooling_sha = sha
                print(f"Selected fuzz-tooling tarball: {tooling_tar}")
                print(f"Tooling SHA256: {tooling_sha}")
                break
            except requests.HTTPError as e:
                if e.response is not None and e.response.status_code == 404:
                    print(f"Tooling tarball not found for ref '{ref}', trying next candidate...")
                    continue
                print(f"Failed to download tooling tarball {url}: {e}")
                sys.exit(1)
            except Exception as e:
                print(f"Failed to download/compute SHA for tooling {url}: {e}")
                sys.exit(1)

        if not tooling_tar:
            # Fall back: treat the provided URL as a direct tarball or URL and hash it
            tooling_tar = args.fuzz_tooling_url
            try:
                print(f"Fuzz-tooling tarball URL (fallback): {tooling_tar}")
                print("Computing SHA256 for fuzz-tooling tarball (fallback)...")
                tooling_sha = stream_sha256(tooling_tar, session)
                print(f"Tooling SHA256: {tooling_sha}")
            except Exception as e:
                print(f"Failed to compute SHA256 for fuzz-tooling: {e}")
                sys.exit(1)
    except Exception:
        # If fuzz-tooling URL isn't parseable by parse_repo, assume it's already an https tarball URL
            tooling_tar = args.fuzz_tooling_url
            try:
                print(f"Fuzz-tooling tarball URL: {tooling_tar}")
                print("Computing SHA256 for fuzz-tooling tarball...")
                tooling_sha = stream_sha256(tooling_tar, session)
                print(f"Tooling SHA256: {tooling_sha}")
            except Exception as e:
                print(f"Failed to compute SHA256 for fuzz-tooling: {e}")
                sys.exit(1)

    # If requested, download tooling tarball, repackage so top-level folder is `fuzz-tooling`,
    # write a local tar.gz and use a file:// URL for the task submission. This avoids worker-side
    # rename workarounds when the archive expands as `oss-fuzz-master/`.
    if args.tooling_local:
        print("Repackaging tooling tarball locally as fuzz-tooling...")
        # If the user provided --tooling-out, write repacked tarball there (persisted).
        if args.tooling_out:
            out_path = os.path.abspath(args.tooling_out)
            out_dir = os.path.dirname(out_path)
            os.makedirs(out_dir, exist_ok=True)
            td = tempfile.mkdtemp(prefix='tooling-repack-')
            cleanup_td = True
        else:
            td = tempfile.mkdtemp(prefix='tooling-repack-')
            out_path = os.path.join(td, 'fuzz-tooling.tar.gz')
            cleanup_td = True

        orig_tar_path = os.path.join(td, 'orig_tooling.tar.gz')
        try:
            # Download the selected tooling tarball to a file
            download_to_file(tooling_tar, session, orig_tar_path)
        except Exception as e:
            print(f"Failed to download tooling tarball for local repackaging: {e}")
            if cleanup_td and os.path.isdir(td):
                shutil.rmtree(td, ignore_errors=True)
            sys.exit(1)

        # Extract and repackage under fuzz-tooling/
        extract_dir = os.path.join(td, 'extracted')
        os.makedirs(extract_dir, exist_ok=True)
        try:
            extract_tar_to_dir(orig_tar_path, extract_dir)
        except Exception as e:
            print(f"Failed to extract tooling tarball for repackaging: {e}")
            if cleanup_td and os.path.isdir(td):
                shutil.rmtree(td, ignore_errors=True)
            sys.exit(1)

        try:
            # Overlay local projects if provided
            overlay_dir = None
            if args.tooling_overlay_projects:
                candidate = os.path.abspath(args.tooling_overlay_projects)
                if os.path.isdir(candidate):
                    overlay_dir = candidate
            make_fuzz_tooling_tar_from_extracted(extract_dir, out_path, overlay_projects_dir=overlay_dir)
        except Exception as e:
            print(f"Failed to create repackaged fuzz-tooling tarball: {e}")
            if cleanup_td and os.path.isdir(td):
                shutil.rmtree(td, ignore_errors=True)
            sys.exit(1)

        tooling_sha = file_sha256(out_path)
        tooling_tar = 'file://' + os.path.abspath(out_path)
        print(f"Created local fuzz-tooling tarball: {tooling_tar}")
        print(f"Tooling SHA256: {tooling_sha}")

        # If user did not request persistent output, leave file in temp dir but keep path valid until script exits.
        if not args.tooling_out:
            # nothing to do; file is in td and will be removed when the script exits
            pass

    task_json = build_task_json(repo_tar, repo_sha, tooling_tar, tooling_sha, args.project_name)

    print('\nTask JSON preview:')
    print(json.dumps(task_json, indent=2)[:4000])

    print('\nSubmitting task to CRS...')
    try:
        resp = submit_task(args.crs_url, task_json, args.user, args.pwd)
        print(f"CRS response: HTTP {resp.status_code}")
        try:
            print(json.dumps(resp.json(), indent=2))
        except Exception:
            print(resp.text)
    except Exception as e:
        print(f"Failed to submit task: {e}")
        sys.exit(1)


if __name__ == '__main__':
    main()
