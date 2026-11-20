"""Chargement de la configuration YAML en objets typés."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from .modeles import Categorie


class ConfigLLM(BaseModel):
    modele: str = "mistral/mistral-small-latest"
    temperature: float | None = 0.0    # None = non envoyée (Claude Sonnet/Opus 5.5 la refusent)
    max_tokens: int = 8000


class Identite(BaseModel):
    noms: list[str] = Field(default_factory=list)
    adresses: list[str] = Field(default_factory=list)
    ibans: list[str] = Field(default_factory=list)
    numeros_compte: list[str] = Field(default_factory=list)
    telephones: list[str] = Field(default_factory=list)
    emails: list[str] = Field(default_factory=list)
    autres: list[str] = Field(default_factory=list)

    def termes(self) -> list[tuple[str, str]]:
        """(valeur, type d'entité) pour chaque donnée personnelle déclarée."""
        paires = []
        for champ, entite in [
            ("noms", "PERSON"),
            ("adresses", "FR_ADRESSE"),
            ("ibans", "IBAN_CODE"),
            ("numeros_compte", "FR_NUM_COMPTE"),
            ("telephones", "FR_TELEPHONE"),
            ("emails", "EMAIL_ADDRESS"),
            ("autres", "DONNEE_PERSO"),
        ]:
            for valeur in getattr(self, champ):
                if valeur and valeur.strip():
                    paires.append((valeur.strip(), entite))
                    # Variante "NOM PRENOM" pour les noms, fréquente sur les relevés
                    if champ == "noms" and " " in valeur.strip():
                        mots = valeur.split()
                        paires.append((" ".join(reversed(mots)), entite))
        return paires


class ConfigGliner(BaseModel):
    actif: bool = False
    modele: str = "urchade/gliner_multi_pii-v1"
    seuil: float = 0.5


class ConfigAnonymisation(BaseModel):
    modele_spacy: str = "fr_core_news_md"
    seuil_score: float = 0.5
    entites: list[str] = Field(
        default_factory=lambda: [
            "PERSON", "EMAIL_ADDRESS", "IBAN_CODE", "CREDIT_CARD",
            "FR_TELEPHONE", "FR_RIB", "FR_NIR", "FR_NUM_COMPTE", "FR_ADRESSE",
            "FR_CIVILITE_NOM", "FR_REFERENCE_MANDAT", "FR_LIEU",
        ]
    )
    liste_blanche: list[str] = Field(default_factory=list)
    gliner: ConfigGliner = Field(default_factory=ConfigGliner)


class ConfigLLMLocal(BaseModel):
    actif: bool = False
    modele: str = "ollama_chat/qwen2.5:3b"
    api_base: str = "http://localhost:11434"


class ConfigVerification(BaseModel):
    iterations_max: int = 3
    llm_local: ConfigLLMLocal = Field(default_factory=ConfigLLMLocal)


class ConfigCoffre(BaseModel):
    chemin: str = "~/.mas/coffre.bin"


class ConfigRecurrence(BaseModel):
    occurrences_min: int = 3
    tolerance_intervalle: float = 0.25
    tolerance_montant: float = 0.30


class ConfigOptimisation(BaseModel):
    modele_reflexion: str = "mistral/mistral-large-latest"
    temperature_reflexion: float | None = 1.0   # None = non envoyée (Claude Opus 5.5 la refuse)
    n_train: int = 24
    n_val: int = 12
    auto: str = "light"
    dossier_donnees: str = "donnees/synthetiques"
    dossier_logs: str = "artefacts/gepa_logs"
    programme_optimise: str = "artefacts/programme_optimise.json"
    threads: int = 4


class ConfigAnalyse(BaseModel):
    """Ce qui compte comme dépense. L'argent qui ne fait que changer de compte (vers tes livrets,
    vers tes autres comptes) est montré à part, pas comme une dépense."""
    # Virements vers un bénéficiaire qui porte ton nom (identite.noms) : « transfert » = mis à part
    # comme un mouvement entre tes comptes ; « depense » = compté comme une dépense (homonyme, proche…)
    virements_a_ton_nom: Literal["transfert", "depense"] = "transfert"
    # Tes comptes dans d'autres banques (IBAN, code BIC, nom de la banque…) : les virements qui les
    # mentionnent sont mis à part, sans déduction sur le nom du bénéficiaire
    comptes_personnels: list[str] = Field(default_factory=list)
    # Virements à des proches : « depense » (par défaut) ou « a_part » (montrés à part)
    virements_a_des_proches: Literal["depense", "a_part"] = "depense"
    # Loyer payé à un particulier sans le mot « loyer » : virements presque tous les mois vers une
    # même personne, d'un montant stable d'au moins loyer_montant_min € → comptés dans Logement
    loyers_sans_libelle: Literal["detecter", "non"] = "detecter"
    loyer_montant_min: float = 300.0
    # Achat exceptionnel (voiture, travaux…) : les paiements à un même bénéficiaire en 7 jours qui font
    # au moins achat_exceptionnel_min €, et un prêt débloqué, sont montrés à part de la moyenne
    # mensuelle ; les mensualités du prêt, elles, comptent chaque mois. 0 = coupé.
    achat_exceptionnel_min: float = 3000.0
    # Argent reçu de proches en plus de ce que tu leur as envoyé : « a_part » (montré, pas compté
    # comme un revenu) ou « revenu » (une aide régulière, par exemple)
    recus_de_proches: Literal["a_part", "revenu"] = "a_part"
    # Proches qui gardent leur épargne sur ton compte (ils t'envoient de l'argent, tu le leur rends
    # plus tard) : ces virements sont montrés à part, ni revenu ni dépense. Leur pseudonyme tel que le
    # montre le rapport anonyme (PERSONNE_7), ou leur nom tel que tu le vois dans ta version
    # personnelle (tous ses mots doivent figurer dans le libellé). Un nom donné ici est masqué comme
    # les tiens.
    epargne_de_proches: list[str] = Field(default_factory=list)
    # Ce que tu sais d'un commerçant : un mot de son libellé -> sa catégorie, à la place de celle de
    # l'IA (ex. « COLIN TEAM TOY: transport » pour un garage). Voir la section « À vérifier » du rapport.
    categories: dict[str, Categorie] = Field(default_factory=dict)


class ConfigPaie(BaseModel):
    # Tes bulletins de paie PDF, déposés dans ce dossier (sous-dossiers compris) : anonymisés, puis lus sur ton PC.
    dossier: str | None = "fiches_de_paie"
    # Un classeur Excel de paies, en complément des PDF : une feuille « Brut AAAA » (une colonne par ligne de paie,
    # puis « Cotisations ») et une feuille « Net AAAA » (net avant impôt, net après impôt) par année
    classeur: str | None = None
    source_preferee: Literal["pdf", "classeur"] = "pdf"      # pour un mois présent des deux côtés
    # Un libellé que mas range mal : un mot du libellé -> sa nature (base, mensuelle, treizieme, rappel, variable,
    # interessement, exceptionnelle, frais, cet, absence, stage, autre)
    natures: dict[str, str] = Field(default_factory=dict)
    # Une cotisation que mas range mal : un mot du libellé -> sa famille (retraite, sante, chomage, csg, autre)
    familles: dict[str, str] = Field(default_factory=dict)
    # Ce que ton employeur t'a annoncé, comparé aux bulletins (voir config.example.yaml)
    annonces: list[dict] = Field(default_factory=list)
    hausse_janvier: float | None = None    # prévision ; vide : la médiane de tes trois dernières années
    hausse_avril: float | None = None
    # Colonnes du bulletin (bord droit, en points) si mas ne les trouve pas seul : libelle, base, taux, retenue, gain
    colonnes: dict[str, float] | None = None


class Config(BaseModel):
    llm: ConfigLLM = Field(default_factory=ConfigLLM)
    analyse: ConfigAnalyse = Field(default_factory=ConfigAnalyse)
    identite: Identite = Field(default_factory=Identite)
    anonymisation: ConfigAnonymisation = Field(default_factory=ConfigAnonymisation)
    verification: ConfigVerification = Field(default_factory=ConfigVerification)
    coffre: ConfigCoffre = Field(default_factory=ConfigCoffre)
    recurrence: ConfigRecurrence = Field(default_factory=ConfigRecurrence)
    optimisation: ConfigOptimisation = Field(default_factory=ConfigOptimisation)
    paie: ConfigPaie = Field(default_factory=ConfigPaie)


def charger_config(chemin: str | Path | None = None) -> Config:
    """Charge config.yaml (ou le chemin fourni). Sans fichier : valeurs par défaut."""
    candidats = [Path(chemin)] if chemin else [Path("config.yaml")]
    for c in candidats:
        if c.exists():
            donnees = yaml.safe_load(c.read_text(encoding="utf-8")) or {}
            return Config.model_validate(donnees)
    if chemin:
        raise FileNotFoundError(f"Configuration introuvable : {chemin}")
    return Config()
