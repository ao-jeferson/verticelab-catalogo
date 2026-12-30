"""Monta o docker-compose.yml de um app. Pastas em /srv/stacks/<app>, como o VerticeLab usa."""
import json
import re
from pathlib import PurePosixPath

STACKS_DIR = "/srv/stacks"
PATH_RE = re.compile(r"/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*")
FORBIDDEN = ("/proc", "/sys", "/dev", "/run", "/var/run")
BASE_ENV = (("TZ", "America/Sao_Paulo"), ("PUID", "1000"), ("PGID", "1000"))


def valid_path(path: str) -> bool:
    blocked = any(path == f or path.startswith(f + "/") for f in FORBIDDEN)
    return bool(PATH_RE.fullmatch(path)) and ".." not in path.split("/") and not blocked


def mounts(app_id: str, paths: list[str]) -> dict[str, str]:
    """{pasta no container: pasta no servidor}. Mesma regra de app/app_data.py no VerticeLab."""
    result: dict[str, str] = {}
    names = [PurePosixPath(p).name.lstrip(".") for p in paths]
    for path, name in zip(paths, names):
        host = f"{STACKS_DIR}/{app_id}/{name}"
        if names.count(name) > 1 or host in result.values():
            host = f"{STACKS_DIR}/{app_id}/{path.strip('/').replace('/', '-')}"
        result[path] = host
    return result


def host_port(port: int) -> int:
    return port if port >= 1024 else 8080


def _quoted(text: str) -> str:
    return json.dumps(text.replace("$", "$$"), ensure_ascii=False)


def _env_value(env: dict, port: int) -> str:
    if env.get("secret"):
        return f'"${{{env["name"]}:?defina {env["name"]}}}"'
    value = _quoted(str(env.get("value") or ""))
    return value.replace("{endereco}", f"${{APP_URL:-http://localhost:{port}}}").replace("{host}", f"${{APP_HOST:-localhost:{port}}}")


def build(app: dict) -> str:
    app_id, defaults = app["id"], app.get("defaults") or {}
    port = host_port(app["port"])
    out = [f"# {app['name']}: gerado por verticelab-catalogo. Não edite aqui: a próxima verificação sobrescreve."]
    if app.get("version"):
        out.append(f"# Versão atual da imagem: {app['version']}")
    if app.get("user"):
        out.append(f"# As pastas precisam pertencer a {app['user']}: sudo chown -R {app['user']} {STACKS_DIR}/{app_id}")
    if app.get("https_port"):
        out.append(f"# Abra por https://IP-DO-SERVIDOR:{port}. O certificado é do próprio app, e o navegador avisa.")
    if "volumes" not in app:
        out.append("# ATENÇÃO: não se sabe onde este app guarda dados. Confira na documentação e ligue a pasta, ou eles se perdem ao atualizar.")
    out += ["services:", f"  {app_id}:", f"    image: {app['image']}", f"    container_name: {app_id}", "    restart: unless-stopped"]
    out.append("    environment:")
    out += [f"      {name}: {_quoted(value)}" for name, value in BASE_ENV]
    out += [f"      {e['name']}: {_env_value(e, port)}" for e in defaults.get("env") or []]
    if app.get("volumes"):
        out.append("    volumes:")
        out += [f"      - {host}:{path}" for path, host in mounts(app_id, app["volumes"]).items()]
    if defaults.get("command"):
        out.append(f"    command: [{', '.join(_quoted(a) for a in defaults['command'].split())}]")
    if app.get("labels"):
        out.append("    labels:")
        out += [f"      - {_quoted(label)}" for label in app["labels"]]
    if app.get("networks"):
        out.append("    networks:")
        out += [f"      - {net}" for net in app["networks"]]
    out += ["    ports:", f'      - "{port}:{app.get("https_port", app["port"])}"']
    if app.get("networks"):
        # Redes externas precisam existir antes da stack; a proxy é a do Traefik.
        out += ["networks:"] + [f"  {net}:\n    external: true" for net in app["networks"]]
    return "\n".join(out) + "\n"
