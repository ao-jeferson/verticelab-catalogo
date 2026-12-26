"""Consulta registros de imagens (Docker Hub, ghcr.io, quay.io e outros) sem baixar a imagem."""
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request

INDEX = ("application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json")
MANIFEST = ("application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json")
AGENT = "verticelab-catalogo"
READER = 2  # aumente quando config() passar a ler algo diferente: as imagens são lidas de novo
# lscr.io só redireciona para o ghcr.io, onde o LinuxServer publica.
MIRRORS = {"docker.io": "registry-1.docker.io", "lscr.io": "ghcr.io"}


class Missing(Exception):
    """O registro respondeu que a imagem não existe ou não é pública."""


class Unavailable(Exception):
    """Não deu para saber: rede, limite de consultas ou erro do registro."""


class _Redirect(urllib.request.HTTPRedirectHandler):
    """O armazenamento por trás do registro recusa o token do registro: ele não segue no redirecionamento."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new:
            new.remove_header("Authorization")
        return new


_opener = urllib.request.build_opener(_Redirect)
_tokens: dict[tuple[str, str], str] = {}
_limited: set[str] = set()  # registros que já recusaram por excesso de consultas nesta execução
_lock = threading.Lock()


def split(image: str) -> tuple[str, str, str]:
    """docker.io/library/redis:7 -> (registro, repositório, tag)."""
    name, _, digest = image.partition("@")
    head, _, last = name.rpartition("/")
    last, _, tag = last.partition(":")
    repo = f"{head}/{last}" if head else last
    first, _, rest = repo.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        host, repo = first, rest
    else:
        host = "docker.io"
    if host == "docker.io" and "/" not in repo:
        repo = f"library/{repo}"
    return host, repo, digest or tag or "latest"


def _token(challenge: str, repo: str) -> str:
    parts = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
    if not parts.get("realm", "").startswith("https://"):
        raise Unavailable("autenticação desconhecida")
    query = urllib.parse.urlencode({"service": parts.get("service", ""), "scope": f"repository:{repo}:pull"})
    with _open(urllib.request.Request(f"{parts['realm']}?{query}", headers={"User-Agent": AGENT})) as r:
        data = json.load(r)
    return data.get("token") or data.get("access_token") or ""


def _open(req: urllib.request.Request):
    return _opener.open(req, timeout=20)


def _request(host: str, repo: str, path: str, method: str = "GET", accept: tuple = ()):
    if host in _limited and method == "GET":
        raise Unavailable("limite de consultas")
    url = f"https://{MIRRORS.get(host, host)}/v2/{repo}/{path}"
    for attempt in range(2):
        headers = {"User-Agent": AGENT, "Accept": ", ".join(accept) or "*/*"}
        if token := _tokens.get((host, repo)):
            headers["Authorization"] = f"Bearer {token}"
        try:
            with _open(urllib.request.Request(url, headers=headers, method=method)) as r:
                return r.headers, r.read(4_000_000)
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and attempt == 0:
                try:
                    _tokens[(host, repo)] = _token(exc.headers.get("WWW-Authenticate", ""), repo)
                except urllib.error.HTTPError as denied:
                    if denied.code in (401, 403, 404):  # o ghcr.io nega o token de repositório que não existe
                        raise Missing(repo) from None
                    raise Unavailable(f"HTTP {denied.code}") from None
                except (OSError, ValueError) as error:
                    raise Unavailable(str(error)) from None
                continue
            if exc.code in (401, 403, 404):
                raise Missing(repo) from None
            if exc.code == 429:
                with _lock:
                    _limited.add(host)
            raise Unavailable(f"HTTP {exc.code}") from None
        except (OSError, ValueError) as error:
            raise Unavailable(str(error)) from None
    raise Unavailable("sem resposta")


def digest(image: str) -> str:
    """Identificador do conteúdo atual da tag. HEAD não conta no limite de downloads do Docker Hub."""
    host, repo, tag = split(image)
    headers, _ = _request(host, repo, f"manifests/{tag}", "HEAD", INDEX + MANIFEST)
    found = headers.get("Docker-Content-Digest", "")
    if not found:
        raise Unavailable("sem digest")
    return found


def config(image: str, ref: str) -> dict:
    """Versão, portas, pastas e usuário declarados na imagem de digest `ref`."""
    host, repo, _ = split(image)
    try:
        manifest = json.loads(_request(host, repo, f"manifests/{ref}", accept=INDEX + MANIFEST)[1])
        if "manifests" in manifest:
            options = [m for m in manifest["manifests"] if (m.get("platform") or {}).get("os") == "linux"]
            chosen = next((m for m in options if m["platform"].get("architecture") == "amd64"), options[0] if options else None)
            if not chosen:
                raise Unavailable("sem versão para Linux")
            manifest = json.loads(_request(host, repo, f"manifests/{chosen['digest']}", accept=MANIFEST)[1])
        cfg = json.loads(_request(host, repo, f"blobs/{manifest['config']['digest']}")[1]).get("config") or {}
    except (KeyError, ValueError, AttributeError):
        raise Unavailable("resposta inesperada") from None
    labels = cfg.get("Labels") or {}
    version = str(labels.get("org.opencontainers.image.version") or "").strip()
    # O Ubuntu deixa a versão dele nas imagens que partem dele, e alguns projetos usam o commit.
    if labels.get("org.opencontainers.image.ref.name") == "ubuntu" or re.fullmatch(r"[0-9a-f]{40}", version):
        version = ""
    return {
        "versao": version if re.fullmatch(r"[\w.+-]{1,60}", version) and re.search(r"\d", version) else "",
        "portas": sorted(int(p.split("/")[0]) for p in cfg.get("ExposedPorts") or {} if re.fullmatch(r"\d+(/tcp)?", p)),
        "pastas": sorted((cfg.get("Volumes") or {})),
        "usuario": str(cfg.get("User") or ""),
    }
