"""
免安装 Git / gh：通过 GitHub REST API 一键创建仓库、上传项目全部文件并自动开启 GitHub Pages（/docs）
"""
import base64
import getpass
import os
import sys
import requests

PROJECT_DIR = r"D:\antigravity\guangzhou-rent-radar"
REPO_NAME = "guangzhou-rent-radar"
INCLUDE_DIRS = ["docs", "src", "data"]
INCLUDE_ROOT_FILES = ["README.md", "report.md"]


def get_token():
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        print("请粘贴你的 GitHub Personal Access Token（输入时屏幕不会显示，粘贴后按回车）：")
        token = getpass.getpass("Token: ").strip()
    if not token:
        print("[错误] 未提供 Token，已退出。")
        sys.exit(1)
    return token


def main():
    token = get_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    # 1. Verify user
    r_user = requests.get("https://api.github.com/user", headers=headers, timeout=20)
    if r_user.status_code != 200:
        print(f"[错误] Token 验证失败 (HTTP {r_user.status_code}): {r_user.text}")
        sys.exit(1)
    username = r_user.json()["login"]
    print(f"[1/4] 登录成功：{username}")

    # 2. Create repository (auto_init=True so main branch exists immediately)
    repo_url = f"https://api.github.com/repos/{username}/{REPO_NAME}"
    r_check = requests.get(repo_url, headers=headers, timeout=20)
    if r_check.status_code == 404:
        r_create = requests.post(
            "https://api.github.com/user/repos",
            headers=headers,
            json={
                "name": REPO_NAME,
                "description": "广州区域租房空间计量与估值雷达（OLS + Moran's I + GWR + LightGBM 交互式地图看板）",
                "private": False,
                "auto_init": True,
            },
            timeout=20,
        )
        if r_create.status_code not in (200, 201):
            print(f"[错误] 创建仓库失败: {r_create.status_code} {r_create.text}")
            sys.exit(1)
        print(f"[2/4] 已创建公开仓库：https://github.com/{username}/{REPO_NAME}")
    else:
        print(f"[2/4] 仓库已存在，将直接更新：https://github.com/{username}/{REPO_NAME}")

    # 3. Collect all files to upload
    files_to_upload = []
    for fname in INCLUDE_ROOT_FILES:
        fpath = os.path.join(PROJECT_DIR, fname)
        if os.path.isfile(fpath):
            files_to_upload.append((fname, fpath))
    for dname in INCLUDE_DIRS:
        dpath = os.path.join(PROJECT_DIR, dname)
        for root, _, fnames in os.walk(dpath):
            for fn in fnames:
                full_p = os.path.join(root, fn)
                rel_p = os.path.relpath(full_p, PROJECT_DIR).replace("\\", "/")
                files_to_upload.append((rel_p, full_p))

    print(f"[3/4] 正在上传 {len(files_to_upload)} 个项目文件到 GitHub...")
    for idx, (rel_path, full_path) in enumerate(files_to_upload, 1):
        with open(full_path, "rb") as f:
            content_b64 = base64.b64encode(f.read()).decode("ascii")
        api_path = f"{repo_url}/contents/{rel_path}"
        # Check if file exists to get sha
        r_ex = requests.get(api_path, headers=headers, timeout=20)
        payload = {
            "message": f"Upload {rel_path}",
            "content": content_b64,
        }
        if r_ex.status_code == 200 and "sha" in r_ex.json():
            payload["sha"] = r_ex.json()["sha"]
        r_put = requests.put(api_path, headers=headers, json=payload, timeout=45)
        if r_put.status_code not in (200, 201):
            print(f"  [失败] {rel_path}: {r_put.status_code} {r_put.text[:200]}")
        else:
            print(f"  [{idx}/{len(files_to_upload)}] 已上传 {rel_path}")

    # 4. Enable GitHub Pages on main /docs
    r_pages = requests.post(
        f"{repo_url}/pages",
        headers=headers,
        json={"source": {"branch": "main", "path": "/docs"}},
        timeout=20,
    )
    if r_pages.status_code in (200, 201, 409):
        print("[4/4] GitHub Pages 已开启（分支: main，目录: /docs）！")
    else:
        print(f"[提示] Pages 接口返回 {r_pages.status_code}，可在仓库 Settings -> Pages 手动选 main + /docs。")

    pages_url = f"https://{username}.github.io/{REPO_NAME}/"
    print("\n" + "=" * 60)
    print(f"仓库地址：{f'https://github.com/{username}/{REPO_NAME}'}")
    print(f"手机永久访问链接（约 1 分钟后生效）：{pages_url}")
    print("=" * 60)


if __name__ == "__main__":
    main()
