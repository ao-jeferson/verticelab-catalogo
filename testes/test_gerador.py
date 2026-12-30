"""python3 -m unittest discover testes"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "gerador"))
import compose  # noqa: E402
import gerar  # noqa: E402
import registro  # noqa: E402

BASE = {"id": "x", "name": "X", "formats": {"SVG": False, "PNG": True, "WebP": True}, "variants": {}}


class Registro(unittest.TestCase):
    def test_separa_registro_repositorio_e_tag(self):
        self.assertEqual(registro.split("redis:7"), ("docker.io", "library/redis", "7"))
        self.assertEqual(registro.split("vikunja/vikunja"), ("docker.io", "vikunja/vikunja", "latest"))
        self.assertEqual(registro.split("ghcr.io/a/b:v1"), ("ghcr.io", "a/b", "v1"))
        self.assertEqual(registro.split("a.b:5000/c/d:1@sha256:e"), ("a.b:5000", "c/d", "sha256:e"))

    def test_token_do_registro_nao_segue_no_redirecionamento(self):
        req = registro.urllib.request.Request("https://ghcr.io/v2/a", headers={"Authorization": "Bearer t"})
        new = registro._Redirect().redirect_request(req, None, 307, "", {}, "https://outro.exemplo/b")
        self.assertFalse(new.has_header("Authorization"))


class Estado(unittest.TestCase):
    def test_registro_fora_do_ar_mantem_o_que_sabia(self):
        with mock.patch.object(registro, "digest", side_effect=registro.Unavailable):
            self.assertEqual(gerar.check_image("a:1", {"digest": "d"}), {"digest": "d"})

    def test_imagem_so_sai_depois_de_tres_faltas_seguidas(self):
        state = {"digest": "d"}
        source = {"image": "a:1", "port": 80}
        with mock.patch.object(registro, "digest", side_effect=registro.Missing):
            for _ in range(2):
                state = gerar.check_image("a:1", state)
            self.assertIn("image", gerar.entry(BASE, source, "curado", state, ""))
            state = gerar.check_image("a:1", state)
            self.assertNotIn("image", gerar.entry(BASE, source, "curado", state, ""))
        with mock.patch.object(registro, "digest", return_value="d2"), mock.patch.object(registro, "config", return_value={}):
            self.assertNotIn("falhas", gerar.check_image("a:1", state))

    def test_sem_mudanca_nao_le_a_imagem_de_novo(self):
        with mock.patch.object(registro, "digest", return_value="d"), mock.patch.object(registro, "config") as config:
            gerar.check_image("a:1", {"digest": "d", "lido": "d", "leitor": registro.READER})
        config.assert_not_called()

    def test_versao_antiga_nao_aparece_com_digest_novo(self):
        app = gerar.entry(BASE, {"image": "a:1", "port": 80}, "curado", {"digest": "novo", "lido": "velho", "versao": "1"}, "")
        self.assertNotIn("version", app)


class Descoberta(unittest.TestCase):
    def test_porta_web_vem_antes(self):
        self.assertEqual(gerar.pick_port([443, 9000, 8080]), 8080)
        self.assertEqual(gerar.pick_port([443]), 443)
        self.assertIsNone(gerar.pick_port([]))

    def test_ve_os_servicos_que_o_projeto_usa(self):
        text = "services:\n  a:\n    image: ghcr.io/a/a\n  db:\n    image: 'postgres:16'\n  c:\n    image: docker.io/valkey/valkey:8 # cache\n"
        self.assertEqual(gerar.needs(text), ["PostgreSQL", "Redis"])

    def test_indice_deixa_marcas_de_fora(self):
        rows = [["App", "app", "Y", "Y", "Y", "N", "N", "Self-Hosted"], ["Marca", "marca", "Y", "Y", "Y", "N", "N", "Other"],
                ["Fuga", "../fuga", "Y", "Y", "Y", "N", "N", "Self-Hosted"]]
        self.assertEqual([a["id"] for a in gerar.installable(rows, set())], ["app"])
        self.assertEqual(len(gerar.installable(rows, {"marca"})), 2)

    def test_app_sem_svg_usa_png(self):
        self.assertTrue(gerar.icon_url(BASE).endswith("/png/x.png"))


class Compose(unittest.TestCase):
    def test_senha_endereco_e_pastas(self):
        text = compose.build({
            "id": "x", "name": "X", "image": "a/x:1", "port": 80, "volumes": ["/a/data", "/b/data"],
            "defaults": {"command": "serve --a", "env": [{"name": "S", "secret": True}, {"name": "U", "value": "{endereco}"}, {"name": "C", "value": "a$b"}]},
        })
        service = yaml.safe_load(text)["services"]["x"]
        self.assertEqual(service["environment"]["S"], "${S:?defina S}")
        self.assertEqual(service["environment"]["U"], "${APP_URL:-http://localhost:8080}")
        self.assertEqual(service["environment"]["C"], "a$$b")
        self.assertEqual(service["volumes"], ["/srv/stacks/x/a-data:/a/data", "/srv/stacks/x/b-data:/b/data"])
        self.assertEqual((service["ports"], service["command"]), (["8080:80"], ["serve", "--a"]))


    def test_app_que_por_ip_so_abre_em_https(self):
        text = compose.build({"id": "x", "name": "X", "image": "a/x:1", "port": 8080, "https_port": 8181, "volumes": []})
        self.assertEqual(yaml.safe_load(text)["services"]["x"]["ports"], ["8080:8181"])
        self.assertIn("https://IP-DO-SERVIDOR:8080", text)

    def test_avisa_quando_nao_sabe_a_pasta_de_dados(self):
        app = {"id": "x", "name": "X", "image": "a/x:1", "port": 80}
        self.assertIn("ATENÇÃO", compose.build(app))
        self.assertNotIn("ATENÇÃO", compose.build({**app, "volumes": []}))


class Publicado(unittest.TestCase):
    """O que está gravado no repositório."""

    def test_pastas_das_fontes_sao_validas(self):
        for name in ("curados", "imagens"):
            for app_id, app in json.loads((ROOT / f"fontes/{name}.json").read_text(encoding="utf-8")).items():
                self.assertTrue(all(compose.valid_path(v) for v in app.get("volumes", [])), app_id)

    def test_catalogo_e_composes_combinam(self):
        apps = json.loads((ROOT / "catalogo.json").read_text(encoding="utf-8"))["apps"]
        ready = {a["id"]: a for a in apps if a.get("compose")}
        self.assertTrue(all(a.get("digest") and not a.get("needs") for a in ready.values()))
        self.assertEqual({p.name for p in (ROOT / "apps").iterdir()}, set(ready))
        for app_id, app in ready.items():
            service = yaml.safe_load((ROOT / app["compose"]).read_text(encoding="utf-8"))["services"][app_id]
            self.assertEqual((service["image"], service["container_name"]), (app["image"], app_id))
            self.assertRegex(app["image"], r"^[a-z0-9.:/_-]+:[\w.-]+$")
            if not app["icon"].startswith("https://"):
                self.assertTrue((ROOT / app["icon"]).is_file(), app_id)


if __name__ == "__main__":
    unittest.main()


class Authelia(unittest.TestCase):
    def test_authelia_fixa_versao_e_publica_o_forward_auth(self):
        app = json.loads((ROOT / "fontes" / "curados.json").read_text(encoding="utf-8"))["authelia"]
        out = compose.build({**app, "id": "authelia", "name": "Authelia"})
        self.assertNotIn(":latest", out)
        self.assertIn("traefik.http.middlewares.authelia.forwardauth.address=http://authelia:9091/api/authz/forward-auth", out)
        y = yaml.safe_load(out)
        self.assertTrue(y["networks"]["proxy"]["external"])
        self.assertIn("proxy", y["services"]["authelia"]["networks"])
