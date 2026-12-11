"""Run the synthetic suite on its own disposable loopback PostgreSQL cluster."""
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile


def main():
    repo = Path(__file__).resolve().parents[1]
    common_git = subprocess.check_output(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=repo, text=True,
    ).strip()
    portable = Path(common_git).parent / ".agent/tooling/smoke/pg16/pgsql/bin"
    search = os.pathsep.join([str(portable), os.environ.get("PATH", "")])
    tools = ("initdb", "pg_ctl", "createdb", "psql", "pg_dump", "pg_restore")
    bins = {name: shutil.which(name, path=search) for name in tools}
    if not all(bins.values()):
        raise SystemExit("Put PostgreSQL tools on PATH or use the project portable installation.")

    env = {key: value for key, value in os.environ.items() if not key.startswith(("SECRETARY_", "PG"))}
    env["PATH"] = search
    admin_password, app_password = secrets.token_hex(24), secrets.token_hex(24)
    env.update(PGPASSWORD=admin_password, PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")

    def run(*args, **kwargs):
        subprocess.run(args, cwd=repo, env=env, check=True, text=True, **kwargs)

    with tempfile.TemporaryDirectory(prefix="secretary-v1-qa-") as folder:
        data = Path(folder) / "cluster"
        pwfile = Path(folder) / "init-password"
        pwfile.write_text(admin_password + "\n", encoding="ascii")
        run(bins["initdb"], "-D", data, "-U", "qa_owner", "--auth=scram-sha-256",
            f"--pwfile={pwfile}", "--locale=C", "-E", "UTF8", stdout=subprocess.DEVNULL)
        pwfile.unlink()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = str(sock.getsockname()[1])
        run(bins["pg_ctl"], "-D", data, "-l", Path(folder) / "postgres.log",
            "-o", f"-p {port} -h 127.0.0.1", "-w", "start")
        try:
            connection = ("-h", "127.0.0.1", "-p", port, "-U", "qa_owner")
            database = "secretary_v1_synthetic"
            run(bins["createdb"], *connection, database)
            run(bins["psql"], *connection, "-d", database, "-v", "ON_ERROR_STOP=1", "-f", "-",
                input=f"CREATE ROLE secretary_app LOGIN PASSWORD '{app_password}';\n"
                      "REVOKE CREATE ON SCHEMA public FROM PUBLIC;\n"
                      "GRANT USAGE ON SCHEMA public TO secretary_app;\n"
                      "ALTER DEFAULT PRIVILEGES GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO secretary_app;\n"
                      "ALTER DEFAULT PRIVILEGES GRANT USAGE, SELECT ON SEQUENCES TO secretary_app;\n"
                      "CREATE SCHEMA secretary_evidence;\n"
                      "CREATE FUNCTION secretary_evidence.cluster_id() RETURNS text LANGUAGE SQL "
                      "SECURITY DEFINER SET search_path TO pg_catalog RETURN "
                      "(SELECT system_identifier::text FROM pg_catalog.pg_control_system());\n"
                      "REVOKE ALL ON FUNCTION secretary_evidence.cluster_id() FROM PUBLIC;\n"
                      "GRANT USAGE ON SCHEMA secretary_evidence TO secretary_app;\n"
                      "GRANT EXECUTE ON FUNCTION secretary_evidence.cluster_id() TO secretary_app;\n")
            address = f"127.0.0.1:{port}/{database}"
            env["MIGRATION_DATABASE_URL"] = f"postgresql+psycopg://qa_owner:{admin_password}@{address}"
            env["V1_TEST_DATABASE_URL"] = f"postgresql+psycopg://secretary_app:{app_password}@{address}"
            run(sys.executable, "-B", "-m", "alembic", "upgrade", "head")
            run(sys.executable, "-B", "-m", "alembic", "check")
            run(sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-p",
                "pytest_asyncio.plugin", "-q", *sys.argv[1:])
        finally:
            run(bins["pg_ctl"], "-D", data, "-m", "fast", "-w", "stop")


if __name__ == "__main__":
    main()
