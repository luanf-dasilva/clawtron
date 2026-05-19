#!/usr/bin/env python3
"""
OpenClaw installer

Supports:
  - RHEL/Fedora/Rocky/Alma via dnf
  - Debian/Ubuntu/Kali via apt-get

Usage:
  sudo python3 install_openclaw.py
"""

import os
import shutil
import subprocess
from pathlib import Path


OPT_ROOT = Path("/opt/lab-tools")
OPENCLAW_DIR = OPT_ROOT / "openclaw"
OPENCLAW_REPO = "https://github.com/openclaw/openclaw.git"
PKG_MANAGER = None


def run(cmd, cwd=None, check=True):
    env = os.environ.copy()
    env["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + env.get("PATH", "")

    print(f"\n[+] Running: {' '.join(str(x) for x in cmd)}")
    subprocess.run(cmd, cwd=cwd, check=check, env=env)


def require_root():
    if os.geteuid() != 0:
        raise SystemExit("Run this script with sudo/root.")


def command_exists(cmd):
    return shutil.which(cmd) is not None


def detect_package_manager():
    global PKG_MANAGER

    if PKG_MANAGER:
        return PKG_MANAGER

    if command_exists("dnf"):
        PKG_MANAGER = "dnf"
    elif command_exists("apt-get"):
        PKG_MANAGER = "apt"
    else:
        raise SystemExit("Unsupported system: neither dnf nor apt-get was found.")

    return PKG_MANAGER


def pkg_install(packages):
    pm = detect_package_manager()

    if pm == "dnf":
        run(["dnf", "install", "-y", *packages])

    elif pm == "apt":
        run(["apt-get", "update"])
        run(["apt-get", "install", "-y", *packages])


def clone_or_update(repo_url, dest):
    dest = Path(dest)

    if dest.exists() and (dest / ".git").exists():
        run(["git", "config", "--global", "--add", "safe.directory", str(dest)], check=False)
        run(["git", "pull"], cwd=dest)
    elif dest.exists():
        print(f"[!] {dest} exists but is not a git repo. Skipping clone.")
    else:
        run(["git", "clone", repo_url, str(dest)])


def install_base_packages():
    pm = detect_package_manager()

    pkg_install([
            "git",
            "curl",
            "wget",
            "unzip",
            "tar",
            "python3",
            "python3-pip"
        ])

    OPT_ROOT.mkdir(parents=True, exist_ok=True)


def install_node_stack():
    print("\n========== Installing Node.js tooling ==========")
    arch = subprocess.check_output(["uname", "-m"], text=True).strip()

    if arch == "x86_64":
        node_arch = "x64"
    elif arch == "aarch64":
        node_arch = "arm64"
    else:
        raise SystemExit(f"Unsupported architecture for Node binary install: {arch}")

    version = "24.11.1"
    tarball = f"node-v{version}-linux-{node_arch}.tar.xz"
    url = f"https://nodejs.org/dist/v{version}/{tarball}"

    pkg_install(["curl", "xz"])

    run(["curl", "-fsSLO", url], cwd="/tmp")
    run(["tar", "-xJf", f"/tmp/{tarball}", "-C", "/usr/local", "--strip-components=1"])

    run(["bash", "-lc", "export PATH=/usr/local/bin:$PATH && hash -r && node --version && npm --version"])


def install_openclaw():
    print("\n========== Installing OpenClaw ==========")

    install_node_stack()
    clone_or_update(OPENCLAW_REPO, OPENCLAW_DIR)

    run(["pnpm", "install"], cwd=OPENCLAW_DIR)
    run(["pnpm", "ui:build"], cwd=OPENCLAW_DIR, check=False)
    run(["pnpm", "build"], cwd=OPENCLAW_DIR, check=False)
    run(["pnpm", "link", "--global"], cwd=OPENCLAW_DIR, check=False)

    print("\n[+] OpenClaw installed/cloned.")
    print("    Next manual step:")
    print("      openclaw onboard")
    print("    If using Ollama, check:")
    print("      curl http://127.0.0.1:11434/api/tags")


def main():
    require_root()
    detect_package_manager()
    install_base_packages()
    install_openclaw()

    print("\n[+] Done.")


if __name__ == "__main__":
    main()
