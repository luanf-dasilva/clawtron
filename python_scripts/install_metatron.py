#!/usr/bin/env python3
"""
Metatron installer

Supports:
  - RHEL/Fedora/Rocky/Alma via dnf
  - Debian/Ubuntu/Kali via apt-get

Usage:
  sudo python3 install_metatron.py
"""

import os
import shutil
import subprocess
from pathlib import Path


OPT_ROOT = Path("/opt/lab-tools")
METATRON_DIR = OPT_ROOT / "metatron"
METATRON_REPO = "https://github.com/sooryathejas/METATRON.git"
PKG_MANAGER = None

WHATWEB_REPO = "https://github.com/urbanadventurer/WhatWeb.git"
NIKTO_REPO = "https://github.com/sullo/nikto.git"

WHATWEB_DIR = OPT_ROOT / "whatweb"
NIKTO_DIR = OPT_ROOT / "nikto"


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


def enable_service(service):
    run(["systemctl", "enable", "--now", service])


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


def install_whatweb_from_source():
    print("\n========== Installing WhatWeb from source ==========")

    pkg_install(["git", "ruby", "rubygems"])

    clone_or_update(WHATWEB_REPO, WHATWEB_DIR)

    whatweb_exe = WHATWEB_DIR / "whatweb"

    if not whatweb_exe.exists():
        print(f"[!] WhatWeb executable not found at {whatweb_exe}")
        return

    run(["chmod", "+x", str(whatweb_exe)])
    run(["ln", "-sf", str(whatweb_exe), "/usr/local/bin/whatweb"])

    run(["whatweb", "--version"], check=False)


def install_nikto_from_source():
    print("\n========== Installing Nikto from source ==========")

    pkg_install(["git", "perl", "perl-core", "openssl"])

    clone_or_update(NIKTO_REPO, NIKTO_DIR)

    nikto_exe = NIKTO_DIR / "program" / "nikto.pl"

    if not nikto_exe.exists():
        print(f"[!] Nikto executable not found at {nikto_exe}")
        return

    run(["chmod", "+x", str(nikto_exe)])

    wrapper = Path("/usr/local/bin/nikto")
    wrapper.write_text(f"""#!/usr/bin/env bash
perl "{nikto_exe}" "$@"
""")
    run(["chmod", "+x", str(wrapper)])

    run(["nikto", "-Version"], check=False)


def install_ollama_and_metatron_model():
    print("\n========== Installing Ollama and METATRON model ==========")

    if not command_exists("ollama"):
        run(["bash", "-lc", "curl -fsSL https://ollama.com/install.sh | sh"])

    run(["systemctl", "enable", "--now", "ollama"], check=False)

    # 9B needs about 8.4GB+ RAM. Use 4B fallback for small VMs.
    mem_kb = 0
    with open("/proc/meminfo", "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("MemTotal:"):
                mem_kb = int(line.split()[1])
                break

    mem_gb = mem_kb / 1024 / 1024

    if mem_gb >= 9:
        base_model = "huihui_ai/qwen3.5-abliterated:9b"
    else:
        base_model = "huihui_ai/qwen3.5-abliterated:4b"

    print(f"[+] Detected RAM: {mem_gb:.2f} GB")
    print(f"[+] Pulling base model: {base_model}")

    run(["ollama", "pull", base_model])

    modelfile = METATRON_DIR / "Modelfile"

    if not modelfile.exists():
        print("[!] Modelfile not found. Cannot create metatron-qwen.")
        return

    # If using 4B fallback, patch FROM line.
    if "4b" in base_model:
        text = modelfile.read_text(errors="ignore")
        lines = text.splitlines()
        patched = []

        for line in lines:
            if line.strip().startswith("FROM "):
                patched.append(f"FROM {base_model}")
            else:
                patched.append(line)

        modelfile.write_text("\n".join(patched) + "\n")

    run(["ollama", "create", "metatron-qwen", "-f", str(modelfile)])
    run(["ollama", "list"], check=False)


def setup_metatron_database():
    print("\n========== Setting up METATRON MariaDB database ==========")

    sql = """
CREATE DATABASE IF NOT EXISTS metatron;
CREATE USER IF NOT EXISTS 'metatron'@'localhost' IDENTIFIED BY '123';
GRANT ALL PRIVILEGES ON metatron.* TO 'metatron'@'localhost';
FLUSH PRIVILEGES;

USE metatron;

CREATE TABLE IF NOT EXISTS history (
  sl_no INT AUTO_INCREMENT PRIMARY KEY,
  target VARCHAR(255) NOT NULL,
  scan_date DATETIME NOT NULL,
  status VARCHAR(50) DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS vulnerabilities (
  id INT AUTO_INCREMENT PRIMARY KEY,
  sl_no INT,
  vuln_name TEXT,
  severity VARCHAR(50),
  port VARCHAR(20),
  service VARCHAR(100),
  description TEXT,
  FOREIGN KEY (sl_no) REFERENCES history(sl_no)
);

CREATE TABLE IF NOT EXISTS fixes (
  id INT AUTO_INCREMENT PRIMARY KEY,
  sl_no INT,
  vuln_id INT,
  fix_text TEXT,
  source VARCHAR(50),
  FOREIGN KEY (sl_no) REFERENCES history(sl_no),
  FOREIGN KEY (vuln_id) REFERENCES vulnerabilities(id)
);

CREATE TABLE IF NOT EXISTS exploits_attempted (
  id INT AUTO_INCREMENT PRIMARY KEY,
  sl_no INT,
  exploit_name TEXT,
  tool_used TEXT,
  payload LONGTEXT,
  result TEXT,
  notes TEXT,
  FOREIGN KEY (sl_no) REFERENCES history(sl_no)
);

CREATE TABLE IF NOT EXISTS summary (
  id INT AUTO_INCREMENT PRIMARY KEY,
  sl_no INT,
  raw_scan LONGTEXT,
  ai_analysis LONGTEXT,
  risk_level VARCHAR(50),
  generated_at DATETIME,
  FOREIGN KEY (sl_no) REFERENCES history(sl_no)
);
"""
    run(["mysql", "-u", "root", "-e", sql])


def install_metatron():
    print("\n========== Installing METATRON ==========")

    pm = detect_package_manager()
    db_service = "mariadb"

    pkg_install([
        "git",
        "python3",
        "python3-pip",
        "python3-venv",
        "mariadb-server",
        "nmap",
        "whois",
        "curl",
        "dnsutils",
        "zstd"
    ])
    if pm == "dnf":
        # RHEL/Rocky/Alma usually do not provide whatweb/nikto cleanly
        # from base repos, so install those from source below.
        install_whatweb_from_source()
        install_nikto_from_source()

    else:
        # Debian/Ubuntu/Kali usually package these directly.
        pkg_install([
            "whatweb",
            "nikto",
        ])

    enable_service(db_service)
    clone_or_update(METATRON_REPO, METATRON_DIR)
    venv_dir = METATRON_DIR / "venv"

    if not venv_dir.exists():
        run(["python3", "-m", "venv", str(venv_dir)])

    pip = venv_dir / "bin" / "pip"

    run([str(pip), "install", "--upgrade", "pip", "setuptools", "wheel"])

    requirements = METATRON_DIR / "requirements.txt"

    if requirements.exists():
        run([str(pip), "install", "-r", str(requirements)])
    else:
        print("[!] No requirements.txt found. Skipping Python dependency install.")

    install_ollama_and_metatron_model()
    setup_metatron_database()

    print("\n[+] METATRON installed.")
    print(f"    Path: {METATRON_DIR}")


def main():
    require_root()
    detect_package_manager()
    install_base_packages()
    install_metatron()

    print("\n[+] Done.")


if __name__ == "__main__":
    main()
