"""mas share : sert un rapport anonyme à tes appareils, et rien d'autre.

    mas share rapport_2026-11-01_1430_anonyme [--port 3006] [--folder rapports]

Écoute sur 127.0.0.1 seulement : seul ce PC y accède ; tes autres appareils passent par un relais que tu
choisis (« tailscale serve », par exemple). Les pages servies sont une liste fermée, calculée au démarrage :
« / » et le rapport, puis, quand elles existent, sa page de détail, sa page paie et sa page croisée. Toute
autre adresse répond 404, même un fichier voisin : aucun chemin demandé n'est jamais converti en chemin de
fichier. Seule la version anonyme d'un rapport se partage : la version personnelle contient les vraies valeurs.
Chaque visite est notée dans <dossier>/partage.jsonl (heure, méthode, page, local ou tailscale, statut, durée).
"""
from __future__ import annotations

import ipaddress
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SUFFIXES = ("", "_detail", "_paie", "_croise")
TAILSCALE = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def pages(dossier: Path, rapport: str) -> dict[str, Path]:
    """Adresse -> fichier, pour un rapport anonyme : la page principale est obligatoire, les autres servies
    seulement si elles existent."""
    nom = rapport.removesuffix(".html")
    if Path(nom).name != nom or not nom:
        raise ValueError(f"« {rapport} » : donne le nom du rapport, sans dossier (le dossier, c'est --folder).")
    if not nom.endswith("_anonyme"):
        raise ValueError(f"« {rapport} » n'est pas un rapport anonyme : seule la version …_anonyme se partage.")
    principale = dossier / f"{nom}.html"
    if not principale.is_file():
        raise FileNotFoundError(f"Rapport introuvable : {principale}")
    table = {"/": principale}
    for suffixe in SUFFIXES:
        fichier = dossier / f"{nom}{suffixe}.html"
        if fichier.is_file():
            table[f"/{fichier.name}"] = fichier
    return table


def source(entetes) -> str:
    """« tailscale » quand le relais transmet l'adresse d'un appareil du tailnet, « local » sinon."""
    premiere = (entetes.get("X-Forwarded-For") or "").split(",")[0].strip()
    try:
        return "tailscale" if premiere and any(ipaddress.ip_address(premiere) in r for r in TAILSCALE) else "local"
    except ValueError:
        return "local"


def gestionnaire(table: dict[str, Path], journal: Path | None):
    class Pages(BaseHTTPRequestHandler):
        server_version = "partage-mas"
        sys_version = ""

        def _repondre(self, corps: bool) -> None:
            debut = time.perf_counter()
            chemin = self.path.split("?", 1)[0]
            if chemin == "/sante":
                statut, contenu, type_ = 200, b"ok", "text/plain; charset=utf-8"
            else:
                statut, contenu, type_ = 404, "Page inconnue.".encode(), "text/plain; charset=utf-8"
                if chemin in table:
                    try:                                    # retirée depuis le démarrage : 404, et la visite est notée
                        statut, contenu, type_ = 200, table[chemin].read_bytes(), "text/html; charset=utf-8"
                    except OSError:
                        pass
            self.send_response(statut)
            self.send_header("Content-Type", type_)
            self.send_header("Content-Length", str(len(contenu)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Robots-Tag", "noindex")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if corps:
                self.wfile.write(contenu)
            if chemin != "/sante":
                self._noter(chemin, statut, debut)

        def _noter(self, chemin: str, statut: int, debut: float) -> None:
            if journal is None:
                return
            ligne = {"t": round(time.time(), 3), "m": self.command, "p": chemin[:200], "src": source(self.headers),
                     "s": statut, "ms": round((time.perf_counter() - debut) * 1000)}
            try:
                journal.parent.mkdir(parents=True, exist_ok=True)
                with journal.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(ligne) + "\n")
            except OSError:
                pass

        def do_GET(self) -> None:
            self._repondre(True)

        def do_HEAD(self) -> None:
            self._repondre(False)

        def log_message(self, *_args) -> None:
            pass

    return Pages


def serveur(dossier: Path, rapport: str, port: int) -> tuple[ThreadingHTTPServer, dict[str, Path]]:
    """Le serveur prêt à tourner (port 0 : un port libre au hasard), et la liste des pages servies."""
    table = pages(dossier, rapport)
    return ThreadingHTTPServer(("127.0.0.1", port), gestionnaire(table, dossier / "partage.jsonl")), table
