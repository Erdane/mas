"""Interface en ligne de commande : `mas --help`."""

from __future__ import annotations

import atexit
import logging
import time
from datetime import datetime
from pathlib import Path

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.logging import RichHandler
from rich.markdown import Markdown
from rich.table import Table

from .config import charger_config

app = typer.Typer(help="Anonymise des PDF en local puis les fait analyser par des agents LLM.",
                  no_args_is_help=True)
console = Console()
OptionConfig = typer.Option(None, "--config", "-c", help="Chemin de config.yaml")


@app.callback()
def _avant_chaque_commande() -> None:
    # Clés d'API (ANTHROPIC_API_KEY…) lues dans le .env du dossier courant, comme config.yaml ;
    # une variable déjà définie dans le terminal reste prioritaire.
    load_dotenv(Path(".env"), override=False)


class UneFoisParMessage(logging.Filter):
    """Laisse passer chaque message une seule fois par exécution et compte les répétitions."""

    def __init__(self) -> None:
        super().__init__()
        self.vus: dict[tuple[str, int, str], int] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        cle = (record.name, record.levelno, record.getMessage())
        self.vus[cle] = self.vus.get(cle, 0) + 1
        return self.vus[cle] == 1

    def repetitions(self) -> list[tuple[str, int]]:
        """(message, nombre de fois où il a été masqué) pour chaque message répété."""
        return [(message, n - 1) for (_, _, message), n in self.vus.items() if n > 1]


def _resume_repetitions(filtre: UneFoisParMessage) -> None:
    repetitions = filtre.repetitions()
    if not repetitions:
        return
    total = sum(n for _, n in repetitions)
    console.print(f"[dim]{total} message(s) répété(s) masqué(s), affichés une seule fois :[/dim]")
    for message, n in repetitions:
        console.print(f"[dim]  ×{n}  {message[:110]}[/dim]", highlight=False)


def _logs(verbeux: bool, progression: bool = False) -> None:
    filtre = UneFoisParMessage()
    gestionnaire = RichHandler(console=console, show_path=False)
    gestionnaire.addFilter(filtre)
    logging.basicConfig(
        level=logging.INFO if verbeux else logging.WARNING,
        format="%(message)s", handlers=[gestionnaire],
    )
    logging.getLogger("mas").setLevel(logging.INFO)
    # Avancement page par page de l'analyse : seulement pour `analyser` (trop bavard pendant GEPA)
    logging.getLogger("mas.progression").setLevel(logging.INFO if progression else logging.WARNING)
    # « Loaded recognizer… », « Created NLP engine… » : détail interne de Presidio, sans intérêt ici
    logging.getLogger("presidio-analyzer").setLevel(logging.WARNING)
    atexit.register(_resume_repetitions, filtre)


def _resume_analyse(conso, duree_anonymisation: float, duree_analyse: float, reponses_cache: int) -> None:
    from .suivi import duree_lisible, montant_lisible, nombre_lisible

    table = Table(title="Résumé du traitement", show_header=False, title_justify="left")
    table.add_column(style="bold")
    table.add_column()
    table.add_row("Anonymisation (sur ton PC)", duree_lisible(duree_anonymisation))
    table.add_row("Analyse par l'IA", duree_lisible(duree_analyse))
    for c in conso:
        table.add_row("Appels à l'IA", f"{c.appels} ({c.modele})")
        table.add_row("Tokens", f"{nombre_lisible(c.tokens_entree)} en entrée · "
                                f"{nombre_lisible(c.tokens_sortie)} en sortie")
        table.add_row("Coût estimé", montant_lisible(c.cout_usd) if c.cout_usd is not None
                      else "tarif inconnu pour ce modèle")
    if not conso:
        table.add_row("Appels à l'IA", "aucun appel facturé")
    if reponses_cache:
        table.add_row("Réponses du cache", f"{reponses_cache} (déjà calculées, non facturées)")
    console.print(table)
    console.print("[dim]Coût estimé d'après les tarifs publics du fournisseur ; sa console fait foi.[/dim]")


def _resume_sans_ia(duree_anonymisation: float, duree_analyse: float) -> None:
    from .suivi import duree_lisible

    table = Table(title="Résumé du traitement", show_header=False, title_justify="left")
    table.add_column(style="bold")
    table.add_column()
    table.add_row("Anonymisation (sur ton PC)", duree_lisible(duree_anonymisation))
    table.add_row("Analyse sans IA (sur ton PC)", duree_lisible(duree_analyse))
    table.add_row("Appels à l'IA", "aucun")
    console.print(table)


def chemin_rapport(dossier: Path = Path("rapports"), sans_ia: bool = False, quand: datetime | None = None) -> Path:
    """rapports/rapport_2026-11-01_1430.md : un rapport par analyse, jamais écrasé (les secondes
    départagent deux analyses lancées dans la même minute)."""
    quand = quand or datetime.now()
    suffixe = "_no-ai" if sans_ia else ""
    chemin = dossier / f"rapport_{quand:%Y-%m-%d_%H%M}{suffixe}.md"
    return dossier / f"rapport_{quand:%Y-%m-%d_%H%M%S}{suffixe}.md" if chemin.exists() else chemin


def ouvrir_dans_le_navigateur(page: Path) -> None:
    """Ouvre la page dans le navigateur par défaut, côté Windows sous WSL. Un échec ne gêne pas :
    le chemin du rapport est déjà affiché."""
    import shutil
    import subprocess
    import webbrowser

    try:
        if shutil.which("wslpath") and shutil.which("explorer.exe"):
            chemin = subprocess.run(["wslpath", "-w", str(page.resolve())], capture_output=True, text=True,
                                    check=True).stdout.strip()
            subprocess.run(["explorer.exe", chemin], capture_output=True)  # répond 1 même quand tout va bien
        else:
            webbrowser.open(page.resolve().as_uri())
    except (OSError, subprocess.SubprocessError) as e:
        console.print(f"[yellow]Ouverture automatique impossible ({e}) : ouvre {page} à la main.[/yellow]")


def _pages_paie(config, coffre, budget_json: Path | None, rafraichir_prix: bool | None = None,
                dossier: Path = Path("rapports")) -> dict | None:
    """Tes fiches de paie, s'il y en a (paie.dossier, paie.classeur) : leur page, et celle qui les croise avec le
    budget. Une fuite dans un bulletin bloque ces pages-là, pas le rapport de budget."""
    from .paie.anonymisation import FuiteDansUnBulletin
    from .paie.chargement import a_des_bulletins
    from .paie.sortie import ecrire_pages as ecrire_pages_paie

    if not a_des_bulletins(config):
        return None
    try:
        with console.status("Fiches de paie : anonymisation et lecture…") as statut:
            res = ecrire_pages_paie(config, coffre, budget_json, dossier, rafraichir_prix,
                                    lambda i, n, nom: statut.update(f"Fiches de paie : {i + 1}/{n}, anonymisation et lecture…"))
    except FuiteDansUnBulletin as e:
        console.print(f"[red]{e}[/red]")
        return None
    if res is None:
        console.print("[yellow]Aucun bulletin lisible dans le dossier des fiches de paie.[/yellow]")
        return None
    d = res["analyse"]["donnees"]
    console.print(f"Fiches de paie : {len(d.bulletins)} mois ({len(d.pdfs)} PDF, {len(d.classeur)} du classeur), "
                  f"{d.remplacements} données personnelles masquées avant lecture.")
    if d.pdf_ignores:
        console.print(f"{len(d.pdf_ignores)} PDF ne sont pas des bulletins lisibles : laissés de côté.")
    for nom, page in res["pages"].items():
        if nom in ("paie", "croise"):
            console.print(f"  {'Tes fiches de paie' if nom == 'paie' else 'Salaire et budget'} : [bold]{page}[/bold]")
    return res


def _ecrire_rapport(sortie: Path, resultat, traitement: dict, orchestrateur) -> Path:
    """Écrit les versions personnelle et anonyme (Markdown, HTML), affiche le rapport. Renvoie la page HTML."""
    from .page import donnees_rapport, ecrire_pages

    sortie_anonyme = sortie.with_name(sortie.stem + "_anonyme.md")
    sortie.parent.mkdir(parents=True, exist_ok=True)
    sortie.write_text(resultat.rapport, encoding="utf-8")
    sortie_anonyme.write_text(resultat.rapport_anonyme, encoding="utf-8")
    alertes = list(resultat.analyse.alertes_extraction)
    donnees = donnees_rapport(resultat.budget, resultat.analyse.classements, resultat.commentaire,
                              alertes, traitement, lectures=resultat.lectures,
                              operations=resultat.analyse.transactions, livrets=resultat.get("livrets"))
    html, html_anonyme, chemin_json = ecrire_pages(sortie, donnees, orchestrateur.coffre.valeurs)
    _pages_paie(orchestrateur.config, orchestrateur.coffre, chemin_json)
    for message in donnees["controles"]:
        console.print(f"[yellow]⚠ {message}[/yellow]")
    if len(alertes) > len(donnees["controles"]):
        console.print(f"[yellow]{len(alertes) - len(donnees['controles'])} page(s) avec des "
                      "incohérences d'extraction non résolues : vérifie le rapport.[/yellow]")
    console.print(Markdown(resultat.rapport))
    console.print(f"\nRapport écrit dans [bold]{sortie}[/bold] et [bold]{html}[/bold] "
                  f"(version anonyme : {sortie_anonyme}, {html_anonyme})\n")
    return html


def _config_personnelle(chemin: Path | None):
    """Sans config.yaml, mas ne connaît ni ton identité ni ton modèle : on s'arrête plutôt que de
    traiter tes relevés avec des réglages par défaut."""
    if chemin is None and not Path("config.yaml").exists():
        console.print("[red]Pas de config.yaml dans ce dossier.[/red] Lance [bold]mas init[/bold] ici "
                      "(ou indique ta configuration avec -c chemin/config.yaml).")
        raise typer.Exit(1)
    return charger_config(chemin)


def _modele_exemple(nom: str) -> Path | None:
    """Fichier d'exemple : dans le dossier courant, sinon celui livré avec mas."""
    paquet = Path(__file__).resolve().parent
    for chemin in (Path(nom), paquet / "exemples" / nom, paquet.parents[1] / nom):
        if chemin.is_file():
            return chemin
    return None


def _resume(docs, sans_ia: bool = False) -> None:
    """Pour chaque relevé : comment il est lu (directement, ou par l'IA et pourquoi) et le contrôle au centime."""
    from rich.text import Text

    from .orchestrateur import Orchestrateur

    lectures = Orchestrateur.lectures(docs, sans_ia)
    table = Table(title="Tes relevés")
    table.add_column("Document")
    table.add_column("Pages", justify="right")
    table.add_column("Lecture")
    table.add_column("Contrôle")
    table.add_column("Anonymisés", justify="right")
    for d, l in zip(docs, lectures):
        couleur = "green" if l["ok"] else "red" if l["ok"] is False else "yellow"
        table.add_row(d.nom, str(l["pages"]), Text(l["lecture"]), Text(l["controle"], style=couleur),
                      str(d.nb_remplacements))
    console.print(table)
    if any(not l["directe"] for l in lectures):
        constat = ("ces relevés sont écartés : sans l'IA, ils ne comptent pas dans le rapport." if sans_ia else
                   "ces relevés seront lus par l'IA (payant, et non vérifiable au centime).")
        console.print(f"[yellow]Mise en page non reconnue : {constat}[/yellow] Pour qu'ils soient lus directement "
                      "la prochaine fois : [bold]mas structure[/bold], puis « Ta banque n'est pas reconnue ? » "
                      "dans le README.")


@app.command()
def init(config: Path = typer.Option(Path("config.yaml"), "--config", "-c", help="config.yaml à créer")):
    """Prépare le dossier : config.yaml et .env (sans écraser), releves/, rapports/, modèle spaCy."""
    import os
    import shutil
    import subprocess
    import sys

    for cible, nom in ((config, "config.example.yaml"), (Path(".env"), ".env.example")):
        if cible.exists():
            console.print(f"[dim]{cible} existe déjà : je n'y touche pas.[/dim]")
            continue
        modele = _modele_exemple(nom)
        if modele is None:
            console.print(f"[yellow]{nom} introuvable : crée {cible} à la main.[/yellow]")
            continue
        shutil.copyfile(modele, cible)
        try:
            os.chmod(cible, 0o600)          # ton identité et tes clés : lisibles par toi seul
        except OSError:
            pass
        console.print(f"[green]{cible} créé[/green] à partir de {nom}")
    for dossier in ("releves", "rapports"):
        Path(dossier).mkdir(exist_ok=True)
    console.print("Dossiers [bold]releves/[/bold] (tes PDF) et [bold]rapports/[/bold] prêts ; git les ignore.")

    import spacy.util

    modele_spacy = charger_config(config if config.exists() else None).anonymisation.modele_spacy
    if spacy.util.is_package(modele_spacy):
        console.print(f"Modèle spaCy {modele_spacy} : déjà installé.")
    elif subprocess.run([sys.executable, "-m", "spacy", "download", modele_spacy]).returncode != 0:
        console.print(f"[yellow]Téléchargement de {modele_spacy} impossible : réessaie avec "
                      f"python -m spacy download {modele_spacy}[/yellow]")
    console.print(
        "\n[bold]Il te reste :[/bold]\n"
        f"  1. {config} : renseigne « identite » (noms, adresse, IBAN…) et choisis le modèle dans « llm » ;\n"
        "  2. .env : colle ta clé d'API ;\n"
        "  3. dépose tes relevés PDF dans releves/, puis lance : mas analyser releves/"
    )


@app.command("check-repo")
def check_repo(
    indexes: bool = typer.Option(False, "--staged", help="Seulement les fichiers prêts à être commités"),
    config: Path = OptionConfig,
):
    """Vérifie qu'aucun fichier personnel ni aucune de tes données ne partirait sur GitHub."""
    import subprocess

    from .depot import verifier

    try:
        problemes, avertissements = verifier(Path.cwd(), charger_config(config), indexes)
    except (subprocess.CalledProcessError, FileNotFoundError):
        console.print("[red]Ce dossier n'est pas un dépôt git (ou git est absent).[/red]")
        raise typer.Exit(2)
    for a in avertissements:
        console.print(f"[yellow]{a}[/yellow]")
    if not problemes:
        console.print("[green]Rien de personnel dans les fichiers que git publierait.[/green]")
        return
    table = Table(title="À retirer avant de publier (les valeurs ne sont pas affichées)")
    table.add_column("Fichier")
    table.add_column("Ligne", justify="right")
    table.add_column("Ce qui a été trouvé")
    for p in problemes:
        table.add_row(p.fichier, str(p.ligne or "—"), p.motif)
    console.print(table)
    console.print("[red]Corrige ces fichiers, ou retire-les avec git rm --cached, avant de commiter.[/red]")
    raise typer.Exit(1)


@app.command()
def anonymiser(
    entree: Path = typer.Argument(..., help="PDF, ZIP de PDF ou dossier"),
    sortie: Path = typer.Option(Path("sortie_anonyme"), help="Dossier des textes anonymisés"),
    config: Path = OptionConfig,
):
    """Anonymise uniquement (rien n'est envoyé). Permet de relire avant l'analyse."""
    cfg = _config_personnelle(config)
    from .orchestrateur import FuiteBloquante, Orchestrateur

    _logs(False)
    try:
        docs = Orchestrateur(cfg).charger_documents(entree)
    except FuiteBloquante as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1)
    sortie.mkdir(parents=True, exist_ok=True)
    for d in docs:
        (sortie / f"{Path(d.nom).stem}.txt").write_text(
            "\n\n--- page ---\n\n".join(d.pages), encoding="utf-8"
        )
    _resume(docs)
    console.print(f"Textes anonymisés écrits dans [bold]{sortie}[/bold]. Relis-les avant d'analyser.")


@app.command()
def analyser(
    entree: Path = typer.Argument(..., help="PDF, ZIP de PDF ou dossier"),
    sortie: Path | None = typer.Option(None, help="Rapport final, avec les vrais noms (par défaut : "
                                                  "rapports/rapport_<date>_<heure>.md, jamais écrasé)"),
    oui: bool = typer.Option(False, "--oui", "-y", help="Ne pas demander confirmation avant l'envoi"),
    sans_ia: bool = typer.Option(False, "--no-ai", help="Tout calculer sur ton PC : rien n'est envoyé, "
                                                        "catégories par mots-clés"),
    ouvrir: bool = typer.Option(True, "--open/--no-open", help="Ouvrir le rapport HTML à la fin"),
    config: Path = OptionConfig,
):
    """Anonymise, vérifie, puis fait analyser par les agents LLM (ou sans IA, avec --no-ai)."""
    cfg = _config_personnelle(config)
    from .orchestrateur import FuiteBloquante, Orchestrateur

    _logs(True, progression=True)
    if sans_ia:
        cfg.verification.llm_local.actif = False
    orchestrateur = Orchestrateur(cfg)
    debut = time.perf_counter()
    try:
        docs = orchestrateur.charger_documents(entree)
    except FuiteBloquante as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1)
    duree_anonymisation = time.perf_counter() - debut
    _resume(docs, sans_ia)
    sortie = sortie or chemin_rapport(sans_ia=sans_ia)

    if sans_ia:
        if not any(d.operations is not None for d in docs):
            console.print("[red]Aucun relevé lu directement : sans l'IA, il n'y a rien à analyser.[/red]")
            raise typer.Exit(1)
        console.print("\n[bold]Analyse sans IA[/bold] : rien ne quitte ton ordinateur.")
        debut = time.perf_counter()
        resultat = orchestrateur.analyser_sans_ia(docs)
        duree_analyse = time.perf_counter() - debut
        traitement = {"sans_ia": True, "duree_anonymisation": round(duree_anonymisation, 1),
                      "duree_analyse": round(duree_analyse, 1)}
        html = _ecrire_rapport(sortie, resultat, traitement, orchestrateur)
        _resume_sans_ia(duree_anonymisation, duree_analyse)
        if ouvrir:
            ouvrir_dans_le_navigateur(html)
        return

    # Ce qui part réellement : des relevés lus directement, seulement les libellés et les montants des
    # opérations (catégorisation, synthèse) ; des autres, les pages entières, que l'IA devra lire.
    lus = [d for d in docs if d.operations is not None]
    a_lire = [d for d in docs if d.operations is None]
    envoi = []
    if lus:
        envoi.append(f"les libellés et montants pseudonymisés de {sum(len(d.operations) for d in lus)} "
                     "opération(s) lues directement")
    if a_lire:
        envoi.append(f"{sum(len(d.pages) for d in a_lire)} page(s) pseudonymisée(s), que l'IA lira")
    if a_lire and a_lire[0].pages:
        extrait = a_lire[0].pages[0][:800]
    else:
        extrait = "\n".join(f"{o.date}  {o.libelle}  {o.montant:.2f}" for d in lus for o in d.operations[:8])[:800]
    console.print("[dim]Extrait de ce qui sera envoyé :[/dim]")
    console.print(extrait, highlight=False, markup=False)
    if not oui and not typer.confirm(f"\nEnvoyer à {cfg.llm.modele} : {' et '.join(envoi)} ?"):
        raise typer.Exit(0)

    import dspy
    from dspy.utils.exceptions import LMError

    from .suivi import consommation, journaliser

    console.print(f"\n[bold]Analyse en cours[/bold] ({cfg.llm.modele}) : chaque étape s'affiche ci-dessous.")
    debut = time.perf_counter()
    # Ne compte que les appels réellement facturés (pas les réponses servies par le cache DSPy)
    with dspy.track_usage() as compteur:
        try:
            resultat = orchestrateur.analyser(docs)
        except LMError as e:
            console.print(f"[red]L'appel à l'IA a échoué : {e}[/red]\n"
                          "Vérifie la clé dans .env, le crédit de ton compte et le nom du modèle "
                          "dans config.yaml.")
            raise typer.Exit(1)
    duree_analyse = time.perf_counter() - debut
    conso = consommation(compteur.usage_data)
    journaliser(conso)
    appels_factures = sum(c.appels for c in conso)
    # L'historique du LM garde aussi les réponses servies par le cache : la différence les compte
    reponses_cache = max(0, len(getattr(orchestrateur.lm, "history", [])) - appels_factures)
    couts = [c.cout_usd for c in conso]
    traitement = {
        "modele": cfg.llm.modele,
        "duree_anonymisation": round(duree_anonymisation, 1),
        "duree_analyse": round(duree_analyse, 1),
        "appels": appels_factures,
        "reponses_cache": reponses_cache,
        "tokens_entree": sum(c.tokens_entree for c in conso),
        "tokens_sortie": sum(c.tokens_sortie for c in conso),
        "cout_usd": None if None in couts else sum(couts),     # None : tarif inconnu d'un modèle
    }
    html = _ecrire_rapport(sortie, resultat, traitement, orchestrateur)
    _resume_analyse(conso, duree_anonymisation, duree_analyse, reponses_cache)
    if ouvrir:
        ouvrir_dans_le_navigateur(html)


@app.command()
def exporter(
    rapport: Path = typer.Argument(..., help="Rapport à reconvertir (ex. rapport.md)"),
    config: Path = OptionConfig,
):
    """Régénère les pages HTML d'un rapport existant (sans rappeler l'IA)."""
    import json

    base = rapport.with_name(rapport.stem.removesuffix("_anonyme") + rapport.suffix)
    donnees_json = base.with_suffix(".json")
    if donnees_json.exists():
        from .anonymisation import Coffre
        from .page import ecrire_pages

        donnees = json.loads(donnees_json.read_text(encoding="utf-8"))
        valeurs = Coffre(charger_config(config).coffre.chemin).valeurs
        html, html_anonyme, _ = ecrire_pages(base, donnees, valeurs, ecrire_donnees=False)
        from .paie.sortie import relier

        relier(base)                 # le menu vers les pages des fiches de paie, si elles existent
        console.print(f"Pages régénérées : [bold]{html}[/bold] et [bold]{html_anonyme}[/bold]")
        return

    # Rapport produit avant la page interactive : pas de données, on met en page le Markdown
    from .export import ecrire_html

    if not rapport.exists():
        console.print(f"[red]Fichier introuvable : {rapport}[/red]")
        raise typer.Exit(1)
    html = ecrire_html(rapport, rapport.read_text(encoding="utf-8"), anonyme="_anonyme" in rapport.stem)
    console.print(f"HTML écrit dans [bold]{html}[/bold] (mise en page simple : pas de {donnees_json.name})")


@app.command()
def payslips(
    budget: Path | None = typer.Option(None, "--budget", help="Le rapport de budget à croiser (rapport_X.json) ; par "
                                       "défaut, le plus récent de rapports/"),
    alone: bool = typer.Option(False, "--alone", help="La page des bulletins seule, sans la croiser avec un budget"),
    refresh_prices: bool = typer.Option(False, "--refresh-prices", help="Retélécharger l'indice des prix de l'INSEE"),
    ouvrir: bool = typer.Option(True, "--open/--no-open", help="Ouvrir la page à la fin"),
    config: Path = OptionConfig,
):
    """Tes fiches de paie (dossier paie.dossier, classeur paie.classeur), anonymisées puis lues sur ton PC, sans IA :
    leur page, et celle qui les croise avec ton budget."""
    from .anonymisation import Coffre
    from .paie.sortie import dernier_budget

    cfg = _config_personnelle(config)
    rapports = Path("rapports")
    if not alone and budget is None:
        budget = dernier_budget(rapports)
    if budget is not None and not budget.exists():
        console.print(f"[red]Rapport introuvable : {budget}[/red]")
        raise typer.Exit(1)
    res = _pages_paie(cfg, Coffre(cfg.coffre.chemin), None if alone else budget, True if refresh_prices else None, rapports)
    if res is None:
        console.print(f"Dépose tes bulletins PDF dans [bold]{cfg.paie.dossier}[/bold] (ou indique ton classeur dans "
                      "paie.classeur), puis relance.")
        raise typer.Exit(1)
    if budget is None and not alone:
        console.print("Pas encore de rapport de budget dans rapports/ : la page des bulletins seule.")
    if ouvrir:
        ouvrir_dans_le_navigateur(res["pages"]["paie"])


@app.command()
def generer(
    n: int = typer.Option(10, help="Nombre de relevés"),
    sortie: Path = typer.Option(Path("donnees/synthetiques"), help="Dossier de sortie"),
    graine: int = typer.Option(0, help="Graine de départ"),
):
    """Génère des relevés synthétiques (PDF + vérité terrain JSON)."""
    from .synthetique import generer_jeu

    chemins = generer_jeu(sortie, n, graine)
    console.print(f"{len(chemins)} relevés générés dans [bold]{sortie}[/bold]")


@app.command()
def optimiser(
    regenerer: bool = typer.Option(False, help="Régénérer les relevés synthétiques"),
    config: Path = OptionConfig,
):
    """Optimise les agents avec GEPA sur des données synthétiques."""
    from .optimisation.gepa import optimiser as lancer

    _logs(True)
    resultat = lancer(charger_config(config), regenerer=regenerer)
    console.print(
        f"Score validation : {resultat['score_initial']:.2f} → [bold green]"
        f"{resultat['score_final']:.2f}[/bold green]\nProgramme sauvegardé : {resultat['programme']}"
    )


@app.command()
def evaluer(config: Path = OptionConfig):
    """Évalue le programme courant (optimisé s'il existe) sur le jeu de validation."""
    from .agents import configurer_lm
    from .optimisation import construire_jeux
    from .optimisation.gepa import evaluer as lancer
    from .orchestrateur import Orchestrateur

    _logs(True)
    cfg = charger_config(config)
    configurer_lm(cfg.llm)
    _, val = construire_jeux(cfg)
    programme = Orchestrateur(cfg).programme()
    console.print(f"Score : [bold]{lancer(programme, val, cfg.optimisation.threads):.2f}[/bold]")


@app.command()
def coffre(config: Path = OptionConfig):
    """Affiche la table des pseudonymes (en local uniquement)."""
    from .anonymisation import Coffre

    c = Coffre(charger_config(config).coffre.chemin)
    table = Table(title="Coffre de pseudonymisation")
    table.add_column("Pseudonyme")
    table.add_column("Valeur réelle")
    for jeton, valeur in sorted(c.valeurs.items()):
        table.add_row(f"[{jeton}]", valeur)
    console.print(table)


@app.command()
def structure(
    entree: Path = typer.Argument(..., help="PDF ou dossier de PDF"),
    tous: bool = typer.Option(False, "--tous", help="Décrire aussi les relevés que mas lit déjà"),
):
    """Décrit la mise en page des relevés que mas ne lit pas directement, sans aucune donnée.

    Intitulés de colonnes (pris dans une liste fixe de mots génériques), positions et types des éléments
    (date, montant, texte) : de quoi apprendre une nouvelle banque à mas. Rien n'est envoyé nulle part.
    """
    from .structure import decrire
    for ligne in decrire(entree, tous):
        console.print(ligne, markup=False, highlight=False, soft_wrap=True)


@app.command()
def share(
    rapport: str = typer.Argument(..., help="Nom du rapport anonyme, sans .html (ex. rapport_2026-11-01_1430_anonyme)"),
    port: int = typer.Option(3006, "--port", help="Port local (127.0.0.1 seulement)"),
    folder: Path = typer.Option(Path("rapports"), "--folder", help="Dossier des rapports"),
):
    """Sert un rapport anonyme et ses pages (détail, paie, croisée) sur 127.0.0.1, rien d'autre.

    Pour tes autres appareils, mets un relais devant (« tailscale serve », par exemple).

    Chaque visite est notée dans <dossier>/partage.jsonl. Ctrl+C pour arrêter.
    """
    from .partage import serveur

    try:
        http, table = serveur(folder, rapport, port)
    except (ValueError, FileNotFoundError) as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1)
    except OSError as e:
        console.print(f"[red]Impossible d'écouter sur 127.0.0.1:{port} ({e.strerror or e}) : port déjà pris ?[/red]")
        raise typer.Exit(1)
    console.print(f"Partage de {rapport} sur http://127.0.0.1:{http.server_port} : " + ", ".join(table),
                  markup=False, highlight=False, soft_wrap=True)
    try:
        http.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        http.server_close()


if __name__ == "__main__":
    app()
