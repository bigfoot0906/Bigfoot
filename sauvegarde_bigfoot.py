#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sauvegarde automatique de l'appli Bigfoot vers un disque dur externe (macOS).

  python3 sauvegarde_bigfoot.py --installer      installation guidée (à faire une seule fois)
  python3 sauvegarde_bigfoot.py                  sauvegarde immédiate
  python3 sauvegarde_bigfoot.py --desinstaller   retire la planification automatique

Le fichier créé (bigfoot-sauvegarde-AAAA-MM-JJ.json) se restaure depuis l'appli :
Réglages > « Restaurer depuis un fichier de sauvegarde ».
N'utilise que la bibliothèque standard de Python 3 : rien à installer.
"""
import argparse, datetime, getpass, json, os, plistlib, shutil, subprocess, sys
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

PROJET = "bigfoot-jeep-jku"
CLE_API = "AIzaSyBFM-UBOw1St6uczsDYX2IKbhRTU_AHhCc"   # clé publique de l'appli (la même que dans index.html)
AUTH = os.environ.get("BIGFOOT_AUTH_BASE", "https://identitytoolkit.googleapis.com")
FS = os.environ.get("BIGFOOT_FS_BASE", "https://firestore.googleapis.com")
LABEL = "fr.bigfoot.sauvegarde"
SERVICE = "bigfoot-sauvegarde"
DOSSIER_APP = Path.home() / "Library" / "Application Support" / "Bigfoot"
CONF = DOSSIER_APP / "config.json"
ETAT = DOSSIER_APP / "etat.json"
LOG = Path.home() / "Library" / "Logs" / "bigfoot-sauvegarde.log"
MAC = sys.platform == "darwin"


def log(msg):
    print(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def notifier(titre, texte):
    if MAC:
        t = texte.replace('"', "'")
        subprocess.run(["osascript", "-e", f'display notification "{t}" with title "{titre}"'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Erreur(Exception):
    pass


def appel(url, donnees=None, jeton=None):
    req = urllib.request.Request(url)
    if donnees is not None:
        req.data = json.dumps(donnees).encode()
        req.add_header("Content-Type", "application/json")
    if jeton:
        req.add_header("Authorization", "Bearer " + jeton)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        corps = e.read().decode("utf-8", "ignore")
        if any(k in corps for k in ("INVALID_PASSWORD", "EMAIL_NOT_FOUND", "INVALID_LOGIN_CREDENTIALS")):
            raise Erreur("Adresse e-mail ou mot de passe incorrect.")
        if e.code in (401, 403):
            raise Erreur("Accès refusé par Firebase : l'identifiant (UID) de ce compte doit figurer "
                         "dans les règles Firestore (voir SECURITE-FIREBASE.md).")
        raise Erreur(f"Erreur Firebase {e.code} : {corps[:200]}")
    except urllib.error.URLError as e:
        raise Erreur(f"Pas de connexion à Internet ({e.reason}).")


def connecter(email, mdp):
    r = appel(f"{AUTH}/v1/accounts:signInWithPassword?key={CLE_API}",
              {"email": email, "password": mdp, "returnSecureToken": True})
    return r["idToken"]


def decoder(v):
    (t, x), = v.items()
    if t == "integerValue":
        return int(x)
    if t == "doubleValue":
        return int(x) if isinstance(x, float) and x.is_integer() else x
    if t == "nullValue":
        return None
    if t == "mapValue":
        return {k: decoder(y) for k, y in x.get("fields", {}).items()}
    if t == "arrayValue":
        return [decoder(y) for y in x.get("values", [])]
    return x  # texte, booléen, date...


def lister(collection, jeton):
    docs, page = [], None
    while True:
        url = f"{FS}/v1/projects/{PROJET}/databases/(default)/documents/{collection}?pageSize=300"
        if page:
            url += "&pageToken=" + urllib.parse.quote(page)
        r = appel(url, jeton=jeton)
        for d in r.get("documents", []):
            docs.append({k: decoder(v) for k, v in d.get("fields", {}).items()})
        page = r.get("nextPageToken")
        if not page:
            return docs


def lire_meta(jeton):
    try:
        r = appel(f"{FS}/v1/projects/{PROJET}/databases/(default)/documents/meta/cfg", jeton=jeton)
        return {k: decoder(v) for k, v in r.get("fields", {}).items()}
    except Erreur:
        return {}


# ---------- mot de passe (trousseau macOS) ----------
def lire_mdp(email):
    if os.environ.get("BIGFOOT_MDP"):
        return os.environ["BIGFOOT_MDP"]
    if MAC:
        r = subprocess.run(["security", "find-generic-password", "-a", email, "-s", SERVICE, "-w"],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return r.stdout.strip()
    raise Erreur("Mot de passe introuvable dans le trousseau : relancez --installer.")


def ecrire_mdp(email, mdp):
    if MAC:
        subprocess.run(["security", "add-generic-password", "-U", "-a", email, "-s", SERVICE, "-w", mdp], check=True)


# ---------- état et configuration ----------
def lire_json(p, defaut):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return defaut


def ecrire_json(p, d):
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(p, 0o600)


def disque_pret(dossier):
    p = Path(dossier)
    if str(p).startswith("/Volumes/"):
        return Path(*p.parts[:3]).exists()
    return p.parent.exists()


# ---------- sauvegarde ----------
def sauvegarder(conf):
    dossier = Path(conf["dossier"]).expanduser()
    dossier.mkdir(parents=True, exist_ok=True)
    jeton = connecter(conf["email"], lire_mdp(conf["email"]))
    items = sorted(lister("items", jeton), key=lambda i: i.get("id", 0))
    meta = lire_meta(jeton)
    if not items and not meta:
        raise Erreur("Aucune donnée reçue : sauvegarde annulée pour ne pas écraser une bonne copie.")
    data = {"km": meta.get("km", 0), "veh": meta.get("veh", ""), "gord": meta.get("gord", []),
            "bk": int(datetime.datetime.now().timestamp() * 1000), "items": items}
    nom = dossier / f"bigfoot-sauvegarde-{datetime.date.today().isoformat()}.json"
    tmp = nom.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(nom)
    anciens = sorted(dossier.glob("bigfoot-sauvegarde-*.json"))
    for vieux in anciens[:-int(conf.get("garder", 24))]:
        vieux.unlink()
    etat = lire_json(ETAT, {})
    avant = etat.get("nb", 0)
    etat.update({"dernier": datetime.date.today().isoformat(), "nb": len(items)})
    ecrire_json(ETAT, etat)
    log(f"Sauvegarde OK : {len(items)} éléments, {nom.stat().st_size / 1e6:.1f} Mo -> {nom}")
    if avant and len(items) < avant * 0.7:
        notifier("Bigfoot : à vérifier", f"La sauvegarde contient moins d'éléments qu'avant ({len(items)} au lieu de {avant}).")
    else:
        notifier("Bigfoot : sauvegarde faite", f"{len(items)} éléments copiés sur le disque.")
    return nom


def auto(conf):
    etat = lire_json(ETAT, {})
    aujourd = datetime.date.today()
    dern = etat.get("dernier")
    jours = (aujourd - datetime.date.fromisoformat(dern)).days if dern else None
    if jours is not None and jours < int(conf.get("jours", 7)):
        return
    if not disque_pret(conf["dossier"]):
        log("Disque externe absent : sauvegarde reportée.")
        if (jours is None or jours > 14) and etat.get("rappel") != aujourd.isoformat():
            notifier("Bigfoot : sauvegarde en retard", "Branchez le disque dur pour lancer la sauvegarde.")
            etat["rappel"] = aujourd.isoformat()
            ecrire_json(ETAT, etat)
        return
    sauvegarder(conf)


# ---------- installation ----------
def choisir_dossier():
    vols = []
    if Path("/Volumes").exists():
        vols = [p for p in sorted(Path("/Volumes").iterdir()) if p.is_dir() and not p.is_symlink()]
    if vols:
        print("\nDisques détectés :")
        for i, p in enumerate(vols, 1):
            print(f"  {i}. {p.name}")
        rep = input("Numéro du disque de sauvegarde (ou chemin complet) : ").strip()
        base = vols[int(rep) - 1] if rep.isdigit() and 1 <= int(rep) <= len(vols) else Path(rep).expanduser()
    else:
        base = Path(input("Chemin du disque ou du dossier (ex. /Volumes/MonDisque) : ").strip()).expanduser()
    if str(base).startswith("/Volumes/") and len(base.parts) == 3:
        return str(base / "Sauvegardes Bigfoot")
    return str(base)


def installer():
    print("Installation de la sauvegarde automatique Bigfoot\n")
    email = input("Adresse e-mail de votre compte Bigfoot : ").strip()
    mdp = os.environ.get("BIGFOOT_MDP") or getpass.getpass("Mot de passe (il reste dans le trousseau du Mac) : ")
    print("Vérification du compte…")
    connecter(email, mdp)
    dossier = choisir_dossier()
    ecrire_mdp(email, mdp)
    DOSSIER_APP.mkdir(parents=True, exist_ok=True)
    dest = DOSSIER_APP / "sauvegarde_bigfoot.py"
    shutil.copy(Path(__file__).resolve(), dest)
    ecrire_json(CONF, {"email": email, "dossier": dossier, "garder": 24, "jours": 7})
    plist = {"Label": LABEL, "ProgramArguments": [str(Path(sys.executable).resolve()), str(dest), "--auto"],
             "StartCalendarInterval": {"Hour": 20, "Minute": 0}, "StartOnMount": True, "RunAtLoad": False,
             "StandardOutPath": str(LOG), "StandardErrorPath": str(LOG)}
    pl = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    pl.parent.mkdir(parents=True, exist_ok=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(pl, "wb") as f:
        plistlib.dump(plist, f)
    if MAC:
        uid = str(os.getuid())
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
        subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(pl)], capture_output=True)
    print("\nPlanification installée : vérification chaque soir à 20 h et à chaque branchement d'un disque,")
    print("sauvegarde au plus une fois par semaine, 24 copies conservées.")
    print(f"Disque cible : {dossier}")
    if not disque_pret(dossier):
        print("Le disque n'est pas branché : la première sauvegarde aura lieu dès que vous le branchez.")
        return
    print("Première sauvegarde en cours…")
    sauvegarder(lire_json(CONF, {}))
    print("Terminé. Si macOS demande l'accès aux « volumes amovibles », répondez Autoriser.")


def desinstaller():
    pl = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    if MAC:
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    for p in (pl, CONF, ETAT, DOSSIER_APP / "sauvegarde_bigfoot.py"):
        try:
            p.unlink()
        except FileNotFoundError:
            pass
    print("Planification retirée. Vos sauvegardes déjà faites sur le disque sont conservées.")


def main():
    ap = argparse.ArgumentParser(description="Sauvegarde Bigfoot")
    ap.add_argument("--installer", action="store_true")
    ap.add_argument("--desinstaller", action="store_true")
    ap.add_argument("--auto", action="store_true", help="mode planifié (silencieux si inutile)")
    a = ap.parse_args()
    try:
        if a.installer:
            installer()
        elif a.desinstaller:
            desinstaller()
        else:
            conf = lire_json(CONF, None)
            if not conf:
                print("Pas encore installé : lancez d'abord  python3 sauvegarde_bigfoot.py --installer")
                sys.exit(1)
            auto(conf) if a.auto else sauvegarder(conf)
    except Erreur as e:
        log("ERREUR : " + str(e))
        notifier("Bigfoot : sauvegarde échouée", str(e)[:120])
        sys.exit(1)


if __name__ == "__main__":
    main()
