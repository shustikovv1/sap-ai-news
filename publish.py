#!/usr/bin/env python3
"""Синхронизация ленты с t.me/s и публикация в git-remote, если он настроен.

Рутина канала может вызывать этот скрипт (или publish.sh) после каждого поста:

  python3 /workspace/sap_ai_news/site/publish.py

Путь публикации:
  1) python3 build.py --sync  — пересобрать docs/ из t.me/s/sap_ai_news
  2) если в site/ есть git-репозиторий с remote origin и рабочими
     учётными данными — commit + git push (GitHub Pages подхватит docs/
     через workflow .github/workflows/pages.yml или через branch/docs)
  3) иначе сборка остаётся локальной. Коннектор cursor-github не умеет
     создавать/обновлять файлы в репозитории (нет push_files /
     create_or_update_file), поэтому рутина не может выгрузить сайт
     через MCP. Нужен либо git push с этой машины (deploy key / gh auth),
     либо загрузка через облачного агента Cursor в репозиторий
     shustikovv1/sap-ai-news.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

DIR = Path(__file__).resolve().parent
CONFIG = DIR / "config.json"


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=kw.pop("cwd", DIR), text=True, **kw)


def wanted_url(cfg: dict) -> str:
    repo = (os.environ.get("SITE_GIT_REMOTE") or cfg.get("github_repo") or "").strip()
    if cfg.get("base_url"):
        return str(cfg["base_url"]).rstrip("/")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return f"https://{owner}.github.io/{name}"
    return ""


def explain_no_push(cfg: dict, *, committed: bool = False) -> None:
    url = wanted_url(cfg)
    repo = cfg.get("github_repo") or "shustikovv1/sap-ai-news"
    prefix = "Коммит создан локально, " if committed else "Сайт собран в docs/, "
    print(
        prefix
        + "но выгрузить его в GitHub сейчас нельзя.\n"
        "Коннектор cursor-github не содержит инструментов записи файлов "
        "(нет push_files / create_or_update_file), а git remote/учётные "
        "данные на этой машине не настроены. Обход токенов коннектора не используется.\n"
        "Чтобы обновления из рутины шли сами, нужен git push:\n"
        f"  cd /workspace/sap_ai_news/site && git init -b main\n"
        f"  git remote add origin https://github.com/{repo}.git\n"
        "  # и рабочая аутентификация (deploy key или gh auth login),\n"
        "  # которую задаёт пользователь, а не поиск секретов.\n"
        "После первого push в Settings → Pages выберите либо\n"
        "  Source: GitHub Actions (рекомендуется, есть workflow),\n"
        "  либо Deploy from a branch: main / docs.\n"
        + (f"Ожидаемый URL: {url}/\n" if url else "")
    )


def main() -> int:
    extra = sys.argv[1:]
    cmd = [sys.executable, str(DIR / "build.py"), "--sync", *extra]
    print("→", " ".join(cmd))
    built = run(cmd)
    if built.returncode != 0:
        return built.returncode

    cfg = json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else {}
    url = wanted_url(cfg)

    git_dir = DIR / ".git"
    if not git_dir.exists():
        explain_no_push(cfg)
        return 0

    status = run(["git", "status", "--porcelain"], capture_output=True)
    if status.returncode != 0:
        print("git status не удался:", status.stderr)
        return 1

    if status.stdout.strip():
        run(
            [
                "git",
                "add",
                "docs",
                "cache",
                "config.json",
                "style.css",
                "build.py",
                "publish.py",
                "publish.sh",
                "README.md",
                ".github",
                ".gitignore",
            ]
        )
        commit = run(
            ["git", "commit", "-m", "Update SAP AI news site"],
            capture_output=True,
        )
        if commit.returncode != 0:
            msg = (commit.stdout or "") + (commit.stderr or "")
            if "nothing to commit" in msg.lower() or "нечего коммитить" in msg.lower():
                print("Нет изменений для публикации.")
            else:
                print(msg)
                return commit.returncode
    else:
        print("Нет локальных изменений для коммита.")

    remotes = run(["git", "remote"], capture_output=True)
    if "origin" not in (remotes.stdout or ""):
        explain_no_push(cfg, committed=True)
        return 0

    push = run(["git", "push", "origin", "HEAD"])
    if push.returncode != 0:
        print("Не удалось выполнить git push. Сайт собран локально в docs/.")
        explain_no_push(cfg, committed=True)
        return push.returncode
    print("Опубликовано.", f"URL: {url}/" if url else "")
    return 0


if __name__ == "__main__":
    sys.exit(main())
