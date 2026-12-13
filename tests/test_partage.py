"""mas share : une liste fermée de pages, rien d'autre ; seule la version anonyme se partage."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from mas.partage import pages, serveur, source

NOM = "rapport_2026-01-31_0900_anonyme"


def _rapport(dossier, *suffixes):
    for s in ("",) + suffixes:
        (dossier / f"{NOM}{s}.html").write_text(f"<p>page{s or ' principale'}</p>", encoding="utf-8")


def _get(port, chemin, entetes=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{chemin}", headers=entetes or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), dict(e.headers)


@pytest.fixture
def en_service(tmp_path):
    _rapport(tmp_path, "_detail", "_paie")
    (tmp_path / "config.yaml").write_text("secret", encoding="utf-8")
    (tmp_path / "rapport_2026-01-31_0900.html").write_text("version personnelle", encoding="utf-8")
    http, table = serveur(tmp_path, NOM, 0)
    fil = threading.Thread(target=http.serve_forever, daemon=True)
    fil.start()
    yield http.server_port, table, tmp_path
    http.shutdown()
    http.server_close()


def test_pages_servies_et_detail(en_service):
    port, table, _ = en_service
    assert set(table) == {"/", f"/{NOM}.html", f"/{NOM}_detail.html", f"/{NOM}_paie.html"}
    assert _get(port, "/")[1] == "<p>page principale</p>"
    statut, corps, entetes = _get(port, f"/{NOM}_detail.html?cat=loisirs")
    assert (statut, corps) == (200, "<p>page_detail</p>")
    assert entetes["Cache-Control"] == "no-store" and entetes["X-Robots-Tag"] == "noindex"
    assert entetes["Referrer-Policy"] == "no-referrer"
    assert _get(port, "/sante")[:2] == (200, "ok")


def test_rien_d_autre_n_est_servi(en_service):
    port, _, _ = en_service
    for chemin in ["/config.yaml", "/rapport_2026-01-31_0900.html", f"/{NOM}_croise.html",
                   f"/../{NOM}.html", f"/%2e%2e/config.yaml", "/partage.jsonl"]:
        assert _get(port, chemin)[0] == 404, chemin


def test_journal_des_visites(en_service):
    port, _, dossier = en_service
    _get(port, f"/{NOM}_paie.html", {"X-Forwarded-For": "100.101.102.103"})
    _get(port, "/inconnue")
    _get(port, "/sante")
    lignes = [json.loads(l) for l in (dossier / "partage.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(l["p"], l["src"], l["s"]) for l in lignes] == [
        (f"/{NOM}_paie.html", "tailscale", 200), ("/inconnue", "local", 404)]


def test_seul_un_rapport_anonyme_se_partage(tmp_path):
    _rapport(tmp_path)
    (tmp_path / "rapport_2026-01-31_0900.html").write_text("version personnelle", encoding="utf-8")
    with pytest.raises(ValueError, match="anonyme"):
        pages(tmp_path, "rapport_2026-01-31_0900")
    with pytest.raises(ValueError, match="sans dossier"):
        pages(tmp_path, f"../{NOM}")
    with pytest.raises(FileNotFoundError):
        pages(tmp_path, "rapport_2026-02-28_0900_anonyme")
    assert set(pages(tmp_path, f"{NOM}.html")) == {"/", f"/{NOM}.html"}


def test_source():
    assert source({"X-Forwarded-For": "100.64.0.1, 127.0.0.1"}) == "tailscale"
    assert source({"X-Forwarded-For": "192.168.1.10"}) == "local"
    assert source({"X-Forwarded-For": "pas une ip"}) == "local"
    assert source({}) == "local"
