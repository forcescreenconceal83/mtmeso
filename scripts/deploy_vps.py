# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from datetime import datetime
import io
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import time
from zoneinfo import ZoneInfo

import paramiko
from scp import SCPClient

BRT = ZoneInfo("America/Sao_Paulo")

DEFAULT_PROD_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOMOLOG_ROOT = DEFAULT_PROD_ROOT.parent / "cortex-ia-homolog"

PACKAGE_EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "GIT",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        "backups",
        "logs",
        "data",
        "mobile",
        "mobile_charts",
        "releases",
    }
)

PACKAGE_EXCLUDED_SUFFIXES: frozenset[str] = frozenset(
    {
        ".pyc",
        ".pyo",
        ".pyd",
        ".db",
        ".db-wal",
        ".db-shm",
        ".sqlite",
        ".sqlite3",
        ".enc",
        ".key",
        ".apk",
        ".aab",
        ".jks",
        ".keystore",
        ".zip",
        ".gz",
        ".tar",
    }
)


@dataclass(frozen=True)
class DeployTargetSpec:
    key: str
    slug: str
    service_name: str
    port: int
    local_root: Path
    description: str


def _extract_local_version(local_root: Path) -> str:
    settings_path = local_root / "config" / "settings.py"
    if not settings_path.exists():
        return "0.3.0"
    try:
        tree = ast.parse(settings_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Attribute):
                if node.target.attr == "VERSION" and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    return node.value.value
    except Exception:
        pass
    return "0.3.0"


def resolve_targets(
    target_arg: str,
    prod_root: Path = DEFAULT_PROD_ROOT,
    homolog_root: Path = DEFAULT_HOMOLOG_ROOT,
) -> list[DeployTargetSpec]:
    prod_spec = DeployTargetSpec(
        key="prod",
        slug="cortex-ia",
        service_name="cortex-ia",
        port=8000,
        local_root=prod_root,
        description="Córtex IA - Produção Real B3",
    )
    homolog_spec = DeployTargetSpec(
        key="homolog",
        slug="cortex-ia-homolog",
        service_name="cortex-ia-homolog",
        port=9001,
        local_root=homolog_root,
        description="Córtex IA - Homologação Simulada B3",
    )
    choice = target_arg.strip().lower()
    if choice == "prod":
        return [prod_spec]
    if choice == "homolog":
        return [homolog_spec]
    if choice == "both":
        return [homolog_spec, prod_spec]
    raise ValueError(f"Alvo inválido: {target_arg}")


def read_vps_credentials_from_env() -> tuple[str, int, str, str]:
    host = os.environ.get("VPS_HOST", "").strip()
    port_raw = os.environ.get("VPS_PORT", "22").strip() or "22"
    user = os.environ.get("VPS_USER", "").strip()
    password = os.environ.get("VPS_PASS", "")
    if not host or not user or not password:
        raise RuntimeError(
            "Credenciais ausentes: defina VPS_HOST, VPS_PORT, VPS_USER e VPS_PASS nas variáveis de ambiente."
        )
    return host, int(port_raw), user, password


def should_package_file(rel: Path) -> bool:
    if any(part in PACKAGE_EXCLUDED_DIRS for part in rel.parts):
        return False
    name = rel.name
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return False
    lower = name.lower()
    if any(lower.endswith(suf) for suf in PACKAGE_EXCLUDED_SUFFIXES):
        return False
    return True


def build_clean_tarball(local_root: Path, slug: str) -> Path:
    if not local_root.exists():
        raise FileNotFoundError(f"Diretório local não encontrado para {slug}: {local_root}")
    fd, tmp_name = tempfile.mkstemp(prefix=f"{slug}_", suffix=".tar.gz")
    os.close(fd)
    archive_path = Path(tmp_name)
    with tarfile.open(archive_path, mode="w:gz") as tf:
        for file_path in sorted(local_root.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(local_root)
            if not should_package_file(rel):
                continue
            raw_bytes = file_path.read_bytes()
            info = tarfile.TarInfo(name=rel.as_posix())
            info.size = len(raw_bytes)
            info.mtime = int(file_path.stat().st_mtime)
            info.mode = 0o755 if (file_path.suffix == ".sh" or file_path.name == "gradlew") else 0o644
            info.uid = 0
            info.gid = 0
            tf.addfile(info, io.BytesIO(raw_bytes))
    return archive_path


def render_systemd_unit(spec: DeployTargetSpec, remote_dir: str, vps_user: str) -> str:
    central_log_dir = f"/var/log/projetos/{spec.slug}"
    venv_dir = f"{remote_dir}/.venv"
    rw_paths = (
        f"{remote_dir}/data {remote_dir}/logs {remote_dir}/backups {central_log_dir}"
    )
    lines = [
        "[Unit]",
        f"Description={spec.description}",
        "After=network-online.target",
        "Wants=network-online.target",
        "StartLimitIntervalSec=60",
        "StartLimitBurst=3",
        "",
        "[Service]",
        "Type=simple",
        f"User={vps_user}",
        f"Group={vps_user}",
        f"WorkingDirectory={remote_dir}",
        f"EnvironmentFile=-{remote_dir}/.env",
        f'Environment="PATH={venv_dir}/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"',
        f"ExecStartPre=/bin/mkdir -p {central_log_dir}",
        f"ExecStart={venv_dir}/bin/python main.py",
        "Restart=always",
        "RestartSec=10",
        "TimeoutStopSec=90",
        f"StandardOutput=append:{central_log_dir}/systemd-out.log",
        f"StandardError=append:{central_log_dir}/systemd-error.log",
        "UMask=0077",
        "LimitNOFILE=65535",
        "ProtectSystem=strict",
        "ProtectKernelTunables=true",
        "ProtectControlGroups=true",
        "RestrictSUIDSGID=true",
        f"ReadWritePaths={rw_paths}",
        "PrivateTmp=true",
        "NoNewPrivileges=true",
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "",
    ]
    return "\n".join(lines)


def _exec_remote(
    ssh: paramiko.SSHClient,
    command: str,
    sudo_password: str | None = None,
    timeout: int = 180,
) -> tuple[int, str, str]:
    stdin, stdout, stderr = ssh.exec_command(command, timeout=timeout)
    if sudo_password is not None:
        stdin.write(sudo_password + "\n")
        stdin.flush()
    stdin.channel.shutdown_write()
    out_text = stdout.read().decode("utf-8", errors="replace")
    err_text = stderr.read().decode("utf-8", errors="replace")
    exit_code = stdout.channel.recv_exit_status()
    return exit_code, out_text, err_text


def _deploy_and_verify_mt5_bridge(
    ssh: paramiko.SSHClient,
    remote_dir: str,
    vps_pass: str,
) -> None:
    compose_dir = f"{remote_dir}/infra/docker"
    rebuild_cmd = (
        f"sudo -S -p '' bash -c \""
        f"cd '{remote_dir}' && "
        f"(docker compose -f '{compose_dir}/docker-compose.yml' --env-file '{remote_dir}/.env' up -d --build mt5-bridge || "
        f"docker-compose -f '{compose_dir}/docker-compose.yml' --env-file '{remote_dir}/.env' up -d --build mt5-bridge)\""
    )
    rc_b, _, err_b = _exec_remote(ssh, rebuild_cmd, sudo_password=vps_pass, timeout=420)
    if rc_b != 0:
        raise RuntimeError(f"Falha ao reconstruir container mt5-bridge: {err_b}")

    bridge_health_cmd = (
        f"bash -c \""
        f"BRIDGE_URL=\\$(grep -E '^MT5_BRIDGE_URL=' '{remote_dir}/.env' 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '\\\"\\r' || true); "
        f"BRIDGE_KEY=\\$(grep -E '^BRIDGE_API_KEY=' '{remote_dir}/.env' 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '\\\"\\r' || true); "
        f"[ -z \\\"\\$BRIDGE_URL\\\" ] && BRIDGE_URL='http://127.0.0.1:5000'; "
        f"curl -s -o /dev/null -w '%{{http_code}}' -H \\\"X-Bridge-Key: \\$BRIDGE_KEY\\\" \\\"\\${{BRIDGE_URL%/}}/health\\\"\""
    )
    bridge_ok = False
    for _ in range(30):
        time.sleep(2.0)
        rc_bh, out_bh, _ = _exec_remote(ssh, bridge_health_cmd, timeout=15)
        code = out_bh.strip()[:3]
        if rc_bh == 0 and code in ("200", "401"):
            bridge_ok = True
            break
    if not bridge_ok:
        raise RuntimeError("Health check do container mt5-bridge falhou após rebuild.")


def deploy_single_target(
    ssh: paramiko.SSHClient,
    spec: DeployTargetSpec,
    vps_user: str,
    vps_pass: str,
    with_bridge: bool = False,
) -> None:
    remote_dir = f"/home/{vps_user}/{spec.slug}"
    central_log_dir = f"/var/log/projetos/{spec.slug}"
    remote_tar = f"/tmp/{spec.slug}_deploy.tar.gz"
    remote_unit_tmp = f"/tmp/{spec.service_name}.service"
    version_str = _extract_local_version(spec.local_root)
    stamp = datetime.now(tz=BRT).strftime("%Y-%m-%d_%H%M%S")
    remote_backup_file = f"{remote_dir}/backups/backup_v{version_str}_pre_deploy_{stamp}.tar.gz"
    remote_sqlite_stage = f"{remote_dir}/backups/.sqlite_stage_{stamp}"

    archive_path = build_clean_tarball(spec.local_root, spec.slug)
    try:
        with SCPClient(ssh.get_transport()) as scp_client:
            scp_client.put(str(archive_path), remote_tar)

            unit_bytes = render_systemd_unit(spec, remote_dir, vps_user).encode("utf-8")
            scp_client.putfo(io.BytesIO(unit_bytes), remote_unit_tmp)
    finally:
        archive_path.unlink(missing_ok=True)

    atomic_sqlite_py = (
        "import os, pathlib, sqlite3; "
        f"data_dir = pathlib.Path('{remote_dir}/data'); "
        f"stage_dir = pathlib.Path('{remote_sqlite_stage}/data'); "
        "stage_dir.mkdir(parents=True, exist_ok=True); "
        "os.chmod(stage_dir.parent, 0o700); "
        "dbs = [p for p in data_dir.glob('*.db') if p.is_file()] if data_dir.exists() else []; "
        "[("
        "c1 := sqlite3.connect(str(p), timeout=15.0), "
        "c2 := sqlite3.connect(str(stage_dir / p.name), timeout=15.0), "
        "c1.backup(c2), c2.close(), c1.close(), os.chmod(stage_dir / p.name, 0o600)"
        ") for p in dbs]"
    )

    extract_and_perm_cmd = (
        f"set -e; "
        f"mkdir -p '{remote_dir}' '{remote_dir}/data' '{remote_dir}/data/.keys' "
        f"'{remote_dir}/backups' '{remote_dir}/logs'; "
        f"chmod 700 '{remote_dir}/data' '{remote_dir}/data/.keys' '{remote_dir}/backups'; "
        f"if [ -f '{remote_dir}/main.py' ]; then "
        f"mkdir -p '{remote_sqlite_stage}'; chmod 700 '{remote_sqlite_stage}'; "
        f"python3 -c \"{atomic_sqlite_py}\" 2>/dev/null || true; "
        f"tar --exclude='.venv' --exclude='backups' --exclude='logs' --exclude='__pycache__' "
        f"--exclude='data/*.db' --exclude='data/*.db-wal' --exclude='data/*.db-shm' "
        f"-czf '{remote_backup_file}' -C '{remote_dir}' . -C '{remote_sqlite_stage}' . 2>/dev/null || true; "
        f"rm -rf '{remote_sqlite_stage}'; "
        f"chmod 600 '{remote_backup_file}' 2>/dev/null || true; "
        f"fi; "
        f"if [ -f '{remote_dir}/.env' ]; then cp -p '{remote_dir}/.env' '{remote_dir}/backups/.env.keep'; chmod 600 '{remote_dir}/backups/.env.keep'; fi; "
        f"tar -xzf '{remote_tar}' -C '{remote_dir}'; "
        f"rm -f '{remote_tar}'; "
        f"if [ -f '{remote_dir}/backups/.env.keep' ]; then mv '{remote_dir}/backups/.env.keep' '{remote_dir}/.env'; "
        f"elif [ ! -f '{remote_dir}/.env' ] && [ -f '{remote_dir}/.env.example' ]; then cp '{remote_dir}/.env.example' '{remote_dir}/.env'; fi; "
        f"chmod 700 '{remote_dir}/data' '{remote_dir}/data/.keys' '{remote_dir}/backups'; "
        f"if [ -f '{remote_dir}/.env' ]; then chmod 600 '{remote_dir}/.env'; fi; "
        f"find '{remote_dir}/data' -maxdepth 2 -type f -exec chmod 600 {{}} + 2>/dev/null || true; "
        f"if [ ! -x '{remote_dir}/.venv/bin/python' ]; then python3 -m venv '{remote_dir}/.venv'; fi; "
        f"grep -viE '^\\s*metatrader5' '{remote_dir}/requirements.txt' | '{remote_dir}/.venv/bin/python' -m pip install -q -r /dev/stdin"
    )
    rc, _, err = _exec_remote(ssh, extract_and_perm_cmd, timeout=300)
    if rc != 0:
        raise RuntimeError(f"Falha ao preparar arquivos/venv em {remote_dir}: {err}")

    if with_bridge and spec.key == "prod":
        _deploy_and_verify_mt5_bridge(ssh, remote_dir, vps_pass)

    sudo_setup_cmd = (
        f"sudo -S -p '' bash -c \""
        f"mkdir -p '{central_log_dir}' && "
        f"chown -R {vps_user}:{vps_user} '{central_log_dir}' && "
        f"mv '{remote_unit_tmp}' '/etc/systemd/system/{spec.service_name}.service' && "
        f"chmod 644 '/etc/systemd/system/{spec.service_name}.service' && "
        f"systemctl daemon-reload && "
        f"systemctl enable '{spec.service_name}.service' && "
        f"systemctl restart '{spec.service_name}.service'\""
    )
    rc_s, _, err_s = _exec_remote(ssh, sudo_setup_cmd, sudo_password=vps_pass, timeout=120)
    if rc_s != 0:
        raise RuntimeError(f"Falha ao configurar systemd/logs para {spec.service_name}: {err_s}")

    healthy = False
    health_check_cmd = (
        f"curl -s -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{spec.port}/login"
    )
    for _ in range(20):
        time.sleep(2.0)
        rc_h, out_h, _ = _exec_remote(ssh, health_check_cmd, timeout=15)
        code_str = out_h.strip()[:3]
        if rc_h == 0 and code_str in ("200", "302", "307", "401"):
            healthy = True
            break

    if not healthy:
        raise RuntimeError(f"Health check HTTP falhou na porta {spec.port} para {spec.service_name}.")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="deploy_vps")
    parser.add_argument("--target", choices=("prod", "homolog", "both"), default="prod")
    parser.add_argument("--prod-root", type=Path, default=DEFAULT_PROD_ROOT)
    parser.add_argument("--homolog-root", type=Path, default=DEFAULT_HOMOLOG_ROOT)
    parser.add_argument("--with-bridge", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    targets = resolve_targets(args.target, prod_root=args.prod_root, homolog_root=args.homolog_root)

    if args.dry_run:
        for spec in targets:
            tar_path = build_clean_tarball(spec.local_root, spec.slug)
            size_kb = round(tar_path.stat().st_size / 1024.0, 1)
            tar_path.unlink(missing_ok=True)
            bridge_note = (
                " (+ rebuild mt5-bridge)"
                if (bool(args.with_bridge) and spec.key == "prod")
                else ""
            )
            sys.stdout.write(
                f"[DRY-RUN] Pacote validado para {spec.slug} (porta {spec.port}){bridge_note}: {size_kb} KB\n"
            )
        return 0

    host, port, user, password = read_vps_credentials_from_env()
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        ssh.connect(hostname=host, port=port, username=user, password=password, timeout=25)
        for spec in targets:
            sys.stdout.write(f"Iniciando deploy em {spec.slug} (porta {spec.port})...\n")
            deploy_single_target(
                ssh,
                spec,
                user,
                password,
                with_bridge=bool(args.with_bridge),
            )
            sys.stdout.write(f"Deploy concluído e validado para {spec.slug} (porta {spec.port}).\n")
    finally:
        ssh.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
