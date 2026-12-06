#!/usr/bin/env python3
"""
DVWA installer

Supports:
  - RHEL/Fedora/Rocky/Alma via dnf
  - Debian/Ubuntu/Kali via apt-get

Usage:
  sudo python3 install_dvwa.py
"""

import os
import secrets
import shutil
import subprocess
from pathlib import Path


WEB_ROOT = Path("/var/www/html")
OPT_ROOT = Path("/opt/lab-tools")
DVWA_REPO = "https://github.com/digininja/DVWA.git"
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


def install_dvwa_packages():
    pm = detect_package_manager()

    if pm == "dnf":
        pkg_install([
            "httpd",
            "mariadb-server",
            "php",
            "php-mysqli",
            "php-gd",
            "php-mbstring",
            "php-xml",
            "php-json",
        ])

        return {
            "web_service": "httpd",
            "db_service": "mariadb",
            "web_user": "apache",
            "web_group": "apache",
            "web_root": WEB_ROOT,
        }

    pkg_install([
        "apache2",
        "mariadb-server",
        "php",
        "php-mysql",
        "php-gd",
        "php-mbstring",
        "php-xml",
        "php-json",
        "libapache2-mod-php",
    ])

    return {
        "web_service": "apache2",
        "db_service": "mariadb",
        "web_user": "www-data",
        "web_group": "www-data",
        "web_root": WEB_ROOT,
    }


def configure_dvwa_php_ini():
    pm = detect_package_manager()

    if pm == "dnf":
        php_ini_candidates = [
            Path("/etc/php.ini"),
        ]
    else:
        php_ini_candidates = list(Path("/etc/php").glob("*/apache2/php.ini"))

    for php_ini in php_ini_candidates:
        if not php_ini.exists():
            continue

        text = php_ini.read_text(errors="ignore")

        replacements = {
            "allow_url_include = Off": "allow_url_include = On",
            "allow_url_fopen = Off": "allow_url_fopen = On",
            "display_errors = Off": "display_errors = On",
        }

        changed = False
        for old, new in replacements.items():
            if old in text:
                text = text.replace(old, new)
                changed = True

        if changed:
            php_ini.write_text(text)
            print(f"[+] Updated PHP config: {php_ini}")


def install_dvwa():
    print("\n========== Installing DVWA ==========")

    cfg = install_dvwa_packages()

    web_service = cfg["web_service"]
    db_service = cfg["db_service"]
    web_user = cfg["web_user"]
    web_group = cfg["web_group"]
    dvwa_dir = cfg["web_root"] / "dvwa"

    enable_service(web_service)
    enable_service(db_service)

    clone_or_update(DVWA_REPO, dvwa_dir)

    config_sample = dvwa_dir / "config" / "config.inc.php.dist"
    config_file = dvwa_dir / "config" / "config.inc.php"

    if config_sample.exists() and not config_file.exists():
        shutil.copy(config_sample, config_file)

    # Reuse the password on subsequent runs so the application and database
    # stay in sync. Do not print it or put it in command-line arguments.
    password_file = OPT_ROOT / "dvwa-db-password"
    if password_file.exists():
        db_password = password_file.read_text().strip()
        if len(db_password) != 48 or any(c not in "0123456789abcdef" for c in db_password):
            raise RuntimeError(f"Invalid password file: {password_file}")
    else:
        db_password = secrets.token_hex(24)
        fd = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as password_out:
            password_out.write(db_password + "\n")

    sql = f"""
CREATE DATABASE IF NOT EXISTS dvwa;
CREATE USER IF NOT EXISTS 'dvwa'@'localhost' IDENTIFIED BY '{db_password}';
ALTER USER 'dvwa'@'localhost' IDENTIFIED BY '{db_password}';
GRANT ALL PRIVILEGES ON dvwa.* TO 'dvwa'@'localhost';
FLUSH PRIVILEGES;
"""

    subprocess.run(["mysql", "-u", "root"], input=sql, text=True, check=True)

    if config_file.exists():
        text = config_file.read_text(errors="ignore")

        text = text.replace(
            "$_DVWA[ 'db_user' ] = 'dvwa';",
            "$_DVWA[ 'db_user' ] = 'dvwa';"
        )

        import re
        text, count = re.subn(
            r"(\$_DVWA\[\s*'db_password'\s*\]\s*=\s*)[^;\n]*;",
            lambda match: match.group(1) + "'" + db_password + "';",
            text,
        )
        if count != 1:
            raise RuntimeError("Could not locate exactly one DVWA database password setting")

        text = text.replace(
            "$_DVWA[ 'db_database' ] = 'dvwa';",
            "$_DVWA[ 'db_database' ] = 'dvwa';"
        )

        config_file.write_text(text)

    configure_dvwa_php_ini()

    run(["chown", "-R", f"{web_user}:{web_group}", str(dvwa_dir)])
    run(["chmod", "-R", "755", str(dvwa_dir)])

    if detect_package_manager() == "dnf":
        run(["setsebool", "-P", "httpd_can_network_connect_db", "1"], check=False)
        run([
            "chcon",
            "-R",
            "-t",
            "httpd_sys_rw_content_t",
            str(dvwa_dir / "hackable" / "uploads")
        ], check=False)

    run(["systemctl", "restart", web_service])

    print("\n[+] DVWA installed.")
    print("    URL: http://<server-ip>/dvwa")
    print("    Then click: Create / Reset Database")
    print(f"    Config: {config_file}")
    print(f"    DB user: dvwa")
    print(f"    DB password stored in root-only file: {password_file}")


def main():
    require_root()
    detect_package_manager()
    install_base_packages()
    install_dvwa()

    print("\n[+] Done.")


if __name__ == "__main__":
    main()
