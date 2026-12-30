"""Atualiza o catálogo a partir do selfh.st: python3 gerador/gerar.py

Só grava o que mudou. Sem resposta de um registro, mantém o que já sabia sobre a imagem.
"""
import json
import re
import shutil
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import compose
import registro

ROOT = Path(__file__).resolve().parent.parent
RAW = "https://raw.githubusercontent.com"
INDEX_URL = f"{RAW}/selfhst/icons/main/index-consolidated.json"
SOFTWARE_URL = f"{RAW}/selfhst/cdn/main/directory/software.json"
ICON_CDN = "https://cdn.jsdelivr.net/gh/selfhst/icons"
SCHEMA = 1
MAX_FAILURES = 3  # dias seguidos em que o registro diz que a imagem não existe
ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,80}")
WEB_PORTS = (80, 3000, 8080, 8000, 5000, 8081, 3001)
SERVICES = {
    "postgres": "PostgreSQL", "postgis": "PostgreSQL", "pgvector": "PostgreSQL", "mariadb": "MariaDB", "mysql": "MySQL",
    "mongo": "MongoDB", "redis": "Redis", "valkey": "Redis", "elasticsearch": "Elasticsearch", "opensearch": "OpenSearch",
    "meilisearch": "Meilisearch", "clickhouse": "ClickHouse", "rabbitmq": "RabbitMQ", "minio": "MinIO",
}


def fetch(url: str, etag: str = "") -> tuple[bytes | None, str]:
    """(conteúdo, etag). Conteúdo None quando não mudou."""
    headers = {"User-Agent": registro.AGENT, **({"If-None-Match": etag} if etag else {})}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
            return r.read(20_000_000), r.headers.get("ETag", "")
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return None, etag
        raise


def read(path: str, default):
    file = ROOT / path
    return json.loads(file.read_text(encoding="utf-8")) if file.exists() else default


def write(path: str, text: str) -> None:
    file = ROOT / path
    file.parent.mkdir(parents=True, exist_ok=True)
    if not file.exists() or file.read_text(encoding="utf-8") != text:
        file.write_text(text, encoding="utf-8")


def dump(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def yes(value) -> bool:
    return str(value).strip().lower() in ("y", "yes", "true", "1")


def installable(index: list, known: set[str], listed: set[str] = frozenset()) -> list[dict]:
    """Linhas do índice que são apps. Ele também traz ícones de marcas e aparelhos, que não se instalam.

    Sem a marca "Self-Hosted" (o índice deixou de trazê-la), vale o que já está no catálogo ou no
    software.json (`listed`): quem não estiver em nenhum dos dois fica de fora.
    """
    apps, seen = [], set()
    for row in index:
        if not isinstance(row, list) or len(row) < 8:
            continue
        app_id = str(row[1]).strip().lower()
        if not ID_RE.fullmatch(app_id) or app_id in seen or ("Self-Hosted" not in str(row[7]) and app_id not in known and app_id not in listed):
            continue
        seen.add(app_id)
        apps.append({
            "id": app_id, "name": str(row[0]),
            "formats": {"SVG": yes(row[2]), "PNG": yes(row[3]), "WebP": yes(row[4])},
            "variants": {"light": yes(row[5]), "dark": yes(row[6])},
        })
    return apps


def github_repos(software: list) -> dict[str, dict]:
    """Repositório e resumo de cada app do diretório. "R" é projeto parado: não vale procurar imagem."""
    found = {}
    for row in software:
        m = re.fullmatch(r"github\.com/([\w.-]+)/([\w.-]+?)/?", str(row[4]))
        found[str(row[2])] = {"repo": f"{m[1]}/{m[2]}" if m and row[16] != "R" else "", "summary": str(row[5]).strip()}
    return found


def pick_port(ports: list[int]) -> int | None:
    ports = [p for p in ports if p != 443] or ports
    return next((p for p in WEB_PORTS if p in ports), ports[0] if ports else None)


def needs(text: str) -> list[str]:
    """Bancos e outros serviços citados no compose do próprio projeto."""
    found = set()
    for image in re.findall(r"^\s*image:\s*[\"']?([^\s\"'#]+)", text, re.M):
        name = registro.split(image)[1].rsplit("/", 1)[-1]
        found |= {label for key, label in SERVICES.items() if key in name}
    return sorted(found)


def project_needs(repo: str, before: list[str]) -> list[str]:
    for name in ("docker-compose.yml", "compose.yml", "docker-compose.yaml", "compose.yaml"):
        try:
            return needs(fetch(f"{RAW}/{repo}/HEAD/{name}")[0].decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                return before
        except OSError:
            return before
    return []


def check_image(image: str, old: dict) -> dict:
    """Estado novo da imagem. `falhas` conta as vezes seguidas em que o registro disse que ela não existe."""
    try:
        current = registro.digest(image)
    except registro.Missing:
        return {**old, "falhas": min(old.get("falhas", 0) + 1, MAX_FAILURES)}
    except registro.Unavailable:
        return old
    new = {k: v for k, v in old.items() if k != "falhas"} | {"digest": current}
    if old.get("lido") != current or old.get("leitor") != registro.READER:
        try:
            new |= registro.config(image, current) | {"lido": current, "leitor": registro.READER}
        except (registro.Missing, registro.Unavailable):
            pass  # tenta de novo na próxima execução, porque `lido` ficou diferente de `digest`
    return new


def discover(app_id: str, repo: str, state: dict, automatic: dict) -> tuple[str, dict]:
    """Imagem oficial de um app novo. No ghcr.io só o dono do repositório publica com o nome dele."""
    image = f"ghcr.io/{repo.lower()}:latest"
    found = check_image(image, state.get(image, {}))
    if not found.get("digest") or not found.get("lido") or not found.get("portas"):
        return app_id, {}
    return app_id, {"image": image, "needs": project_needs(repo, automatic.get(app_id, {}).get("needs", [])), "state": found}


def entry(base: dict, source: dict, origin: str, state: dict, summary: str) -> dict:
    app = {**base, "origin": origin, "icon": icon_url(base)}
    if summary:
        app["summary"] = summary
    for key in ("description", "suggest", "defaults", "user", "screenshots", "needs", "networks", "labels"):
        if source.get(key) not in (None, [], {}, ""):
            app[key] = source[key]
    if not source.get("image") or state.get("falhas", 0) >= MAX_FAILURES:
        return app
    app |= {"image": source["image"]}
    if state.get("digest"):
        app["digest"] = state["digest"]
    if state.get("versao") and state.get("lido") == state.get("digest"):
        app["version"] = state["versao"]
    port = source.get("port") or pick_port(state.get("portas", []))
    if port:
        app["port"] = port
    if source.get("https_port"):
        app["https_port"] = source["https_port"]  # por IP, o app só abre nesta porta, com certificado próprio
    # Sem pasta conhecida o campo não existe: quem consome sabe que precisa perguntar.
    volumes = source.get("volumes", [v.rstrip("/") for v in state.get("pastas", []) if compose.valid_path(v.rstrip("/"))] or None)
    if volumes is not None:
        app["volumes"] = volumes
    if origin == "automatico":
        app["defaults"] = {"note": automatic_note(app)}
    return app


def automatic_note(app: dict) -> str:
    text = "Encontrado automaticamente na imagem oficial do projeto, sem teste de instalação."
    if app.get("needs"):
        text += f" Este app também precisa de {', '.join(app['needs'])}: siga a documentação dele."
    if "volumes" not in app:
        text += " A imagem não informa onde guarda os dados: confira a pasta na documentação, ou eles se perdem ao atualizar."
    return text


def icon_url(app: dict) -> str:
    kind = next((f for f in ("SVG", "PNG", "WebP") if app["formats"][f]), "SVG").lower()
    return f"{ICON_CDN}/{kind}/{app['id']}.{kind}"


def save_icon(app: dict, etags: dict) -> tuple[str, str]:
    """Copia o ícone para a pasta do app. Se não conseguir, vale o endereço do selfh.st."""
    kind = icon_url(app).rsplit(".", 1)[-1]
    file = ROOT / "apps" / app["id"] / f"icon.{kind}"
    try:
        content, etag = fetch(f"{RAW}/selfhst/icons/main/{kind}/{app['id']}.{kind}", etags.get(app["id"], "") if file.exists() else "")
        if content:
            file.parent.mkdir(parents=True, exist_ok=True)
            for old in file.parent.glob("icon.*"):
                old.unlink()
            file.write_bytes(content)
    except OSError:
        etag = etags.get(app["id"], "")
    if file.exists():
        app["icon"] = file.relative_to(ROOT).as_posix()
    return app["id"], etag


def report(apps: list[dict], state: dict) -> str:
    """`apps` são todos os do selfh.st; a Loja só recebe os que têm compose."""
    ready = [a for a in apps if a.get("compose")]
    gone = sorted(image for image, s in state.items() if s.get("falhas", 0) >= MAX_FAILURES)
    lines = [
        "# Situação do catálogo", "",
        "Gerado a cada verificação. O histórico deste arquivo no Git mostra o que mudou.", "",
        "| | Apps |", "|---|---|",
        f"| No selfh.st | {len(apps)} |", f"| Na Loja: imagem confirmada e compose pronto | {len(ready)} |",
        f"| Conferidos à mão | {sum(a['origin'] == 'curado' for a in ready)} |",
        f"| Imagem conferida no registro | {sum(a['origin'] == 'conferido' for a in ready)} |",
        f"| Encontrados automaticamente | {sum(a['origin'] == 'automatico' for a in ready)} |",
        f"| Fora: precisam de outros serviços | {sum(bool(a.get('needs')) for a in apps)} |",
        f"| Fora: sem imagem, porta ou confirmação do registro | {sum(not a.get('compose') and not a.get('needs') for a in apps)} |", "",
        "## Imagens que sumiram do registro", "",
        *([f"- `{image}`" for image in gone] or ["Nenhuma."]), "",
        "## Precisam de outros serviços", "",
        *([f"- **{a['name']}** (`{a['id']}`): {', '.join(a['needs'])}" for a in apps if a.get("needs")] or ["Nenhum."]),
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    curated, images = read("fontes/curados.json", {}), read("fontes/imagens.json", {})
    blocked = set(read("fontes/ignorados.json", []))
    state = read("estado/imagens.json", {})
    automatic = read("estado/automaticos.json", {})
    etags = read("estado/icones.json", {})
    previous = read("catalogo.json", {"apps": []})["apps"]
    previous_ready = [a for a in previous if a.get("compose")]

    listed = {str(row[2]).strip().lower() for row in json.loads(fetch(SOFTWARE_URL)[0]) if isinstance(row, list) and len(row) > 2}
    bases = installable(json.loads(fetch(INDEX_URL)[0]), set(curated) | set(images) | {a["id"] for a in previous}, listed)
    directory = github_repos(json.loads(fetch(SOFTWARE_URL)[0]))
    if len(bases) < max(500, len(previous) * 0.8):
        print(f"O selfh.st trouxe só {len(bases)} apps. Nada foi alterado.", file=sys.stderr)
        return 1

    known = {**images, **curated}
    with ThreadPoolExecutor(max_workers=24) as pool:
        wanted = sorted({a["image"] for a in known.values()})
        state |= {k: v for k, v in zip(wanted, pool.map(lambda i: check_image(i, state.get(i, {})), wanted)) if v}

        search = [(b["id"], directory[b["id"]]["repo"]) for b in bases
                  if b["id"] not in known and b["id"] not in blocked and directory.get(b["id"], {}).get("repo")]
        for app_id, found in pool.map(lambda s: discover(*s, state, automatic), search):
            if found:
                state[found["image"]] = found.pop("state")
                automatic[app_id] = found
            elif app_id in automatic:
                image = automatic[app_id]["image"]
                state[image] = check_image(image, state.get(image, {}))
        automatic = {k: v for k, v in automatic.items() if k not in known and k not in blocked}

        apps = []
        for base in bases:
            app_id = base["id"]
            origin = "curado" if app_id in curated else "conferido" if app_id in images else "automatico" if app_id in automatic else "sem-imagem"
            source = known.get(app_id) or automatic.get(app_id) or {}
            app = entry(base, source, origin, state.get(source.get("image", ""), {}), directory.get(app_id, {}).get("summary", ""))
            # Só vai para a Loja o que o registro confirmou e o que sobe sozinho.
            if app.get("digest") and app.get("port") and not app.get("needs"):
                app["compose"] = f"apps/{app_id}/docker-compose.yml"
            apps.append(app)

        ready = [a for a in apps if a.get("compose")]
        if len(ready) < len(previous_ready) * 0.8:
            print(f"Só {len(ready)} apps prontos, contra {len(previous_ready)} antes. Nada foi alterado.", file=sys.stderr)
            return 1
        for app in ready:
            write(app["compose"], compose.build(app))
        icons = dict(pool.map(lambda a: save_icon(a, etags), ready))

    keep = {a["id"] for a in ready}
    for folder in (ROOT / "apps").iterdir():
        if folder.is_dir() and folder.name not in keep:
            shutil.rmtree(folder)

    used = {a["image"] for a in known.values()} | {a["image"] for a in automatic.values()}
    write("estado/imagens.json", dump({k: v for k, v in state.items() if k in used}))
    write("estado/automaticos.json", dump(automatic))
    write("estado/icones.json", dump({k: v for k, v in icons.items() if v}))
    # Os sem `compose` ficam fora da Loja. Seguem aqui pelos ícones e porque o VerticeLab 4.0.0 recusa um
    # catálogo que encolheu pela metade. Uma linha por app: o diff do Git mostra só os que mudaram.
    rows = ",\n".join(json.dumps(a, ensure_ascii=False, sort_keys=True) for a in apps)
    write("catalogo.json", f'{{"schema": {SCHEMA}, "apps": [\n{rows}\n]}}\n')
    write("SITUACAO.md", report(apps, state))
    print(f"{len(apps)} apps, {len(ready)} com compose, {sum(a['origin'] == 'automatico' for a in apps)} encontrados automaticamente.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
