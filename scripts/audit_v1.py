#!/usr/bin/env python3
"""
Auditoría de cierre V1.0 para Proyecto-Nuclear.

Solo lectura y ejecución de pruebas. No modifica código, Git, servicios ni BD.
Genera un informe TXT con resultados PASS/WARN/FAIL/INFO.

Uso:
    python scripts/audit_v1.py
    python scripts/audit_v1.py --phase 1
    python scripts/audit_v1.py --phase 3
    python scripts/audit_v1.py --output audit/mi_informe.txt
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "audit"


class Auditor:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.counts = {"PASS": 0, "WARN": 0, "FAIL": 0, "INFO": 0}

    def write(self, text: str = "") -> None:
        self.lines.append(text)
        print(text)

    def result(self, status: str, title: str, detail: str = "") -> None:
        status = status.upper()
        self.counts[status] += 1
        line = f"[{status}] {title}"
        if detail:
            line += f" :: {detail}"
        self.write(line)

    def section(self, title: str) -> None:
        self.write("")
        self.write("=" * 72)
        self.write(title)
        self.write("=" * 72)

    def command(
        self,
        args: list[str],
        *,
        timeout: int = 60,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        try:
            completed = subprocess.run(
                args,
                cwd=PROJECT_ROOT,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
            return completed.returncode, completed.stdout.strip()
        except FileNotFoundError:
            return 127, f"Comando no encontrado: {args[0]}"
        except subprocess.TimeoutExpired:
            return 124, f"Timeout después de {timeout}s: {' '.join(args)}"
        except Exception as exc:
            return 125, f"{type(exc).__name__}: {exc}"

    def run_test(self, title: str, paths: list[str], timeout: int = 300) -> None:
        code, output = self.command(["pytest", "-q", *paths], timeout=timeout)
        tail = "\n".join(output.splitlines()[-8:]) if output else "(sin salida)"
        if code == 0:
            self.result("PASS", title, tail.replace("\n", " | "))
        else:
            self.result(
                "FAIL",
                title,
                f"exit={code}; {tail.replace(chr(10), ' | ')}",
            )

    def service(self, name: str) -> None:
        if shutil.which("systemctl") is None:
            self.result("WARN", f"Servicio {name}", "systemctl no disponible")
            return
        code, output = self.command(["systemctl", "is-active", name])
        if code == 0 and output == "active":
            self.result("PASS", f"Servicio {name}", "active")
        else:
            self.result("WARN", f"Servicio {name}", output or f"exit={code}")

    def file_exists(self, relative: str, required: bool = True) -> None:
        path = PROJECT_ROOT / relative
        if path.exists():
            self.result("PASS", f"Archivo/directorio {relative}", "existe")
        elif required:
            self.result("FAIL", f"Archivo/directorio {relative}", "no existe")
        else:
            self.result("WARN", f"Archivo/directorio {relative}", "no existe")

    def phase1(self) -> None:
        self.section("FASE 1 - GIT, ENTORNO Y REPRODUCIBILIDAD")

        if not (PROJECT_ROOT / ".git").exists():
            self.result("FAIL", "Repositorio Git", "no se detectó .git")
            return

        code, branch = self.command(["git", "branch", "--show-current"])
        if code == 0:
            self.result("PASS", "Rama Git detectada", branch)

        code, status = self.command(["git", "status", "--porcelain"])
        if code == 0 and not status:
            self.result("PASS", "Working tree limpio")
        elif code == 0:
            self.result("FAIL", "Working tree limpio", status.replace("\n", " | "))
        else:
            self.result("FAIL", "git status", f"exit={code}")

        code, commit = self.command(["git", "log", "-1", "--oneline", "--decorate"])
        if code == 0:
            self.result("INFO", "Último commit", commit)

        code, tracking = self.command(["git", "branch", "-vv"])
        if code == 0:
            self.result("INFO", "Tracking de ramas", tracking.replace("\n", " | "))

        self.result("INFO", "Python", sys.version.split()[0])

        for command, label, args in [
            ("pytest", "pytest", ["pytest", "--version"]),
            ("python", "Python ejecutable", [sys.executable, "--version"]),
            ("git", "Git", ["git", "--version"]),
        ]:
            if shutil.which(command):
                code, output = self.command(args)
                if code == 0:
                    self.result("PASS", label, output)
                else:
                    self.result("WARN", label, output)
            else:
                self.result("FAIL", label, "comando no disponible")

        code, openmc = self.command(
            [sys.executable, "-c", "import openmc; print(openmc.__version__)"]
        )
        if code == 0:
            self.result("PASS", "OpenMC importable", openmc)
        else:
            self.result("FAIL", "OpenMC importable", openmc)

    def phase2(self) -> None:
        self.section("FASE 2 - CORE DE SIMULACIÓN Y FÍSICA")

        for relative in [
            "src/nuclear_sim/plant/reactor.py",
            "src/nuclear_sim/plant/reactor_kinetics.py",
            "src/nuclear_sim/plant/reactor_dynamics.py",
            "src/nuclear_sim/plant/plant_controller.py",
            "src/nuclear_sim/plant/simulation.py",
            "src/nuclear_sim/thermal/thermal_model.py",
            "src/nuclear_sim/nuclear/openmc",
        ]:
            self.file_exists(relative)

        self.run_test(
            "Tests de reactor/dinámica",
            [
                "tests/test_reactor_dynamics.py",
                "tests/test_plant_dynamics_integration.py",
                "tests/test_plant_controller.py",
            ],
        )
        self.run_test("Tests de simulación de planta", ["tests/test_plant_simulation.py"])

        code, output = self.command(
            [
                sys.executable,
                "-c",
                (
                    "from nuclear_sim.plant.reactor import Reactor; "
                    "from nuclear_sim.plant.reactor_dynamics import ReactorDynamics; "
                    "from nuclear_sim.plant.plant_controller import PlantController; "
                    "from nuclear_sim.plant.simulation import PlantSimulation; "
                    "print('imports OK')"
                ),
            ]
        )
        if code == 0:
            self.result("PASS", "Imports del core", output)
        else:
            self.result("FAIL", "Imports del core", output)

    def phase3(self) -> None:
        self.section("FASE 3 - SEGURIDAD, SCRAM Y COMPOSICIÓN")

        for relative in [
            "src/nuclear_sim/plant/composition.py",
            "src/nuclear_sim/plant/scram.py",
            "src/nuclear_sim/plant/safety_integration.py",
            "src/nuclear_sim/safety/limits.py",
            "src/nuclear_sim/safety/system.py",
            "src/nuclear_sim/safety/controller.py",
            "src/nuclear_sim/safety/emergency.py",
            "src/nuclear_sim/safety/alarm.py",
            "src/nuclear_sim/safety/incident.py",
        ]:
            self.file_exists(relative)

        self.run_test("Tests de datos inválidos y límites", ["tests/test_safety_invalid_data.py"])
        self.run_test(
            "Tests de integración Safety/SCRAM",
            ["tests/test_safety_scram_integration.py"],
            timeout=300,
        )
        self.run_test("Tests del sistema de seguridad", ["tests/test_safety_system.py"])
        self.run_test(
            "Tests de alarmas/incidentes/emergencia",
            ["tests/test_alarm.py", "tests/test_incident.py", "tests/test_emergency.py"],
        )

    def phase4(self) -> None:
        self.section("FASE 4 - TELEMETRÍA, PERSISTENCIA Y BASE DE DATOS")

        for relative in [
            "src/nuclear_sim/telemetry/collector.py",
            "src/nuclear_sim/telemetry/simulation_recorder.py",
            "src/nuclear_sim/database/connection.py",
        ]:
            self.file_exists(relative)

        self.run_test("Tests de telemetría", ["tests/test_telemetry.py"])
        self.run_test("Suite completa", ["tests"], timeout=900)

        env_file = Path.home() / ".nuclear_sim_env"
        if env_file.exists():
            self.result("PASS", "Archivo de entorno de producción", str(env_file))
        else:
            self.result("WARN", "Archivo de entorno de producción", f"no existe {env_file}")

        if env_file.exists():
            keys: set[str] = set()
            try:
                for raw in env_file.read_text().splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    keys.add(line.split("=", 1)[0].strip())
            except OSError as exc:
                self.result("WARN", "Lectura del entorno de producción", str(exc))

            expected = {
                "MYSQL_HOST",
                "MYSQL_PORT",
                "MYSQL_USER",
                "MYSQL_PASSWORD",
                "MYSQL_DATABASE",
            }
            missing = sorted(expected - keys)
            if missing:
                self.result(
                    "WARN",
                    "Variables MySQL de producción",
                    "faltan: " + ", ".join(missing),
                )
            else:
                self.result("PASS", "Variables MySQL de producción", "todas presentes")

        self.service("mysql")

        if shutil.which("mysql"):
            mysql_env = os.environ.copy()
            if env_file.exists():
                for raw in env_file.read_text().splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    key = key.strip()
                    value = value.strip().strip('"').strip("'")
                    if key.startswith("MYSQL_"):
                        mysql_env[key] = value

            db_name = mysql_env.get("MYSQL_DATABASE", "nuclear_sim")
            mysql_env["MYSQL_PWD"] = mysql_env.get("MYSQL_PASSWORD", "")
            mysql_args = [
                "mysql",
                "--batch",
                "--skip-column-names",
                "-h",
                mysql_env.get("MYSQL_HOST", "127.0.0.1"),
                "-P",
                mysql_env.get("MYSQL_PORT", "3306"),
                "-u",
                mysql_env.get("MYSQL_USER", "nuclear_sim_app"),
                "-e",
                (
                    "SELECT COUNT(*) FROM information_schema.tables "
                    f"WHERE table_schema='{db_name}';"
                ),
            ]
            code, output = self.command(mysql_args, env=mysql_env)
            if code == 0:
                self.result("PASS", "Consulta MySQL de esquema", f"tablas={output}")
            else:
                self.result(
                    "WARN",
                    "Consulta MySQL de esquema",
                    "no se pudo consultar sin intervención; "
                    + output.replace("\n", " | "),
                )
        else:
            self.result("WARN", "Cliente mysql", "no disponible")

    def phase5(self) -> None:
        self.section("FASE 5 - WEB, SERVICIOS, RED Y DASHBOARD")

        for relative in [
            "src/nuclear_sim/web",
            "src/nuclear_sim/web/templates/dashboard.html",
            "src/nuclear_sim/web/static/style.css",
        ]:
            self.file_exists(relative, required=False)

        self.service("nuclear-sim")
        self.service("nginx")

        if shutil.which("nginx"):
            code, output = self.command(["nginx", "-t"])
            if code == 0:
                self.result("PASS", "Configuración Nginx", output.replace("\n", " | "))
            elif os.geteuid() != 0 and (
                "permission denied" in output.lower()
                or "denied" in output.lower()
                or "pid" in output.lower()
            ):
                self.result(
                    "INFO",
                    "Configuración Nginx",
                    "requiere privilegios para una comprobación completa; "
                    + output.replace("\n", " | "),
                )
            else:
                self.result("FAIL", "Configuración Nginx", output.replace("\n", " | "))

        if shutil.which("ss"):
            code, output = self.command(["ss", "-lnt"])
            if code == 0:
                interesting = [
                    line
                    for line in output.splitlines()
                    if ":80 " in line or ":443 " in line or ":5000 " in line
                ]
                self.result(
                    "INFO",
                    "Puertos TCP relevantes",
                    " | ".join(interesting) if interesting else "no encontrados",
                )

        if shutil.which("ufw"):
            code, output = self.command(["ufw", "status"])
            if code == 0:
                self.result("INFO", "Estado UFW", output.replace("\n", " | "))
            elif os.geteuid() != 0:
                self.result(
                    "INFO",
                    "Estado UFW",
                    "requiere privilegios para consultar el estado completo; "
                    + output.replace("\n", " | "),
                )
            else:
                self.result("FAIL", "Estado UFW", output.replace("\n", " | "))

        try:
            with socket.create_connection(("127.0.0.1", 80), timeout=3) as sock:
                request = (
                    "GET / HTTP/1.1\r\n"
                    "Host: localhost\r\n"
                    "Connection: close\r\n\r\n"
                ).encode()
                sock.sendall(request)
                response = sock.recv(256).decode(errors="replace")
            if response.startswith("HTTP/"):
                self.result("PASS", "HTTP local", response.splitlines()[0])
            else:
                self.result("WARN", "HTTP local", "respuesta no HTTP")
        except OSError as exc:
            self.result("WARN", "HTTP local", str(exc))

    def phase6(self) -> None:
        self.section("FASE 6 - DOCUMENTACIÓN Y CIERRE V1.0")

        for relative in ["README.md", "pyproject.toml", "tests", "src"]:
            self.file_exists(relative, required=False)

        docs_candidates = ["docs", "README.md", "documentation"]
        existing = [x for x in docs_candidates if (PROJECT_ROOT / x).exists()]
        if existing:
            self.result("PASS", "Documentación básica", ", ".join(existing))
        else:
            self.result("WARN", "Documentación básica", "no se encontró estructura documental")

        self.result(
            "INFO",
            "Criterio de cierre",
            "V1.0 se considerará cerrada solo después de revisar manualmente "
            "los WARN/FAIL y completar la prueba funcional end-to-end.",
        )

    def summary(self) -> None:
        self.section("RESUMEN DE AUDITORÍA V1.0")
        for key in ("PASS", "WARN", "FAIL", "INFO"):
            self.write(f"{key:>5}: {self.counts[key]}")

        if self.counts["FAIL"]:
            verdict = "NO CERRAR V1.0: hay FAIL que requieren corrección."
        elif self.counts["WARN"]:
            verdict = "V1.0 CANDIDATA A CIERRE: revisar WARN antes de declarar cierre."
        else:
            verdict = "V1.0 CANDIDATA A CIERRE: no se detectaron WARN/FAIL automáticos."

        self.write("")
        self.write(f"RESULTADO: {verdict}")

    def save(self, output: Path) -> None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("\n".join(self.lines) + "\n", encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Auditoría V1.0 Proyecto-Nuclear")
    parser.add_argument("--phase", type=int, choices=range(1, 7), help="Ejecutar solo una fase (1-6).")
    parser.add_argument("--output", type=Path, help="Ruta del informe TXT.")
    return parser.parse_args()


def main() -> int:
    if Path.cwd().resolve() != PROJECT_ROOT:
        print(f"Ejecuta el script desde la raíz del proyecto: {PROJECT_ROOT}", file=sys.stderr)
        return 2

    args = parse_args()
    auditor = Auditor()
    now = dt.datetime.now().astimezone()

    auditor.write("AUDITORÍA DE CIERRE V1.0 - PROYECTO NUCLEAR")
    auditor.write(f"Fecha: {now.isoformat()}")
    auditor.write(f"Proyecto: {PROJECT_ROOT}")
    auditor.write(f"Python: {sys.executable}")

    phases = {
        1: auditor.phase1,
        2: auditor.phase2,
        3: auditor.phase3,
        4: auditor.phase4,
        5: auditor.phase5,
        6: auditor.phase6,
    }

    if args.phase:
        phases[args.phase]()
    else:
        for phase in range(1, 7):
            phases[phase]()

    auditor.summary()

    output = args.output
    if output is None:
        stamp = now.strftime("%Y%m%d_%H%M%S")
        output = DEFAULT_OUTPUT_DIR / f"auditoria_v1_{stamp}.txt"
    elif not output.is_absolute():
        output = PROJECT_ROOT / output

    auditor.save(output)
    print(f"\nInforme guardado en: {output}")
    return 1 if auditor.counts["FAIL"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
